"""Carga administrativa de archivos para fuentes sin servicio geográfico estructurado.

- Servicios de emergencia (PDI, SAMU, seguridad municipal, mutualidades…): CSV, Excel o GeoJSON con columnas
  nombre, institucion, categoria, subcategoria, direccion, comuna, region, latitud, longitud, telefono,
  horario, sitio_web, codigo, atencion_urgencia.
- Cuadrantes entregados por Carabineros: SHP (ZIP), GeoJSON, KML o GeoPackage, con los mismos nombres de
  campo que la capa oficial (CUA_CODIGO, NUM_CUAD, COMUNA, COM_CODIGO, UNIDAD…).
"""
import csv
import io
import json
import re
import sqlite3
import tempfile
import xml.etree.ElementTree as ET

from openpyxl import load_workbook
from shapely import wkb
from shapely.geometry import mapping

from ..constantes import NUMERO_EMERGENCIA_POR_CATEGORIA, REGIONES
from ..geo import coordenadas_validas, normalizar, preparar_poligono, titulo
from ..models import CuadrantePolicial, EstadoVerificacion, ServicioEmergencia
from .base import ErrorImportacion, Importador, aplicar_registros, obtener_fuente
from .oficiales import _region_por_codigo, _region_por_nombre, _texto, leer_shapefile_zip

MAX_BYTES = 50 * 1024 * 1024


def _extension(nombre):
    return (nombre or "").lower().rsplit(".", 1)[-1]


# ---------------------------------------------------------------- lectura de formatos

def leer_tabla(nombre, contenido):
    """CSV o Excel -> lista de dicts con claves normalizadas (minúsculas, sin tildes)."""
    ext = _extension(nombre)
    if ext == "csv":
        texto = contenido.decode("utf-8-sig", errors="replace")
        dialecto = csv.Sniffer().sniff(texto[:4000], delimiters=",;\t")
        filas = list(csv.DictReader(io.StringIO(texto), dialect=dialecto))
    elif ext in {"xlsx", "xlsm"}:
        hoja = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True).active
        iterador = hoja.iter_rows(values_only=True)
        encabezados = [str(c or "").strip() for c in next(iterador)]
        filas = [dict(zip(encabezados, fila)) for fila in iterador if any(v not in (None, "") for v in fila)]
    else:
        raise ErrorImportacion("Formato de tabla no soportado (usa CSV o XLSX)")
    return [{normalizar(k).lower().replace(" ", "_"): v for k, v in fila.items() if k} for fila in filas]


def leer_geojson(contenido):
    datos = json.loads(contenido)
    features = datos.get("features") if datos.get("type") == "FeatureCollection" else [datos]
    return [(f.get("properties") or {}, f.get("geometry")) for f in features]


def _coordenadas_kml(texto):
    return [tuple(float(v) for v in par.split(",")[:2]) for par in texto.split()]


def leer_kml(contenido):
    raiz = ET.fromstring(contenido)
    ns = {"k": raiz.tag.split("}")[0].strip("{")} if raiz.tag.startswith("{") else {"k": ""}
    pref = "k:" if ns["k"] else ""
    resultado = []
    for placemark in raiz.iter(f"{{{ns['k']}}}Placemark" if ns["k"] else "Placemark"):
        props = {"name": (placemark.findtext(f"{pref}name", namespaces=ns) or "").strip()}
        for dato in placemark.iter():
            if dato.tag.endswith("SimpleData") or dato.tag.endswith("Data"):
                valor = dato.text if dato.text and dato.text.strip() else dato.findtext(f"{pref}value", namespaces=ns)
                props[dato.get("name")] = (valor or "").strip()
        poligonos = []
        for poligono in placemark.iter(f"{{{ns['k']}}}Polygon" if ns["k"] else "Polygon"):
            anillos = [_coordenadas_kml(c.text or "") for c in poligono.iter(f"{{{ns['k']}}}coordinates" if ns["k"] else "coordinates")]
            poligonos.append(anillos)
        if poligonos:
            geometria = {"type": "MultiPolygon", "coordinates": poligonos} if len(poligonos) > 1 else {"type": "Polygon", "coordinates": poligonos[0]}
        else:
            punto = placemark.find(f".//{pref}Point/{pref}coordinates", namespaces=ns)
            geometria = {"type": "Point", "coordinates": _coordenadas_kml(punto.text)[0]} if punto is not None else None
        resultado.append((props, geometria))
    return resultado


def _wkb_geopackage(blob):
    # Encabezado GeoPackage: 'GP', versión, flags (bits 1-3 = tipo de envolvente) y SRS.
    flags = blob[3]
    tamanos = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    inicio = 8 + tamanos.get((flags >> 1) & 0b111, 0)
    return wkb.loads(bytes(blob[inicio:]))


def leer_geopackage(contenido):
    with tempfile.NamedTemporaryFile(suffix=".gpkg") as tmp:
        tmp.write(contenido)
        tmp.flush()
        conexion = sqlite3.connect(tmp.name)
        try:
            tabla, columna, srs = conexion.execute(
                "SELECT table_name, column_name, srs_id FROM gpkg_geometry_columns LIMIT 1").fetchone()
            if srs not in (4326, 0, -1):
                raise ErrorImportacion(f"El GeoPackage usa SRS {srs}; exporta en WGS84 (EPSG:4326).")
            cursor = conexion.execute(f'SELECT * FROM "{tabla}"')
            nombres = [d[0] for d in cursor.description]
            resultado = []
            for fila in cursor:
                datos = dict(zip(nombres, fila))
                blob = datos.pop(columna)
                resultado.append((datos, mapping(_wkb_geopackage(blob)) if blob else None))
            return resultado
        finally:
            conexion.close()


def leer_geografico(nombre, contenido):
    ext = _extension(nombre)
    if ext in {"geojson", "json"}:
        return leer_geojson(contenido)
    if ext == "kml":
        return leer_kml(contenido)
    if ext == "gpkg":
        return leer_geopackage(contenido)
    if ext == "zip":
        return leer_shapefile_zip(contenido)
    raise ErrorImportacion("Formato geográfico no soportado (GeoJSON, KML, GeoPackage o SHP en ZIP)")


# ---------------------------------------------------------------- servicios de emergencia

def _numero(valor):
    try:
        return float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _bool(valor):
    texto = normalizar(valor)
    if texto in {"SI", "S", "TRUE", "1", "YES"}:
        return True
    if texto in {"NO", "N", "FALSE", "0"}:
        return False
    return None


class ArchivoServicios(Importador):
    """Carga de servicios desde archivo. Cada carga es una fuente propia (clave «archivo-<categoria>-<slug>»)."""

    minimo_registros = 1

    def __init__(self, nombre_archivo, contenido, categoria, clave_fuente, nombre_fuente, institucion, oficial=False, **opciones):
        super().__init__(contenido=contenido, **opciones)
        if categoria not in ServicioEmergencia.Categoria.values:
            raise ErrorImportacion(f"Categoría inválida: {categoria}")
        if len(contenido) > MAX_BYTES:
            raise ErrorImportacion("El archivo supera 50 MB")
        self.nombre_archivo = nombre_archivo
        self.categoria = categoria
        self.clave = clave_fuente
        self.oficial = oficial
        obtener_fuente(clave_fuente, nombre=nombre_fuente, institucion=institucion, tipo="archivo", oficial=oficial, frecuencia_dias=0)

    def _filas(self):
        ext = _extension(self.nombre_archivo)
        if ext in {"csv", "xlsx", "xlsm"}:
            return [(fila, None) for fila in leer_tabla(self.nombre_archivo, self.contenido)]
        return [({normalizar(k).lower().replace(" ", "_"): v for k, v in props.items()}, geo)
                for props, geo in leer_geografico(self.nombre_archivo, self.contenido)]

    def obtener(self, fuente):
        registros, rechazados = [], []
        for i, (fila, geo) in enumerate(self._filas(), start=2):
            lat, lon = _numero(fila.get("latitud") or fila.get("lat")), _numero(fila.get("longitud") or fila.get("lon") or fila.get("lng"))
            if (lat is None or lon is None) and geo and geo.get("type") == "Point":
                lon, lat = geo["coordinates"][:2]
            nombre = _texto(fila.get("nombre") or fila.get("name"))
            if not nombre or not coordenadas_validas(lat, lon):
                rechazados.append(i)
                continue
            region_codigo = _region_por_codigo(fila.get("region_codigo")) or _region_por_nombre(fila.get("region"))
            categoria = fila.get("categoria") or self.categoria
            registros.append({
                "clave_externa": _texto(fila.get("codigo") or fila.get("id")) or f"{normalizar(nombre)[:60]}|{round(lat, 5)}|{round(lon, 5)}",
                "nombre": nombre,
                "institucion": _texto(fila.get("institucion")) or self.opciones.get("institucion_defecto", ""),
                "categoria": categoria if categoria in ServicioEmergencia.Categoria.values else self.categoria,
                "subcategoria": normalizar(fila.get("subcategoria")).lower().replace(" ", "_"),
                "region_codigo": region_codigo, "region": REGIONES.get(region_codigo, ""),
                "comuna": titulo(_texto(fila.get("comuna"))),
                "direccion": _texto(fila.get("direccion")),
                "latitud": float(lat), "longitud": float(lon),
                "telefono": _texto(fila.get("telefono") or fila.get("fono")),
                "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA.get(self.categoria, ""),
                "horario": _texto(fila.get("horario")),
                "atencion_urgencia": _bool(fila.get("atencion_urgencia") or fila.get("urgencia")),
                "sitio_web": _texto(fila.get("sitio_web") or fila.get("web")),
                "codigo_institucional": _texto(fila.get("codigo")),
                "atributos_originales": {k: (v if isinstance(v, (str, int, float, bool)) or v is None else str(v)) for k, v in fila.items()},
            })
        self.rechazados = rechazados
        return self.contenido, registros

    def escribir(self, fuente, registros):
        estado = EstadoVerificacion.OFICIAL if self.oficial else EstadoVerificacion.PENDIENTE
        # Una carga parcial no debe marcar como desactualizado lo que no vino en el archivo.
        resumen = aplicar_registros(ServicioEmergencia, fuente, registros, desactivar_faltantes=False, estado_nuevo=estado)
        resumen["filas_rechazadas"] = self.rechazados
        return resumen


# ---------------------------------------------------------------- cuadrantes

class ArchivoCuadrantes(Importador):
    """Reemplazo/actualización de cuadrantes con una base entregada por Carabineros."""

    minimo_registros = 1

    def __init__(self, nombre_archivo, contenido, clave_fuente, nombre_fuente, vigencia="", **opciones):
        super().__init__(contenido=contenido, **opciones)
        if len(contenido) > MAX_BYTES:
            raise ErrorImportacion("El archivo supera 50 MB")
        self.nombre_archivo = nombre_archivo
        self.clave = clave_fuente
        self.vigencia = vigencia
        obtener_fuente(clave_fuente, nombre=nombre_fuente, institucion="Carabineros de Chile", tipo="archivo",
                       oficial=True, frecuencia_dias=0, fecha_publicacion=vigencia)

    def obtener(self, fuente):
        registros, errores = [], []
        for i, (props, geo) in enumerate(leer_geografico(self.nombre_archivo, self.contenido)):
            p = {str(k).upper(): v for k, v in props.items()}
            try:
                geometria, simple, (minx, miny, maxx, maxy), (clat, clon) = preparar_poligono(geo)
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                errores.append(f"elemento {i + 1}: {error}")
                continue
            if not coordenadas_validas(clat, clon):
                errores.append(f"elemento {i + 1}: coordenadas fuera de Chile (¿no está en WGS84?)")
                continue
            region_codigo = _region_por_codigo(p.get("COM_CODIGO"))
            registros.append({
                "clave_externa": _texto(p.get("CUA_CODIGO")) or f"{_texto(p.get('COMUNA'))}-{_texto(p.get('NUM_CUAD'))}-{i}",
                "codigo_oficial": _texto(p.get("CUA_CODIGO")),
                "numero": _texto(p.get("NUM_CUAD") or p.get("NAME")),
                "region_codigo": region_codigo, "region": REGIONES.get(region_codigo, ""),
                "comuna_codigo": _texto(p.get("COM_CODIGO")), "comuna": titulo(_texto(p.get("COMUNA"))),
                "unidad": _texto(p.get("UNIDAD")), "unidad_codigo": _texto(p.get("UNI_CODIGO")),
                "destacamento": _texto(p.get("DESTACAMEN")), "prefectura": _texto(p.get("PREFECTURA")),
                "zona": _texto(p.get("ZONA")), "descripcion": _texto(p.get("CUA_DESCRI")),
                "tipo": _texto(p.get("CUA_TIPO")), "estado": _texto(p.get("CUA_ESTADO")), "anio": _texto(p.get("CUA_ANO")),
                "superficie_km2": _numero(p.get("SUP_KM2")), "vigencia": self.vigencia,
                "geometria": geometria, "geometria_simplificada": simple,
                "min_lon": minx, "min_lat": miny, "max_lon": maxx, "max_lat": maxy, "centro_lat": clat, "centro_lon": clon,
                "atributos_originales": {k: (v if isinstance(v, (str, int, float, bool)) or v is None else str(v)) for k, v in props.items()},
            })
        if errores and len(errores) > max(1, len(registros) * 0.05):
            raise ErrorImportacion(f"Archivo con demasiadas geometrías inválidas: {errores[:5]}")
        self.errores = errores
        return self.contenido, registros

    def escribir(self, fuente, registros):
        resumen = aplicar_registros(CuadrantePolicial, fuente, registros)
        resumen["errores"] = self.errores
        return resumen


def slug_archivo(texto):
    return re.sub(r"[^a-z0-9]+", "-", normalizar(texto).lower()).strip("-")[:40]


__all__ = ["ArchivoServicios", "ArchivoCuadrantes", "leer_geografico", "leer_tabla", "slug_archivo"]

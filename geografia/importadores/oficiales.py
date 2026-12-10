"""Importadores de fuentes oficiales: Carabineros, PDI y DPA (ArcGIS MINVU), Bomberos y MINSAL (shapefile)."""
import hashlib
import io
import json
import re
import time
from pathlib import Path

from django.utils import timezone

import shapefile

from ..constantes import NUMERO_EMERGENCIA_POR_CATEGORIA, REGIONES
from ..geo import coordenadas_validas, haversine_km, normalizar, preparar_poligono, titulo
from ..models import AreaAdministrativa, CuadrantePolicial, ServicioEmergencia
from .base import ErrorImportacion, Importador, ajustar_largos, aplicar_registros, descargar, descargar_json, leer_zip, obtener_fuente

LOTE_POLIGONOS = 10
LOTE_PUNTOS = 500


def consultar_capa_arcgis(url_capa, campos="*", lote=LOTE_PUNTOS, where="1=1", extra=None):
    """Recorre todos los elementos de una capa ArcGIS REST (GeoJSON WGS84) por lotes de OBJECTID.

    Es un generador: cada lote se libera antes de pedir el siguiente. Al final verifica que llegaron todos.
    """
    ids = descargar_json(f"{url_capa}/query", params={"where": where, "returnIdsOnly": "true", "f": "json"})
    object_ids = sorted(ids.get("objectIds") or [])
    if not object_ids:
        raise ErrorImportacion("La capa no devolvió identificadores")
    recibidos = 0
    for inicio in range(0, len(object_ids), lote):
        bloque = object_ids[inicio:inicio + lote]
        datos = descargar_json(f"{url_capa}/query", data={
            "objectIds": ",".join(map(str, bloque)), "outFields": campos, "returnGeometry": "true",
            "outSR": "4326", "f": "geojson", **(extra or {}),
        })
        features = datos.pop("features", None) or []
        del datos
        recibidos += len(features)
        # Se entrega y suelta cada elemento: un cuadrante rural puede pesar 15 MB.
        features.reverse()
        while features:
            yield features.pop()
    if recibidos != len(object_ids):
        raise ErrorImportacion(f"Se esperaban {len(object_ids)} elementos y llegaron {recibidos}")


def _texto(valor):
    valor = "" if valor is None else str(valor).strip()
    return "" if valor in {"0", "None"} else valor


def _region_por_codigo(codigo):
    codigo = str(codigo or "").zfill(2)[:2]
    return codigo if codigo in REGIONES else ""


def _region_por_nombre(nombre):
    objetivo = normalizar(nombre).replace("REGION ", "").replace("DE SANTIAGO", "").strip()
    for codigo, region in REGIONES.items():
        candidato = normalizar(region).replace("DE SANTIAGO", "").strip()
        if objetivo and (objetivo == candidato or objetivo in candidato or candidato in objetivo):
            return codigo
    return ""


# ---------------------------------------------------------------- Carabineros

class CuadrantesCarabineros(Importador):
    clave = "carabineros-cuadrantes"
    minimo_registros = 100

    def obtener(self, fuente):
        self.errores, self.leidos = [], 0
        return None, self._registros()

    def _registros(self):
        errores, claves = self.errores, set()
        # maxAllowableOffset ~1 m: quita vértices redundantes (despreciable frente a la tolerancia de límites de 15 m).
        for f in consultar_capa_arcgis(self.url, lote=LOTE_POLIGONOS, extra={"maxAllowableOffset": "0.00001"}):
            self.leidos += 1
            p = f["properties"]
            clave = str(p.get("CUA_CODIGO") or f"OBJ-{p.get('OBJECTID')}")
            if clave in claves:
                # La capa trae algunos CUA_CODIGO repetidos: se conservan ambos polígonos.
                clave = f"{clave}-{p.get('OBJECTID')}"
            claves.add(clave)
            try:
                geometria, simple, (minx, miny, maxx, maxy), (clat, clon) = preparar_poligono(f.pop("geometry"))
            except (ValueError, TypeError, KeyError) as error:
                errores.append(f"{p.get('OBJECTID')}: {error}")
                continue
            del f
            region_codigo = _region_por_codigo(p.get("COM_CODIGO"))
            yield {
                "clave_externa": clave,
                "codigo_oficial": _texto(p.get("CUA_CODIGO")),
                "numero": _texto(p.get("NUM_CUAD")),
                "region_codigo": region_codigo,
                "region": REGIONES.get(region_codigo, ""),
                "comuna_codigo": _texto(p.get("COM_CODIGO")),
                "comuna": titulo(_texto(p.get("COMUNA"))),
                "unidad": _texto(p.get("UNIDAD")),
                "unidad_codigo": _texto(p.get("UNI_CODIGO")),
                "destacamento": _texto(p.get("DESTACAMEN")),
                "prefectura": _texto(p.get("PREFECTURA")),
                "zona": _texto(p.get("ZONA")),
                "descripcion": _texto(p.get("CUA_DESCRI")),
                "tipo": _texto(p.get("CUA_TIPO")),
                "estado": _texto(p.get("CUA_ESTADO")),
                "anio": _texto(p.get("CUA_ANO")),
                "superficie_km2": p.get("SUP_KM2") or (round(p["CUA_SUP"] / 100, 3) if p.get("CUA_SUP") else None),
                "geometria": geometria, "geometria_simplificada": simple,
                "min_lon": minx, "min_lat": miny, "max_lon": maxx, "max_lat": maxy,
                "centro_lat": clat, "centro_lon": clon,
                "atributos_originales": p,
            }

    def validar(self, total):
        super().validar(total)
        if len(self.errores) > self.leidos * 0.05:
            raise ErrorImportacion(f"Demasiadas geometrías inválidas ({len(self.errores)}): {self.errores[:5]}")

    def escribir(self, fuente, registros):
        return aplicar_registros(CuadrantePolicial, fuente, registros)


SUBCATEGORIAS_CARABINEROS = {
    "COMISARIA": "comisaria", "SUBCOMISARIA": "subcomisaria", "SUBCOMISARIA CARRETERAS": "subcomisaria",
    "TENENCIA": "tenencia", "TENENCIA CARRETERAS": "tenencia", "RETEN": "reten", "AVANZADA": "avanzada",
    "GARITA COMUNITARIA": "garita", "PUESTO DE CONTROL": "puesto_control",
}


def _direccion(*partes):
    texto = " ".join(_texto(p) for p in partes if _texto(p))
    return titulo(texto)


class CuartelesCarabineros(Importador):
    clave = "carabineros-cuarteles"
    minimo_registros = 100

    def obtener(self, fuente):
        return None, self._registros()

    def _registros(self):
        for f in consultar_capa_arcgis(self.url):
            p = f["properties"]
            lon, lat = (f.get("geometry") or {}).get("coordinates", [None, None])[:2]
            if not coordenadas_validas(lat, lon):
                continue
            tipo = normalizar(p.get("TIPO_DE_UN"))
            region_codigo = _region_por_codigo(p.get("RG")) or _region_por_nombre(p.get("NOMBRE_REG"))
            yield {
                # UNID_ENCRI se repite entre cuarteles de una misma unidad: la clave combina nombre, tipo y posición.
                "clave_externa": hashlib.sha1(
                    f"{p.get('UNI_COD')}|{p.get('NOMBRE_UNI')}|{tipo}|{round(lat, 5)}|{round(lon, 5)}".encode()).hexdigest()[:24],
                "nombre": _texto(p.get("NOMBRE_UNI")),
                "institucion": "Carabineros de Chile",
                "categoria": ServicioEmergencia.Categoria.CARABINEROS,
                "subcategoria": SUBCATEGORIAS_CARABINEROS.get(tipo, normalizar(tipo).lower().replace(" ", "_")),
                "region_codigo": region_codigo,
                "region": REGIONES.get(region_codigo, ""),
                "comuna": titulo(_texto(p.get("NOMBRE_COM"))),
                "direccion": _direccion(p.get("TIPO_DE_VI"), p.get("NOMBRE_DE"), p.get("NUMERO")),
                "latitud": lat, "longitud": lon,
                "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA["carabineros"],
                "codigo_institucional": _texto(p.get("UNI_COD")),
                "atributos_originales": p,
            }

    def escribir(self, fuente, registros):
        return aplicar_registros(ServicioEmergencia, fuente, registros)


class UnidadesPDI(Importador):
    clave = "pdi-unidades"
    minimo_registros = 50

    def obtener(self, fuente):
        return None, self._registros()

    def _registros(self):
        for f in consultar_capa_arcgis(self.url):
            p = f["properties"]
            lon, lat = (f.get("geometry") or {}).get("coordinates", [None, None])[:2]
            if not coordenadas_validas(lat, lon):
                continue
            region_codigo = _region_por_nombre(p.get("REGION"))
            yield {
                "clave_externa": str(p.get("OBJECTID")),
                "nombre": titulo(_texto(p.get("NOM_UNID"))),
                "institucion": "Policía de Investigaciones de Chile",
                "categoria": ServicioEmergencia.Categoria.PDI,
                "subcategoria": normalizar(p.get("TIPO_UNID")).lower().replace(" ", "_"),
                "region_codigo": region_codigo,
                "region": REGIONES.get(region_codigo, ""),
                "comuna": titulo(_texto(p.get("COMUNA"))),
                "direccion": _direccion(p.get("NOM_VIAL"), p.get("NUM_2")),
                "latitud": lat, "longitud": lon,
                "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA["pdi"],
                "estado_operativo": titulo(_texto(p.get("CATEGORIA"))),
                "atributos_originales": p,
            }

    def escribir(self, fuente, registros):
        return aplicar_registros(ServicioEmergencia, fuente, registros)


# ---------------------------------------------------------------- Carabineros: buscador oficial de unidades

REGIONES_CARABINEROS_CL = {
    "arica-y-parinacota": "15", "tarapaca": "01", "antofagasta": "02", "atacama": "03", "coquimbo": "04",
    "valparaiso": "05", "metropolitana": "13", "ohiggins": "06", "maule": "07", "nuble": "16", "biobio": "08",
    "araucania": "09", "los-rios": "14", "los-lagos": "10", "aysen": "11", "magallanes": "12",
}
TIPOS_EQUIVALENTES = {"comisaria": {"comisaria"}, "subcomisaria": {"subcomisaria"}, "tenencia": {"tenencia"}, "reten": {"reten", "avanzada"}}
DISTANCIA_MISMO_CUARTEL_KM = 0.15
DISTANCIA_MISMO_CUARTEL_TIPO_KM = 0.35


def unidades_carabineros_cl(html_pagina):
    """Extrae la lista de unidades que la página oficial incluye en su carga de datos (Next.js)."""
    trozos = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', html_pagina)
    texto = "".join(json.loads(f'"{t}"') for t in trozos)
    inicio = texto.find('"results":')
    if inicio < 0:
        raise ErrorImportacion("La página de carabineros.cl cambió de formato: no se encontró la lista de unidades.")
    resultados, _ = json.JSONDecoder().raw_decode(texto[inicio + len('"results":'):])
    return resultados


COPIA_CARABINEROS_CL = Path(__file__).resolve().parent.parent / "datos" / "carabineros_unidades.json"


def descargar_unidades_carabineros_cl(url):
    """Unidades vigentes de las 16 regiones desde el buscador oficial: {slug_region: [unidades]}."""
    regiones = {}
    for slug in REGIONES_CARABINEROS_CL:
        pagina = descargar(url, params={"region": slug}).decode("utf-8", "ignore")
        regiones[slug] = unidades_carabineros_cl(pagina)
        time.sleep(1)  # consultas espaciadas: es el sitio institucional
    return regiones


def guardar_copia_carabineros_cl(url, ruta=COPIA_CARABINEROS_CL):
    regiones = descargar_unidades_carabineros_cl(url)
    datos = {"fuente": url, "descargado": timezone.localdate().isoformat(), "regiones": regiones}
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    return datos


class UnidadesCarabinerosCL(Importador):
    """Buscador oficial de unidades de carabineros.cl (una consulta por región).

    Las unidades que coinciden con un cuartel ya importado (misma ubicación) le aportan el teléfono oficial;
    las que no estaban en la capa de 2014 se agregan como unidades nuevas de esta fuente.
    """

    clave = "carabineros-unidades"
    minimo_registros = 300

    def obtener(self, fuente):
        # carabineros.cl rechaza conexiones desde servidores fuera de Chile (Render): en ese caso se usa la
        # última copia descargada desde Chile (geo_copia_carabineros), guardada en el repositorio con su fecha.
        try:
            regiones = descargar_unidades_carabineros_cl(self.url)
            self.origen = "en línea"
        except ErrorImportacion as error:
            if not COPIA_CARABINEROS_CL.exists():
                raise
            copia = json.loads(COPIA_CARABINEROS_CL.read_text(encoding="utf-8"))
            regiones = copia["regiones"]
            self.origen = f"copia del {copia['descargado']} (sitio no accesible: {str(error)[:120]})"
            fuente.version = f"Copia descargada el {copia['descargado']}"
            fuente.save(update_fields=["version"])
        registros = []
        for slug, region_codigo in REGIONES_CARABINEROS_CL.items():
            for u in regiones.get(slug, []):
                if u.get("type") == "prefectura" or not coordenadas_validas(u.get("latitude"), u.get("longitude")):
                    continue
                telefono = _texto(u.get("phone"))
                nombre = _texto(u.get("name"))
                if normalizar(nombre) in {"CARABINEROS", "CARABINEROS DE CHILE", ""}:
                    nombre = f"{titulo(_texto(u.get('type')))} {u.get('comuna') or ''}".strip()
                registros.append({
                    "clave_externa": f"ccl-{u['id']}",
                    "nombre": nombre,
                    "institucion": "Carabineros de Chile",
                    "categoria": ServicioEmergencia.Categoria.CARABINEROS,
                    "subcategoria": _texto(u.get("type")).lower(),
                    "region_codigo": region_codigo,
                    "region": REGIONES.get(region_codigo, ""),
                    "comuna": _texto(u.get("comuna")),
                    "direccion": titulo(_texto(u.get("address"))),
                    "latitud": float(u["latitude"]), "longitud": float(u["longitude"]),
                    "telefono": telefono,
                    "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA["carabineros"],
                    "atributos_originales": u,
                })
        return None, registros

    def escribir(self, fuente, registros):
        existentes = list(ServicioEmergencia.objects.filter(fuente__clave="carabineros-cuarteles")
                          .values("id", "latitud", "longitud", "subcategoria"))
        nuevos, enriquecidos, telefonos = [], 0, 0
        for registro in registros:
            lat, lon = registro["latitud"], registro["longitud"]
            candidato = min(((haversine_km(lat, lon, e["latitud"], e["longitud"]), e) for e in existentes
                             if abs(e["latitud"] - lat) < 0.01 and abs(e["longitud"] - lon) < 0.01),
                            key=lambda x: x[0], default=None)
            mismo = candidato and (candidato[0] <= DISTANCIA_MISMO_CUARTEL_KM or (
                candidato[0] <= DISTANCIA_MISMO_CUARTEL_TIPO_KM
                and candidato[1]["subcategoria"] in TIPOS_EQUIVALENTES.get(registro["subcategoria"], {registro["subcategoria"]})))
            if not mismo:
                nuevos.append(registro)
                continue
            cuartel = ServicioEmergencia.objects.get(pk=candidato[1]["id"])
            cuartel.atributos_originales = {**cuartel.atributos_originales, "carabineros_cl": registro["atributos_originales"]}
            campos = ["atributos_originales"]
            if registro["telefono"] and "telefono" not in cuartel.campos_bloqueados and cuartel.telefono != registro["telefono"]:
                cuartel.telefono = registro["telefono"]
                cuartel.atributos_originales["telefono_fuente"] = fuente.nombre
                campos.append("telefono")
                telefonos += 1
            cuartel.save(update_fields=campos + ["actualizado_en"])
            enriquecidos += 1
        resumen = aplicar_registros(ServicioEmergencia, fuente, nuevos)
        return {**resumen, "origen": getattr(self, "origen", ""), "cuarteles_enriquecidos": enriquecidos,
                "telefonos_agregados": telefonos, "unidades_nuevas": len(nuevos)}


# ---------------------------------------------------------------- DPA

class _AreasDPA(Importador):
    tipo = None

    def obtener(self, fuente):
        return None, self._registros()

    def _registros(self):
        # Los polígonos completos pesan ~2 MB por región y el servidor los rechaza en lote:
        # se piden generalizados (regiones ~300 m: solo se dibujan; comunas ~50 m: asignan la comuna por ubicación).
        for f in consultar_capa_arcgis(self.url, lote=self.lote, extra={"maxAllowableOffset": self.generalizacion, "geometryPrecision": "5"}):
            p = f["properties"]
            geometria, simple, (minx, miny, maxx, maxy), _ = preparar_poligono(
                f.pop("geometry"), tolerancia_calculo=float(self.generalizacion), descartar_islotes=True)
            codigo = str(p.get("CUT_COM") if self.tipo == "comuna" else p.get("CUT_REG")).zfill(5 if self.tipo == "comuna" else 2)
            region_codigo = str(p.get("CUT_REG")).zfill(2)
            yield {
                "tipo": self.tipo, "codigo": codigo,
                "nombre": titulo(_texto(p.get("COMUNA") if self.tipo == "comuna" else p.get("REGION"))),
                "region_codigo": region_codigo, "region_nombre": REGIONES.get(region_codigo, titulo(_texto(p.get("REGION")))),
                "geometria": geometria, "geometria_simplificada": simple,
                "min_lon": minx, "min_lat": miny, "max_lon": maxx, "max_lat": maxy,
                "atributos_originales": p,
            }

    def escribir(self, fuente, registros):
        resumen = {"creados": 0, "actualizados": 0}
        for registro in registros:
            registro = ajustar_largos(AreaAdministrativa, registro)
            _, creado = AreaAdministrativa.objects.update_or_create(
                tipo=registro.pop("tipo"), codigo=registro.pop("codigo"), defaults={**registro, "fuente": fuente},
            )
            resumen["creados" if creado else "actualizados"] += 1
        return resumen


class RegionesDPA(_AreasDPA):
    clave = "dpa-regiones"
    tipo = "region"
    lote = 1
    generalizacion = "0.003"
    minimo_registros = 16


class ComunasDPA(_AreasDPA):
    clave = "dpa-comunas"
    tipo = "comuna"
    lote = 5
    generalizacion = "0.0005"
    minimo_registros = 300


# ---------------------------------------------------------------- Shapefiles

def leer_shapefile_zip(contenido, encoding="utf-8"):
    """Devuelve (registros_dict, formas) del primer .shp del ZIP. Exige WGS84 o reproyecta con el .prj."""
    archivo = leer_zip(contenido)
    nombres = archivo.namelist()
    shp = next((n for n in nombres if n.lower().endswith(".shp")), None)
    if not shp:
        raise ErrorImportacion("El ZIP no contiene un archivo .shp")
    base = shp[:-4]
    partes = {ext: io.BytesIO(archivo.read(f"{base}.{ext}")) for ext in ("shp", "shx", "dbf") if f"{base}.{ext}" in nombres}
    if "dbf" not in partes:
        raise ErrorImportacion("El shapefile no trae .dbf")
    prj = archivo.read(f"{base}.prj").decode("utf-8", "ignore") if f"{base}.prj" in nombres else ""
    lector = shapefile.Reader(shp=partes["shp"], shx=partes.get("shx"), dbf=partes["dbf"], encoding=encoding)
    transformar = transformador_desde_prj(prj)
    filas = []
    for forma_registro in lector.iterShapeRecords():
        geo = forma_registro.shape.__geo_interface__ if forma_registro.shape.shapeType else None
        if geo and transformar:
            from shapely.geometry import mapping, shape
            from shapely.ops import transform
            geo = mapping(transform(transformar, shape(geo)))
        filas.append((forma_registro.record.as_dict(), geo))
    return filas


def transformador_desde_prj(prj):
    """None si ya es WGS84 geográfico; si no, función (x, y) -> (lon, lat) con PyProj."""
    if not prj or ("GEOGCS" in prj and "PROJCS" not in prj and "WGS" in prj.upper()):
        return None
    from pyproj import CRS, Transformer
    origen = CRS.from_wkt(prj)
    return Transformer.from_crs(origen, CRS.from_epsg(4326), always_xy=True).transform


class CuartelesBomberos(Importador):
    clave = "bomberos-catastro-2025"
    minimo_registros = 500

    def obtener(self, fuente):
        contenido = self.contenido or descargar(self.url, timeout=180)
        filas = leer_shapefile_zip(contenido)
        registros = []
        for atributos, geo in filas:
            lat, lon = atributos.get("LATITUD"), atributos.get("LONGITUD")
            if not coordenadas_validas(lat, lon) and geo:
                lon, lat = geo["coordinates"][:2]
            if not coordenadas_validas(lat, lon):
                continue
            cuerpo = _texto(atributos.get("CUERPO"))
            compania = _texto(atributos.get("N_COMPA"))
            direccion = _texto(atributos.get("DIRECCION"))
            region_codigo = _region_por_nombre(atributos.get("REGION"))
            clave = hashlib.sha1(f"{cuerpo}|{compania}|{direccion}|{round(lat, 5)}|{round(lon, 5)}".encode()).hexdigest()[:20]
            registros.append({
                "clave_externa": clave,
                "nombre": f"{compania} · Cuerpo de Bomberos de {cuerpo}".strip(" ·") if compania else f"Cuerpo de Bomberos de {cuerpo}",
                "institucion": f"Cuerpo de Bomberos de {cuerpo}" if cuerpo else "Bomberos de Chile",
                "categoria": ServicioEmergencia.Categoria.BOMBEROS,
                "subcategoria": normalizar(atributos.get("TIPOLOGIA_")).lower().replace(" ", "_") or "cuartel",
                "region_codigo": region_codigo,
                "region": REGIONES.get(region_codigo, ""),
                "direccion": direccion,
                "latitud": float(lat), "longitud": float(lon),
                "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA["bomberos"],
                "estado_operativo": _texto(atributos.get("ESTADO_CUA")),
                "codigo_institucional": compania,
                "atributos_originales": {k: v for k, v in atributos.items() if k != "GEOM_3857"},
            })
        return contenido, registros

    def escribir(self, fuente, registros):
        return aplicar_registros(ServicioEmergencia, fuente, registros)


# Tipos MINSAL que se importan como servicios de emergencia, con su subcategoría.
TIPOS_MINSAL = {
    "HOSPITAL": "hospital",
    "HOSPITAL DE DIA": "hospital",
    "CLINICA": "clinica",
    "SERVICIO DE ATENCION PRIMARIA DE URGENCIA SAPU": "sapu",
    "SERVICIO DE ATENCION PRIMARIA DE URGENCIA DE ALTA RESOLUTIVIDAD SAR": "sar",
    "SERVICIO DE URGENCIA RURAL SUR": "sur",
    "CENTRO DE SALUD FAMILIAR CESFAM": "cesfam",
}


class EstablecimientosMINSAL(Importador):
    clave = "minsal-establecimientos"
    minimo_registros = 1000

    def obtener(self, fuente):
        contenido = self.contenido or descargar(self.url, timeout=180)
        filas = leer_shapefile_zip(contenido)
        registros = []
        for a, geo in filas:
            tipo = normalizar(a.get("TIPO"))
            urgencia = normalizar(a.get("URGENCIA")) == "SI"
            subcategoria = TIPOS_MINSAL.get(tipo)
            if not subcategoria and not urgencia:
                continue
            lat, lon = a.get("LATITUD"), a.get("LONGITUD")
            if not coordenadas_validas(lat, lon):
                continue
            tipo_urgencia = _texto(a.get("TIPO_URGE"))
            if subcategoria in {"hospital", "clinica"} and urgencia and "HOSPITALARIA" in normalizar(tipo_urgencia):
                subcategoria = f"{subcategoria}_urgencia"
            region_codigo = _region_por_codigo(a.get("CUT_REGION") or a.get("COD_REG"))
            telefono = _texto(a.get("FONO"))
            registros.append({
                "clave_externa": str(int(a["COD_VIG"])) if a.get("COD_VIG") else f"ID-{a.get('ID')}",
                "nombre": _texto(a.get("NOMBRE")),
                "institucion": _texto(a.get("DEPENDENC")) or "Ministerio de Salud",
                "categoria": ServicioEmergencia.Categoria.SALUD,
                "subcategoria": subcategoria or "otro_con_urgencia",
                "region_codigo": region_codigo,
                "region": REGIONES.get(region_codigo, ""),
                "comuna": _texto(a.get("NOM_COMUNA") or a.get("NOM_COM")),
                "direccion": " ".join(x for x in (_texto(a.get("DIRECCION")), _texto(a.get("NUMERO"))) if x),
                "latitud": float(lat), "longitud": float(lon),
                "telefono": telefono,
                "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA["salud"] if urgencia else "",
                # Solo se marca urgencia cuando MINSAL lo informa (campo URGENCIA).
                "atencion_urgencia": urgencia,
                "horario": tipo_urgencia if urgencia and tipo_urgencia != "No Aplica" else "",
                "codigo_institucional": str(int(a["COD_VIG"])) if a.get("COD_VIG") else "",
                "estado_operativo": _texto(a.get("ESTADO")),
                "atributos_originales": {k: v for k, v in a.items() if k != "IR_GOOGLE"},
            })
        return contenido, registros

    def escribir(self, fuente, registros):
        return aplicar_registros(ServicioEmergencia, fuente, registros)


IMPORTADORES = {
    imp.clave: imp for imp in (
        RegionesDPA, ComunasDPA, CuadrantesCarabineros, CuartelesCarabineros, UnidadesCarabinerosCL, UnidadesPDI,
        CuartelesBomberos, EstablecimientosMINSAL,
    )
}

ORDEN_SINCRONIZACION = list(IMPORTADORES)

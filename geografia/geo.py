"""Utilidades geométricas (Shapely) y de normalización de texto."""
import json
import math
import re
import unicodedata

import shapely
from shapely.geometry import Point, shape
from shapely.validation import make_valid

# ~20 m: suficiente para dibujar, los cálculos usan la geometría original.
TOLERANCIA_SIMPLIFICACION = 0.0002
# Sobre este tamaño, make_valid usa cientos de MB (un cuadrante rural de Natales: 800 MB); buffer(0) repara
# la geometría con una fracción de la memoria.
MAX_VERTICES_MAKE_VALID = 50_000
# ~15 m alrededor del punto para detectar ubicaciones en el límite entre dos cuadrantes.
TOLERANCIA_LIMITE = 0.00015


# Topes de vértices por fila: un polígono de costa de fiordos (Magallanes) superaba los 10 MB y la base de
# producción cortó la conexión al recibirlo. Con estos topes ninguna fila pasa de ~1 MB.
MAX_VERTICES_CALCULO = 25_000
MAX_VERTICES_DIBUJO = 4_000


def simplificar_hasta(geom, tolerancia, max_vertices, descartar_islotes=False):
    """Simplifica con tolerancia creciente (máx. 10 intentos) hasta quedar bajo max_vertices.

    Un archipiélago no baja de 4 vértices por isla sin cambiar la topología: si descartar_islotes, se
    conservan las partes más grandes hasta caber (solo para dibujar; el cálculo conserva todas).
    """
    resultado = geom.simplify(tolerancia, preserve_topology=True) if tolerancia else geom
    for _ in range(10):
        if shapely.get_num_coordinates(resultado) <= max_vertices:
            return resultado
        tolerancia = (tolerancia or 0.00001) * 2
        resultado = geom.simplify(tolerancia, preserve_topology=True)
    if descartar_islotes and resultado.geom_type == "MultiPolygon":
        partes, total = [], 0
        for parte in sorted(resultado.geoms, key=lambda g: g.area, reverse=True):
            vertices = shapely.get_num_coordinates(parte)
            if partes and total + vertices > max_vertices:
                break
            partes.append(parte)
            total += vertices
        resultado = shapely.MultiPolygon(partes)
    return resultado


def preparar_poligono(geojson, tolerancia_calculo=0.00002, descartar_islotes=False):
    """Valida y repara la geometría. Devuelve (geometria, simplificada, bounds, centro) o lanza ValueError.

    La geometría de cálculo se generaliza a ~2 m (y más solo si excede MAX_VERTICES_CALCULO, lo que ocurre en
    costas de fiordos), muy por debajo de la tolerancia de 15 m usada para detectar límites.
    """
    geom = shape(geojson)
    if geom.is_empty:
        raise ValueError("Geometría vacía")
    if not geom.is_valid:
        geom = make_valid(geom) if shapely.get_num_coordinates(geom) <= MAX_VERTICES_MAKE_VALID else geom.buffer(0)
    if geom.geom_type == "GeometryCollection":
        poligonos = [g for g in geom.geoms if g.geom_type in ("Polygon", "MultiPolygon")]
        if not poligonos:
            raise ValueError("La geometría no contiene polígonos")
        from shapely.ops import unary_union
        geom = unary_union(poligonos)
    if geom.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError(f"Se esperaba un polígono y llegó {geom.geom_type}")
    geom = simplificar_hasta(geom, tolerancia_calculo, MAX_VERTICES_CALCULO, descartar_islotes=descartar_islotes)
    simple = simplificar_hasta(geom, TOLERANCIA_SIMPLIFICACION, MAX_VERTICES_DIBUJO, descartar_islotes=True)
    centro = geom.representative_point()
    return _json(geom), _json(simple), geom.bounds, (centro.y, centro.x)


def _json(geom):
    """GeoJSON con listas (igual que lo devuelve la base) en una sola conversión, sin copias intermedias."""
    return json.loads(shapely.to_geojson(geom))


def coordenadas_validas(lat, lon):
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    # Chile continental, insular y antártico quedan dentro de este rango.
    return -90 <= lat <= -15 and -115 <= lon <= -60 and not (lat == 0 and lon == 0)


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bbox_radio(lat, lon, radio_km):
    dlat = radio_km / 110.574
    dlon = radio_km / (111.320 * max(math.cos(math.radians(lat)), 0.01))
    return lon - dlon, lat - dlat, lon + dlon, lat + dlat


def punto(lat, lon):
    return Point(float(lon), float(lat))


def sin_tildes(texto):
    texto = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in texto if not unicodedata.combining(c))


def normalizar(texto):
    """Mayúsculas, sin tildes ni puntuación redundante: para comparar nombres entre fuentes."""
    texto = sin_tildes(texto).upper()
    texto = re.sub(r"[^\w\s]", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def normalizar_unidad(texto):
    """'7ma. Comisaría Renca' y '7MA. COM. RENCA' deben coincidir."""
    texto = normalizar(texto)
    reemplazos = {
        r"\bSUBCOMISARIA\b": "SUBCOM", r"\bSUBCOM\b": "SUBCOM", r"\bCOMISARIA\b": "COM",
        r"\bTENENCIA\b": "TEN", r"\bRETEN\b": "RET", r"\bDE\b": "", r"\bLA\b": "", r"\bEL\b": "",
    }
    for patron, nuevo in reemplazos.items():
        texto = re.sub(patron, nuevo, texto)
    return re.sub(r"\s+", " ", texto).strip()


def titulo(texto):
    """Título legible para nombres que vienen en mayúsculas (RENCA -> Renca)."""
    texto = re.sub(r"\s+", " ", str(texto or "")).strip()
    if not texto or not texto.isupper():
        return texto
    menores = {"De", "Del", "La", "Las", "Los", "Y", "El", "En"}
    palabras = [p.capitalize() for p in texto.lower().split(" ")]
    return " ".join(p if i == 0 or p not in menores else p.lower() for i, p in enumerate(palabras))

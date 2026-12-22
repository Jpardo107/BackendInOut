"""Catálogos fijos del módulo: regiones, números nacionales y fuentes oficiales conocidas."""

REGIONES = {
    "15": "Arica y Parinacota",
    "01": "Tarapacá",
    "02": "Antofagasta",
    "03": "Atacama",
    "04": "Coquimbo",
    "05": "Valparaíso",
    "13": "Metropolitana de Santiago",
    "06": "Libertador General Bernardo O'Higgins",
    "07": "Maule",
    "16": "Ñuble",
    "08": "Biobío",
    "09": "La Araucanía",
    "14": "Los Ríos",
    "10": "Los Lagos",
    "11": "Aysén del General Carlos Ibáñez del Campo",
    "12": "Magallanes y de la Antártica Chilena",
}

# Números nacionales. El 139 es de informaciones, no de emergencia.
NUMEROS_NACIONALES = [
    {"numero": "131", "institucion": "SAMU", "tipo": "emergencia", "categoria": "samu"},
    {"numero": "132", "institucion": "Bomberos", "tipo": "emergencia", "categoria": "bomberos"},
    {"numero": "133", "institucion": "Carabineros", "tipo": "emergencia", "categoria": "carabineros"},
    {"numero": "134", "institucion": "PDI", "tipo": "emergencia", "categoria": "pdi"},
    {"numero": "139", "institucion": "Informaciones de Carabineros", "tipo": "informacion", "categoria": "carabineros"},
]
NUMERO_EMERGENCIA_POR_CATEGORIA = {"samu": "131", "bomberos": "132", "carabineros": "133", "pdi": "134", "salud": "131"}

PENDIENTE_VERIFICACION = "Pendiente de verificación"

RADIOS_KM = [1, 3, 5, 10, 20]
CENTRO_INICIAL = {"lat": -33.45, "lon": -70.65, "region_codigo": "13"}

# Grupos del panel de resultados y del anexo (orden de presentación).
GRUPOS_SERVICIOS = [
    {"clave": "carabineros", "titulo": "Carabineros", "categorias": ["carabineros"],
     "subcategorias": ["comisaria", "subcomisaria", "tenencia", "reten"]},
    {"clave": "pdi", "titulo": "PDI", "categorias": ["pdi"]},
    {"clave": "bomberos", "titulo": "Bomberos", "categorias": ["bomberos"]},
    {"clave": "samu", "titulo": "SAMU", "categorias": ["samu"]},
    {"clave": "urgencia", "titulo": "Servicios de urgencia médica", "categorias": ["salud"], "solo_urgencia": True},
    {"clave": "seguridad_municipal", "titulo": "Seguridad municipal", "categorias": ["seguridad_municipal"]},
    {"clave": "mutualidad", "titulo": "Mutualidad", "categorias": ["mutualidad"]},
]

MINVU = "https://geoide.minvu.cl/server2/rest/services/INFORMACION_EXTERNA"

# Fuentes conocidas. La URL puede cambiarse desde el admin si la institución publica una versión nueva.
FUENTES = {
    "carabineros-cuadrantes": {
        "nombre": "Plan Cuadrante · Cuadrantes de Carabineros",
        "institucion": "Carabineros de Chile (publicado por MINVU / IDE Chile)",
        "url": f"{MINVU}/Carabineros/MapServer/1",
        "url_ficha": "https://geoportal.cl/geoportal/catalog/35002/plan-cuadrante",
        "tipo": "arcgis",
        "fecha_publicacion": "2018 (IDE Chile); años por cuadrante entre 2001 y 2017 (CUA_ANO)",
        "licencia": "Datos públicos IDE Chile",
        "observaciones": "La fecha del servidor no acredita vigencia de las delimitaciones. Validar con la unidad policial.",
    },
    "carabineros-cuarteles": {
        "nombre": "Cuarteles de Carabineros",
        "institucion": "Carabineros de Chile (publicado por MINVU / IDE Chile)",
        "url": f"{MINVU}/Carabineros/MapServer/0",
        "url_ficha": "https://geoportal.cl/geoportal/catalog/35003/cuarteles-de-carabineros",
        "tipo": "arcgis",
        "fecha_publicacion": "Campo HECHO: 2014",
        "licencia": "Datos públicos IDE Chile",
        "observaciones": "La fuente no trae teléfonos: quedan pendientes de verificación.",
    },
    "carabineros-unidades": {
        "nombre": "Unidades vigentes de Carabineros (carabineros.cl)",
        "institucion": "Carabineros de Chile",
        "url": "https://www.carabineros.cl/buscar-unidades",
        "url_ficha": "https://www.carabineros.cl/buscar-unidades",
        "tipo": "arcgis",
        "fecha_publicacion": "Publicación vigente del buscador oficial",
        "licencia": "Información pública institucional",
        "observaciones": "Aporta teléfonos de comisarías, subcomisarías, tenencias y retenes, y unidades que no estaban en la capa de 2014. "
                         "No publica teléfonos de cuadrante (se obtienen en el 139 o en cada comisaría).",
    },
    "pdi-unidades": {
        "nombre": "PDI · Unidades operativas",
        "institucion": "Policía de Investigaciones de Chile (publicado por MINVU)",
        "url": f"{MINVU}/PDI/MapServer/0",
        "url_ficha": "https://www.pdichile.cl/",
        "tipo": "arcgis",
        "licencia": "Datos públicos MINVU",
        "observaciones": "La fuente no trae teléfonos: quedan pendientes de verificación.",
    },
    "bomberos-catastro-2025": {
        "nombre": "Catastro Nacional de Cuarteles de Bomberos 2025",
        "institucion": "Junta Nacional de Cuerpos de Bomberos de Chile",
        "url": "https://geoportal.cl/bomberos/catalog/download/3f6271ef-787f-3a27-9821-307eebc2eecb",
        "url_ficha": "https://geoportal.cl/geoportal/catalog/42703/catastro-nacional-de-cuarteles-de-bomberos",
        "tipo": "shapefile",
        "fecha_publicacion": "2025",
        "licencia": "Datos públicos IDE Chile",
        "observaciones": "La fuente no trae teléfonos ni comuna: la comuna se asigna por ubicación.",
    },
    "minsal-establecimientos": {
        "nombre": "Establecimientos de salud (IDE MINSAL)",
        "institucion": "Ministerio de Salud",
        "url": "https://www.minsal.cl/wp-content/uploads/2026/08/ESTABLECIMIENTOS_12062026_DES.zip",
        "url_ficha": "https://www.minsal.cl/ide-minsal-geoportal-descarga-de-datos/",
        "tipo": "shapefile",
        "fecha_publicacion": "12-06-2026",
        "licencia": "Datos públicos MINSAL",
        "observaciones": "El nombre del archivo cambia con cada publicación: actualizar la URL desde la página de descarga.",
    },
    "dpa-regiones": {
        "nombre": "División político-administrativa · Regiones",
        "institucion": "MINVU (DPA)",
        "url": f"{MINVU}/DPA/MapServer/1",
        "tipo": "arcgis",
        "licencia": "Datos públicos MINVU",
        "observaciones": "Geometría generalizada a ~300 m (solo visualización).",
    },
    "dpa-comunas": {
        "nombre": "División político-administrativa · Comunas",
        "institucion": "MINVU (DPA)",
        "url": f"{MINVU}/DPA/MapServer/5",
        "tipo": "arcgis",
        "licencia": "Datos públicos MINVU",
        "observaciones": "Geometría generalizada a ~50 m (asignación de comuna por ubicación).",
    },
    "osm-complementaria": {
        "nombre": "OpenStreetMap (Overpass API) · complementaria",
        "institucion": "Colaboradores de OpenStreetMap",
        "url": "https://overpass-api.de/api/interpreter",
        "url_ficha": "https://www.openstreetmap.org/copyright",
        "tipo": "osm",
        "oficial": False,
        "licencia": "ODbL 1.0 · © colaboradores de OpenStreetMap",
        "frecuencia_dias": 0,
        "observaciones": "Solo detecta posibles establecimientos faltantes; quedan pendientes de verificación y nunca reemplazan datos oficiales.",
    },
    "osm-mutualidad": {
        "nombre": "Centros Mutual de Seguridad CChC (OpenStreetMap)",
        "institucion": "Colaboradores de OpenStreetMap",
        "url": "https://overpass-api.de/api/interpreter",
        "url_ficha": "https://www.openstreetmap.org/copyright",
        "tipo": "osm",
        "oficial": False,
        "licencia": "ODbL 1.0 · © colaboradores de OpenStreetMap",
        "frecuencia_dias": 0,
        "observaciones": "La Mutual no publica su red en un formato que se pueda leer automáticamente: los centros se "
                         "precargan desde OSM y el horario (24 h o semanal) se confirma a mano en Georreferenciación.",
    },
}

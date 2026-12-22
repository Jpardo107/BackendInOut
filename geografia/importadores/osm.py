"""OpenStreetMap (Overpass) como fuente complementaria.

Nunca reemplaza datos oficiales: solo agrega posibles establecimientos que no existen en las fuentes
oficiales (no hay uno de la misma categoría a menos de 150 m), y siempre como «Pendiente de verificación».
Se consulta por región (bbox) para respetar los límites de uso de Overpass.
"""
import json
from pathlib import Path

from ..constantes import NUMERO_EMERGENCIA_POR_CATEGORIA, REGIONES
from ..geo import bbox_radio, coordenadas_validas, haversine_km
from ..models import AreaAdministrativa, EstadoVerificacion, ServicioEmergencia
from .base import ErrorImportacion, Importador, aplicar_registros, descargar_json

DISTANCIA_DUPLICADO_KM = 0.15

ETIQUETAS = [
    ('amenity', 'police', 'carabineros', 'policia'),
    ('amenity', 'fire_station', 'bomberos', 'cuartel'),
    ('amenity', 'hospital', 'salud', 'hospital'),
    ('amenity', 'clinic', 'salud', 'clinica'),
    ('emergency', 'ambulance_station', 'samu', 'base_ambulancias'),
]


class ComplementariaOSM(Importador):
    clave = "osm-complementaria"
    minimo_registros = 0

    def __init__(self, region_codigo="13", **opciones):
        super().__init__(**opciones)
        self.region_codigo = region_codigo

    def _bbox(self):
        region = AreaAdministrativa.objects.filter(tipo="region", codigo=self.region_codigo).first()
        if region:
            return region.min_lat, region.min_lon, region.max_lat, region.max_lon
        if self.region_codigo == "13":
            minx, miny, maxx, maxy = bbox_radio(-33.45, -70.65, 60)
            return miny, minx, maxy, maxx
        raise ErrorImportacion("Importa primero las regiones (dpa-regiones) para consultar OSM por región.")

    def obtener(self, fuente):
        s, w, n, e = self._bbox()
        filtros = "".join(f'nwr["{k}"="{v}"]({s},{w},{n},{e});' for k, v, _, _ in ETIQUETAS)
        consulta = f"[out:json][timeout:120];({filtros});out center tags;"
        datos = descargar_json(self.url, data={"data": consulta})
        elementos = datos.get("elements") or []
        oficiales = list(ServicioEmergencia.objects.exclude(fuente__clave=self.clave)
                         .filter(latitud__gte=s, latitud__lte=n, longitud__gte=w, longitud__lte=e)
                         .values("categoria", "latitud", "longitud"))
        registros, duplicados = [], 0
        for el in elementos:
            tags = el.get("tags") or {}
            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            etiqueta = next(((c, sub) for k, v, c, sub in ETIQUETAS if tags.get(k) == v), None)
            if not etiqueta or not coordenadas_validas(lat, lon) or not tags.get("name"):
                continue
            categoria, subcategoria = etiqueta
            if categoria == "carabineros" and "PDI" in tags.get("name", "").upper():
                categoria, subcategoria = "pdi", "cuartel"
            if any(o["categoria"] == categoria and haversine_km(lat, lon, o["latitud"], o["longitud"]) <= DISTANCIA_DUPLICADO_KM for o in oficiales):
                duplicados += 1
                continue
            direccion = " ".join(x for x in (tags.get("addr:street", ""), tags.get("addr:housenumber", "")) if x)
            registros.append({
                "clave_externa": f"{el['type']}/{el['id']}",
                "nombre": tags["name"], "institucion": tags.get("operator", ""),
                "categoria": categoria, "subcategoria": subcategoria,
                "region_codigo": self.region_codigo, "region": REGIONES.get(self.region_codigo, ""),
                "comuna": tags.get("addr:city", ""), "direccion": direccion,
                "latitud": float(lat), "longitud": float(lon),
                "telefono": tags.get("phone", "") or tags.get("contact:phone", ""),
                "telefono_emergencia": NUMERO_EMERGENCIA_POR_CATEGORIA.get(categoria, ""),
                "sitio_web": (tags.get("website") or "")[:300],
                "horario": tags.get("opening_hours", "")[:200],
                "observaciones": "Detectado en OpenStreetMap; verificar con la institución antes de usar.",
                "atributos_originales": tags,
            })
        self.duplicados = duplicados
        return elementos, registros

    def escribir(self, fuente, registros):
        resumen = aplicar_registros(ServicioEmergencia, fuente, registros, desactivar_faltantes=False,
                                    estado_nuevo=EstadoVerificacion.PENDIENTE)
        resumen["omitidos_por_existir_en_fuente_oficial"] = self.duplicados
        return resumen


# Espejos de Overpass: el servidor principal suele estar saturado.
COPIA_MUTUAL = Path(__file__).resolve().parent.parent / "datos" / "mutual_osm.json"
ESPEJOS_OVERPASS = ["https://overpass.kumi.systems/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
SUBCATEGORIA_MUTUAL = {"hospital": "hospital", "clinic": "clinica", "doctors": "centro_atencion"}


class MutualidadOSM(ComplementariaOSM):
    """Centros de atención de la Mutual de Seguridad CChC desde OpenStreetMap (quedan pendientes de verificación).

    Se marca «24 horas» solo si OSM lo informa (opening_hours=24/7 o servicio de urgencia); el resto del horario se
    completa a mano. Las oficinas administrativas (sin atención de salud) no se cargan.
    """
    clave = "osm-mutualidad"

    def obtener(self, fuente):
        s, w, n, e = self._bbox()
        caja = f"({s},{w},{n},{e})"
        nombre = '"name"~"Mutual de Seguridad",i'
        consulta = (f"[out:json][timeout:120];(nwr[{nombre}][\"amenity\"~\"^(hospital|clinic|doctors)$\"]{caja};"
                    f"nwr[{nombre}][\"healthcare\"]{caja};);out center tags;")
        datos, ultimo_error = None, None
        for url in [self.url, *ESPEJOS_OVERPASS]:
            try:
                datos = descargar_json(url, data={"data": consulta})
                break
            except ErrorImportacion as error:
                ultimo_error = error
        if datos is None:
            # Overpass suele estar saturado: se usa la copia guardada en el repositorio (con su fecha).
            if not COPIA_MUTUAL.exists():
                raise ultimo_error or ErrorImportacion("Overpass no respondió.")
            datos = json.loads(COPIA_MUTUAL.read_text(encoding="utf-8"))
            fuente.version = f"Copia OSM del {datos.get('descargado', 's/f')} (Overpass no respondió)"
            fuente.save(update_fields=["version"])
        from ..servicios import comuna_de_punto

        elementos = datos.get("elements") or []
        registros = []
        for el in elementos:
            tags = el.get("tags") or {}
            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            if not coordenadas_validas(lat, lon) or not tags.get("name") or not (s <= lat <= n and w <= lon <= e):
                continue
            comuna = comuna_de_punto(lat, lon)
            if comuna and comuna.region_codigo != self.region_codigo:
                continue
            tipo = tags.get("amenity") or "doctors"
            horario = tags.get("opening_hours", "")
            veinticuatro = horario.strip() == "24/7" or tags.get("emergency") == "yes"
            direccion = " ".join(x for x in (tags.get("addr:street", ""), tags.get("addr:housenumber", "")) if x)
            registro = {
                "clave_externa": f"{el['type']}/{el['id']}",
                # Varios centros se llaman solo «Mutual de Seguridad»: se agrega la comuna para distinguirlos.
                "nombre": (f"{tags['name']} · {comuna.nombre}" if comuna and tags["name"].strip().lower() == "mutual de seguridad"
                           else tags["name"]),
                "institucion": "Mutual de Seguridad CChC",
                "categoria": "mutualidad", "subcategoria": SUBCATEGORIA_MUTUAL.get(tipo, "centro_atencion"),
                "region_codigo": self.region_codigo, "region": REGIONES.get(self.region_codigo, ""),
                "comuna": comuna.nombre if comuna else tags.get("addr:city", ""), "direccion": direccion,
                "latitud": float(lat), "longitud": float(lon),
                "telefono": tags.get("phone", "") or tags.get("contact:phone", ""),
                "sitio_web": (tags.get("website") or "")[:300],
                "horario": horario[:200],
                "observaciones": "Detectado en OpenStreetMap; confirmar dirección, teléfono y horario con la Mutual.",
                "atributos_originales": tags,
            }
            if veinticuatro:
                registro["atiende_24h"] = True
            registros.append(registro)
        self.duplicados = 0
        return elementos, registros

"""Servicios geoespaciales: ubicación de cuadrante, cercanía, geocodificación, rutas y ficha de la instalación."""
import hashlib
import json
import threading
import time

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from shapely.geometry import shape
from shapely.strtree import STRtree

from .constantes import GRUPOS_SERVICIOS, PENDIENTE_VERIFICACION, REGIONES
from .geo import TOLERANCIA_LIMITE, bbox_radio, coordenadas_validas, haversine_km, normalizar, normalizar_unidad, punto
from .importadores.base import ErrorImportacion, descargar_json
from .models import AreaAdministrativa, ConsultaExterna, CuadrantePolicial, EstadoVerificacion, ServicioEmergencia

SUBCATEGORIAS_CUARTEL = {"comisaria", "subcomisaria", "tenencia", "reten"}


# ---------------------------------------------------------------- cuadrantes

def _cuadrantes_que_tocan(lat, lon, margen=0.0):
    return CuadrantePolicial.objects.filter(
        min_lon__lte=lon + margen, max_lon__gte=lon - margen, min_lat__lte=lat + margen, max_lat__gte=lat - margen,
    ).exclude(estado_verificacion=EstadoVerificacion.DESACTUALIZADO)


def resumen_cuadrante(c):
    return {
        "id": c.id, "numero": c.numero, "codigo_oficial": c.codigo_oficial, "comuna": c.comuna, "region": c.region,
        "unidad": c.unidad, "destacamento": c.destacamento, "prefectura": c.prefectura, "zona": c.zona,
        "descripcion": c.descripcion, "tipo": c.tipo, "anio": c.anio, "vigencia": c.vigencia,
        "telefono": c.telefono or PENDIENTE_VERIFICACION, "estado_verificacion": c.estado_verificacion,
        "fuente": c.fuente.nombre,
    }


def ubicar_cuadrante(lat, lon):
    """Punto en polígono. Nunca asigna el cuadrante «más cercano» si el punto no está contenido en ninguno.

    estado: 'unico' (un cuadrante), 'limite' (el punto toca más de uno: validar a mano) o 'sin_cobertura'.
    """
    p = punto(lat, lon)
    zona_limite = p.buffer(TOLERANCIA_LIMITE)
    contenedores, cercanos = [], []
    for c in _cuadrantes_que_tocan(lat, lon, TOLERANCIA_LIMITE).select_related("fuente"):
        geometria = shape(c.geometria)
        if geometria.covers(p):
            contenedores.append(c)
        elif geometria.intersects(zona_limite):
            cercanos.append(c)
    if not contenedores and not cercanos:
        estado = "sin_cobertura"
    elif len(contenedores) == 1 and not cercanos:
        estado = "unico"
    else:
        # Dos o más cuadrantes, o un punto fuera pero a metros de uno: lo decide una persona.
        estado = "limite"
    candidatos = contenedores + cercanos
    return {
        "estado": estado,
        "cuadrantes": [{**resumen_cuadrante(c), "contiene_punto": c in contenedores} for c in candidatos],
        "mensaje": {
            "unico": "Ubicación contenida en un cuadrante.",
            "limite": "La ubicación está en el límite entre cuadrantes: confirma cuál corresponde.",
            "sin_cobertura": "No hay cuadrantes cargados que cubran esta ubicación.",
        }[estado],
    }


# ---------------------------------------------------------------- servicios de emergencia

def serializar_servicio(s, lat=None, lon=None):
    datos = {
        "id": s.id, "nombre": s.nombre, "institucion": s.institucion, "categoria": s.categoria,
        "subcategoria": s.subcategoria, "region": s.region, "comuna": s.comuna, "direccion": s.direccion,
        "latitud": s.latitud, "longitud": s.longitud,
        "telefono": s.telefono or PENDIENTE_VERIFICACION, "telefono_verificado": bool(s.telefono),
        "telefono_fuente": (s.atributos_originales or {}).get("telefono_fuente") or (s.fuente.nombre if s.telefono else ""),
        "telefono_emergencia": s.telefono_emergencia, "horario": s.horario,
        "atiende_24h": s.atiende_24h, "horario_semanal": s.horario_semanal or {},
        "atencion_urgencia": s.atencion_urgencia, "sitio_web": s.sitio_web,
        "estado_verificacion": s.estado_verificacion, "estado_operativo": s.estado_operativo,
        "fuente": s.fuente.nombre, "fuente_oficial": s.fuente.oficial,
        "verificado_en": s.verificado_en, "importado_en": s.importado_en,
    }
    if lat is not None:
        datos["distancia_km"] = round(haversine_km(lat, lon, s.latitud, s.longitud), 2)
    return datos


def _servicios_en_radio(lat, lon, radio_km):
    minx, miny, maxx, maxy = bbox_radio(lat, lon, radio_km)
    return (ServicioEmergencia.objects.filter(
        activo=True, latitud__gte=miny, latitud__lte=maxy, longitud__gte=minx, longitud__lte=maxx,
    ).exclude(estado_verificacion=EstadoVerificacion.DESACTUALIZADO)
        # Lo detectado en OpenStreetMap solo se ofrece una vez verificado por un administrador.
        .exclude(fuente__tipo="osm", estado_verificacion__in=[EstadoVerificacion.PENDIENTE, EstadoVerificacion.CONFLICTO])
        .select_related("fuente"))


def servicios_cercanos(lat, lon, radio_km=5, por_grupo=3, grupos=None):
    """Los N más cercanos por grupo del panel (en línea recta, dentro del radio)."""
    candidatos = []
    for s in _servicios_en_radio(lat, lon, radio_km):
        distancia = haversine_km(lat, lon, s.latitud, s.longitud)
        if distancia <= radio_km:
            candidatos.append((distancia, s))
    candidatos.sort(key=lambda x: x[0])
    resultado = []
    for grupo in GRUPOS_SERVICIOS:
        if grupos and grupo["clave"] not in grupos:
            continue
        elegidos = [
            s for _, s in candidatos
            if s.categoria in grupo["categorias"]
            and (not grupo.get("subcategorias") or s.subcategoria in grupo["subcategorias"])
            and (not grupo.get("solo_urgencia") or s.atencion_urgencia is True)
        ][:por_grupo]
        resultado.append({"clave": grupo["clave"], "titulo": grupo["titulo"],
                          "servicios": [serializar_servicio(s, lat, lon) for s in elegidos]})
    return resultado


def unidad_jurisdiccional(cuadrante):
    """Cuartel que corresponde por jurisdicción al cuadrante (por nombre/código), no por distancia."""
    if not cuadrante or not cuadrante.unidad:
        return None
    qs = ServicioEmergencia.objects.filter(categoria=ServicioEmergencia.Categoria.CARABINEROS, activo=True).select_related("fuente")
    objetivo = normalizar_unidad(cuadrante.unidad)
    candidatos = [s for s in qs.filter(Q(region_codigo=cuadrante.region_codigo) | Q(region_codigo=""))
                  if normalizar_unidad(s.nombre) == objetivo]
    if len(candidatos) == 1:
        return candidatos[0]
    if len(candidatos) > 1 and cuadrante.comuna:
        misma_comuna = [s for s in candidatos if normalizar(s.comuna) == normalizar(cuadrante.comuna)]
        if len(misma_comuna) == 1:
            return misma_comuna[0]
    return None


def cuartel_mas_cercano(lat, lon, radio_km=20):
    cercanos = [
        (haversine_km(lat, lon, s.latitud, s.longitud), s)
        for s in _servicios_en_radio(lat, lon, radio_km).filter(
            categoria=ServicioEmergencia.Categoria.CARABINEROS, subcategoria__in=SUBCATEGORIAS_CUARTEL)
    ]
    return min(cercanos, key=lambda x: x[0])[1] if cercanos else None


def completar_comunas():
    """Región según los límites comunales vigentes (DPA) y comuna cuando la fuente no la trae.

    Las capas de Carabineros son anteriores a la creación de Ñuble (2018) y codifican esas comunas como
    Biobío: la región se recalcula por ubicación para que los filtros regionales sean correctos.
    """
    # Se construye cada polígono de a uno (sin cargar todo el JSON de una vez): cabe en 512 MB.
    comunas, geometrias = [], []
    for codigo, nombre, region_codigo, region_nombre, geometria in (
            AreaAdministrativa.objects.filter(tipo="comuna")
            .values_list("codigo", "nombre", "region_codigo", "region_nombre", "geometria").iterator(chunk_size=10)):
        comunas.append(AreaAdministrativa(codigo=codigo, nombre=nombre, region_codigo=region_codigo, region_nombre=region_nombre))
        geometrias.append(shape(geometria))
    if not comunas:
        return 0
    arbol = STRtree(geometrias)

    def comuna_en(lat, lon):
        p = punto(lat, lon)
        for indice in arbol.query(p):
            if geometrias[indice].covers(p):
                return comunas[indice]
        return None

    actualizados = 0
    for s in ServicioEmergencia.objects.only("latitud", "longitud", "comuna", "region_codigo", "region").iterator(chunk_size=500):
        comuna = comuna_en(s.latitud, s.longitud)
        if not comuna:
            continue
        cambios = {"region_codigo": comuna.region_codigo, "region": REGIONES.get(comuna.region_codigo, comuna.region_nombre)}
        if not s.comuna:
            cambios["comuna"] = comuna.nombre
        if any(getattr(s, k) != v for k, v in cambios.items()):
            ServicioEmergencia.objects.filter(pk=s.pk).update(**cambios)
            actualizados += 1
    for c in CuadrantePolicial.objects.only("centro_lat", "centro_lon", "comuna", "region_codigo", "region").iterator(chunk_size=500):
        comuna = comuna_en(c.centro_lat, c.centro_lon)
        if not comuna:
            continue
        cambios = {"region_codigo": comuna.region_codigo, "region": REGIONES.get(comuna.region_codigo, comuna.region_nombre)}
        if not c.comuna:
            cambios["comuna"] = comuna.nombre
        if any(getattr(c, k) != v for k, v in cambios.items()):
            CuadrantePolicial.objects.filter(pk=c.pk).update(**cambios)
            actualizados += 1
    return actualizados


def comuna_de_punto(lat, lon):
    p = punto(lat, lon)
    for c in AreaAdministrativa.objects.filter(tipo="comuna", min_lon__lte=lon, max_lon__gte=lon, min_lat__lte=lat, max_lat__gte=lat):
        if shape(c.geometria).covers(p):
            return c
    return None


# ---------------------------------------------------------------- proveedores externos (con caché)

_ultima_consulta_geocoder = 0.0
_bloqueo_geocoder = threading.Lock()


def _cache(tipo, clave_dict, calcular):
    clave = hashlib.sha256(json.dumps(clave_dict, sort_keys=True).encode()).hexdigest()
    guardada = ConsultaExterna.objects.filter(tipo=tipo, clave=clave).first()
    if guardada:
        return guardada.respuesta
    respuesta = calcular()
    ConsultaExterna.objects.update_or_create(tipo=tipo, clave=clave, defaults={"respuesta": respuesta})
    return respuesta


def geocodificar(texto):
    """Proveedor configurable (por defecto Nominatim, 1 consulta/s, solo bajo pedido explícito)."""
    texto = " ".join(str(texto or "").split())
    if len(texto) < 4:
        raise ValueError("Escribe al menos 4 caracteres.")
    proveedor = getattr(settings, "GEOCODER_PROVIDER", "nominatim")
    url = getattr(settings, "GEOCODER_URL", "https://nominatim.openstreetmap.org/search")
    if proveedor != "nominatim":
        raise ErrorImportacion(f"Proveedor de geocodificación no soportado: {proveedor}")

    def consultar():
        global _ultima_consulta_geocoder
        with _bloqueo_geocoder:
            espera = 1.0 - (time.monotonic() - _ultima_consulta_geocoder)
            if espera > 0:
                time.sleep(espera)
            datos = descargar_json(url, params={
                "q": texto, "format": "jsonv2", "countrycodes": "cl", "limit": 5, "addressdetails": 1,
                **({"email": settings.GEOCODER_EMAIL} if getattr(settings, "GEOCODER_EMAIL", "") else {}),
            })
            _ultima_consulta_geocoder = time.monotonic()
        return [{
            "etiqueta": d.get("display_name"), "latitud": float(d["lat"]), "longitud": float(d["lon"]),
            "tipo": d.get("type"), "importancia": d.get("importance"),
            "comuna": (d.get("address") or {}).get("city") or (d.get("address") or {}).get("town")
            or (d.get("address") or {}).get("municipality") or "",
        } for d in datos]

    return {"proveedor": proveedor, "atribucion": "© colaboradores de OpenStreetMap (Nominatim)",
            "resultados": _cache("geocode", {"q": texto.lower(), "p": proveedor}, consultar)}


def ruta(origen, destino):
    """Ruta vehicular bajo demanda (OSRM configurable). Es una estimación, no un tiempo de respuesta."""
    (lat1, lon1), (lat2, lon2) = origen, destino
    if not (coordenadas_validas(lat1, lon1) and coordenadas_validas(lat2, lon2)):
        raise ValueError("Coordenadas inválidas.")
    base = getattr(settings, "ROUTING_URL", "https://router.project-osrm.org").rstrip("/")
    perfil = getattr(settings, "ROUTING_PROFILE", "driving")
    clave = {"o": [round(lat1, 5), round(lon1, 5)], "d": [round(lat2, 5), round(lon2, 5)], "u": base, "p": perfil}

    def consultar():
        datos = descargar_json(f"{base}/route/v1/{perfil}/{lon1},{lat1};{lon2},{lat2}",
                               params={"overview": "simplified", "geometries": "geojson"})
        if datos.get("code") != "Ok" or not datos.get("routes"):
            raise ErrorImportacion(f"El motor de rutas no encontró ruta: {datos.get('code')}")
        r = datos["routes"][0]
        return {"distancia_km": round(r["distance"] / 1000, 2), "duracion_min": round(r["duration"] / 60, 1),
                "geometria": r["geometry"]}

    resultado = _cache("route", clave, consultar)
    return {**resultado, "distancia_lineal_km": round(haversine_km(lat1, lon1, lat2, lon2), 2),
            "proveedor": base, "aviso": "Tiempo estimado de desplazamiento vehicular; no es un tiempo garantizado de respuesta."}


# ---------------------------------------------------------------- ficha de la instalación

def analizar(perfil, lat, lon, radio_km=5, usuario=None, calcular_rutas=False):
    """Calcula cuadrante, unidades y servicios cercanos y los guarda en el perfil (sin validarlo)."""
    if not coordenadas_validas(lat, lon):
        raise ValueError("Coordenadas inválidas.")
    ubicacion = ubicar_cuadrante(lat, lon)
    cuadrante = None
    if ubicacion["estado"] == "unico":
        cuadrante = CuadrantePolicial.objects.get(pk=next(c["id"] for c in ubicacion["cuadrantes"] if c["contiene_punto"]))
    comuna = comuna_de_punto(lat, lon)
    grupos = servicios_cercanos(lat, lon, radio_km)
    servicios = []
    for grupo in grupos:
        for indice, s in enumerate(grupo["servicios"]):
            item = {"servicio": s["id"], "grupo": grupo["clave"], "distancia_km": s["distancia_km"], "incluir": indice == 0}
            if calcular_rutas and indice == 0:
                try:
                    r = ruta((lat, lon), (s["latitud"], s["longitud"]))
                    item.update(ruta_km=r["distancia_km"], ruta_min=r["duracion_min"])
                except (ErrorImportacion, ValueError):
                    pass
            servicios.append(item)
    perfil.latitud, perfil.longitud = lat, lon
    perfil.comuna = comuna.nombre if comuna else perfil.comuna
    perfil.region_codigo = comuna.region_codigo if comuna else perfil.region_codigo
    perfil.cuadrante = cuadrante
    perfil.cuadrantes_candidatos = ubicacion["cuadrantes"]
    perfil.sin_cobertura_cuadrante = ubicacion["estado"] == "sin_cobertura"
    referencia = cuadrante
    if not referencia and ubicacion["estado"] == "limite":
        # Si todos los candidatos dependen de la misma unidad, la jurisdicción no está en duda.
        unidades = {c["unidad"] for c in ubicacion["cuadrantes"]}
        if len(unidades) == 1:
            referencia = CuadrantePolicial.objects.get(pk=ubicacion["cuadrantes"][0]["id"])
    perfil.unidad_jurisdiccional = unidad_jurisdiccional(referencia)
    perfil.unidad_cercana = cuartel_mas_cercano(lat, lon)
    # Para la ficha y el anexo: la mutual que atiende de noche, fines de semana y festivos (siempre abierta).
    from . import mutual
    perfil.mutualidad = mutual.mas_cercana_abierta(lat, lon, mutual._momento_referencia(*mutual.REFERENCIA_FUERA)) or perfil.mutualidad
    perfil.servicios = servicios
    perfil.generado_en = timezone.now()
    perfil.validado_en = None
    perfil.validado_por = None
    perfil.actualizado_por = usuario
    perfil.save()
    return {"ubicacion": ubicacion, "grupos": grupos}


def ficha(perfil):
    """Representación completa del perfil para el panel de resultados y los informes."""
    from . import mutual

    servicios_ids = [s["servicio"] for s in perfil.servicios]
    por_id = {s.id: s for s in ServicioEmergencia.objects.filter(id__in=servicios_ids).select_related("fuente")}
    servicios = []
    for item in perfil.servicios:
        s = por_id.get(item["servicio"])
        if s:
            servicios.append({**serializar_servicio(s), **{k: v for k, v in item.items() if k != "servicio"}})
    inst = perfil.instalacion
    lat, lon = perfil.latitud, perfil.longitud
    return {
        "instalacion": {"id": inst.id, "nombre": inst.nombre, "direccion": inst.direccion, "comuna": inst.comuna},
        "direccion": perfil.direccion or inst.direccion,
        "latitud": lat, "longitud": lon, "coordenadas_verificadas": perfil.coordenadas_verificadas,
        "comuna": perfil.comuna, "region": REGIONES.get(perfil.region_codigo, ""),
        "cuadrante": resumen_cuadrante(perfil.cuadrante) if perfil.cuadrante else None,
        "cuadrantes_candidatos": perfil.cuadrantes_candidatos,
        "sin_cobertura_cuadrante": perfil.sin_cobertura_cuadrante,
        "unidad_jurisdiccional": serializar_servicio(perfil.unidad_jurisdiccional, lat, lon) if perfil.unidad_jurisdiccional else None,
        "unidad_cercana": serializar_servicio(perfil.unidad_cercana, lat, lon) if perfil.unidad_cercana and lat is not None else None,
        "mutualidad": serializar_servicio(perfil.mutualidad, lat, lon) if perfil.mutualidad and lat is not None else None,
        # La mutual más cercana que está atendiendo en este momento (y las de referencia hábil / fuera de horario).
        "mutual": mutual.resumen(lat, lon),
        "servicios": servicios,
        "contactos": perfil.contactos,
        "observaciones": perfil.observaciones,
        "generado_en": perfil.generado_en,
        "validado_en": perfil.validado_en,
        "validado_por": str(perfil.validado_por) if perfil.validado_por else "",
    }

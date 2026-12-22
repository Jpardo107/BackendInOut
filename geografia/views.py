import math

from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from instalacion.models import Instalacion
from user.acceso import AccesoDirectivas, tiene_acceso_directivas

from . import mutual, reportes, servicios
from .constantes import CENTRO_INICIAL, FUENTES, GRUPOS_SERVICIOS, NUMEROS_NACIONALES, RADIOS_KM, REGIONES
from .geo import coordenadas_validas, haversine_km, normalizar
from .importadores.archivos import ArchivoCuadrantes, ArchivoServicios, slug_archivo
from .importadores.base import ErrorImportacion
from .importadores.oficiales import IMPORTADORES
from .importadores.osm import ComplementariaOSM, MutualidadOSM
from .models import (
    AreaAdministrativa, CambioGeografico, CuadrantePolicial, EstadoVerificacion, FuenteGeografica,
    PerfilEmergenciaInstalacion, ServicioEmergencia,
)
from .sincronizacion import sincronizar

CARGOS_ADMIN = ("admin", "gerente", "subgerente", "coordinador de operaciones", "controller")


def es_admin_geo(usuario):
    cargo = str(getattr(getattr(usuario, "cargo", None), "nombre", "") or "").lower()
    return bool(usuario and usuario.is_authenticated and (
        usuario.is_staff or usuario.is_superuser or any(c in cargo for c in CARGOS_ADMIN)))


class EsAdminGeo(permissions.BasePermission):
    message = "Solo administradores autorizados pueden modificar la información geográfica."

    def has_permission(self, request, view):
        if not tiene_acceso_directivas(request.user):
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        return es_admin_geo(request.user)


class GeoView(APIView):
    """Todo el módulo queda restringido a los usuarios de settings.ACCESO_DIRECTIVAS."""

    permission_classes = [AccesoDirectivas]


# ---------------------------------------------------------------- utilidades

def _float(params, nombre, requerido=True):
    valor = params.get(nombre)
    if valor in (None, ""):
        if requerido:
            raise ValidationError({nombre: "Requerido."})
        return None
    try:
        numero = float(str(valor).replace(",", "."))
    except ValueError:
        raise ValidationError({nombre: "Debe ser numérico."})
    if not math.isfinite(numero):
        raise ValidationError({nombre: "Debe ser numérico."})
    return numero


def _latlon(params, prefijo=""):
    lat, lon = _float(params, f"{prefijo}lat"), _float(params, f"{prefijo}lon")
    if not coordenadas_validas(lat, lon):
        raise ValidationError({"lat": "Coordenadas fuera de Chile."})
    return lat, lon


def _bbox(params):
    texto = params.get("bbox")
    if not texto:
        return None
    try:
        minx, miny, maxx, maxy = (float(v) for v in texto.split(","))
    except ValueError:
        raise ValidationError({"bbox": "Formato: minLon,minLat,maxLon,maxLat"})
    if maxx <= minx or maxy <= miny or (maxx - minx) * (maxy - miny) > 25:
        raise ValidationError({"bbox": "Caja inválida o demasiado grande (acerca el mapa)."})
    return minx, miny, maxx, maxy


def _paginar(request, qs, defecto=200, maximo=2000):
    try:
        limite = min(max(int(request.query_params.get("limit", defecto)), 1), maximo)
        desplazamiento = max(int(request.query_params.get("offset", 0)), 0)
    except ValueError:
        raise ValidationError({"limit": "Debe ser entero."})
    total = qs.count()
    return total, limite, desplazamiento, qs[desplazamiento:desplazamiento + limite]


def instantanea(objeto, campos):
    return {c: (getattr(objeto, c).isoformat() if hasattr(getattr(objeto, c), "isoformat") else getattr(objeto, c)) for c in campos}


def auditar(objeto, accion, antes, despues, usuario, detalle=""):
    CambioGeografico.objects.create(modelo=type(objeto).__name__, objeto_id=objeto.pk, accion=accion,
                                    antes=antes, despues=despues, usuario=usuario, detalle=detalle[:300])


def _archivo(nombre, contenido, formato):
    tipo, extension = reportes.FORMATOS[formato]
    respuesta = HttpResponse(contenido, content_type=tipo)
    respuesta["Content-Disposition"] = f'attachment; filename="{slugify(nombre) or "anexo"}.{extension}"'
    return respuesta


# ---------------------------------------------------------------- configuración y áreas

def _subcategorias():
    resultado = {}
    for categoria, subcategoria in ServicioEmergencia.objects.order_by().values_list("categoria", "subcategoria").distinct():
        resultado.setdefault(categoria, []).append(subcategoria)
    return {k: sorted(v) for k, v in resultado.items()}


class ConfigView(GeoView):
    def get(self, request):
        return Response({
            "centro_inicial": CENTRO_INICIAL, "radios_km": RADIOS_KM, "regiones": REGIONES,
            "numeros_nacionales": NUMEROS_NACIONALES, "grupos": GRUPOS_SERVICIOS,
            "categorias": dict(ServicioEmergencia.Categoria.choices),
            "estados_verificacion": dict(EstadoVerificacion.choices),
            # order_by() vacío: sin él, el orden por nombre del modelo rompe el DISTINCT (antes: 4.000 consultas).
            "subcategorias": _subcategorias(),
            "es_admin": es_admin_geo(request.user),
        })


class AreasView(GeoView):
    """GET /areas/?tipo=region|comuna&region=13&geometria=1"""

    def get(self, request):
        tipo = request.query_params.get("tipo", "region")
        qs = AreaAdministrativa.objects.filter(tipo=tipo)
        if request.query_params.get("region"):
            qs = qs.filter(region_codigo=request.query_params["region"])
        if tipo == "comuna" and not request.query_params.get("region") and request.query_params.get("geometria"):
            raise ValidationError({"region": "Indica la región para descargar geometrías comunales."})
        con_geometria = bool(request.query_params.get("geometria"))
        if not con_geometria:
            return Response([{"codigo": a.codigo, "nombre": a.nombre, "region_codigo": a.region_codigo,
                              "bbox": [a.min_lon, a.min_lat, a.max_lon, a.max_lat]} for a in qs])
        return Response({"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": a.geometria_simplificada,
             "properties": {"codigo": a.codigo, "nombre": a.nombre, "tipo": a.tipo, "region_codigo": a.region_codigo}}
            for a in qs]})


# ---------------------------------------------------------------- cuadrantes

EDITABLES_CUADRANTE = ["telefono", "vigencia", "observaciones", "estado_verificacion", "unidad", "numero"]


def _feature_cuadrante(c, completa=False):
    propiedades = servicios.resumen_cuadrante(c)
    if completa:
        propiedades["atributos_originales"] = c.atributos_originales
        propiedades["superficie_km2"] = c.superficie_km2
        propiedades["valores_fuente_pendientes"] = c.valores_fuente_pendientes
    return {"type": "Feature", "id": c.id, "geometry": c.geometria if completa else c.geometria_simplificada, "properties": propiedades}


class CuadrantesView(GeoView):
    """Lista GeoJSON simplificada. Exige un filtro territorial para no cargar el país completo."""

    def get(self, request):
        p = request.query_params
        qs = CuadrantePolicial.objects.select_related("fuente").exclude(estado_verificacion=EstadoVerificacion.DESACTUALIZADO)
        caja = _bbox(p)
        if caja:
            minx, miny, maxx, maxy = caja
            qs = qs.filter(max_lon__gte=minx, min_lon__lte=maxx, max_lat__gte=miny, min_lat__lte=maxy)
        if p.get("region"):
            qs = qs.filter(region_codigo=p["region"])
        if p.get("comuna"):
            qs = qs.filter(Q(comuna__iexact=p["comuna"]) | Q(comuna_codigo=p["comuna"]))
        if p.get("numero"):
            qs = qs.filter(numero__iexact=p["numero"].strip())
        if p.get("unidad"):
            qs = qs.filter(unidad__icontains=p["unidad"])
        if p.get("estado"):
            qs = qs.filter(estado_verificacion=p["estado"])
        if not any(p.get(k) for k in ("bbox", "region", "comuna", "numero", "unidad", "estado")):
            raise ValidationError({"detail": "Indica región, comuna, número, unidad o bbox."})
        total, limite, desplazamiento, pagina = _paginar(request, qs, defecto=500, maximo=1500)
        return Response({"type": "FeatureCollection", "total": total, "limit": limite, "offset": desplazamiento,
                         "features": [_feature_cuadrante(c) for c in pagina]})


class CuadranteDetalleView(GeoView):
    permission_classes = [EsAdminGeo]

    def get(self, request, pk):
        return Response(_feature_cuadrante(get_object_or_404(CuadrantePolicial.objects.select_related("fuente"), pk=pk), completa=True))

    def patch(self, request, pk):
        c = get_object_or_404(CuadrantePolicial, pk=pk)
        return Response(_feature_cuadrante(editar_registro(c, request.data, EDITABLES_CUADRANTE, request.user), completa=True))


class UbicarCuadranteView(GeoView):
    def get(self, request):
        lat, lon = _latlon(request.query_params)
        return Response(servicios.ubicar_cuadrante(lat, lon))


# ---------------------------------------------------------------- servicios de emergencia

EDITABLES_SERVICIO = ["nombre", "institucion", "subcategoria", "direccion", "comuna", "latitud", "longitud", "telefono",
                      "horario", "atencion_urgencia", "sitio_web", "estado_operativo", "observaciones", "estado_verificacion", "activo",
                      "atiende_24h", "horario_semanal"]


@transaction.atomic
def editar_registro(objeto, datos, editables, usuario):
    """Corrección manual: bloquea los campos editados para que una importación no los pise."""
    cambios = {k: v for k, v in datos.items() if k in editables}
    if not cambios:
        raise ValidationError({"detail": f"Campos editables: {', '.join(editables)}"})
    if "estado_verificacion" in cambios and cambios["estado_verificacion"] not in EstadoVerificacion.values:
        raise ValidationError({"estado_verificacion": "Estado inválido."})
    if ("latitud" in cambios or "longitud" in cambios) and not coordenadas_validas(
            cambios.get("latitud", getattr(objeto, "latitud", None)), cambios.get("longitud", getattr(objeto, "longitud", None))):
        raise ValidationError({"latitud": "Coordenadas fuera de Chile."})
    antes = instantanea(objeto, list(cambios))
    for campo, valor in cambios.items():
        setattr(objeto, campo, valor)
    bloqueados = set(objeto.campos_bloqueados) | (set(cambios) - {"estado_verificacion", "observaciones", "activo"})
    objeto.campos_bloqueados = sorted(bloqueados)
    if cambios.get("estado_verificacion") == EstadoVerificacion.VERIFICADO:
        objeto.verificado_en = timezone.now()
        objeto.verificado_por = usuario
    objeto.full_clean(exclude=["fuente", "geometria", "geometria_simplificada"])
    objeto.save()
    auditar(objeto, CambioGeografico.Accion.EDICION, antes, instantanea(objeto, list(cambios)), usuario)
    return objeto


class ServiciosView(GeoView):
    permission_classes = [EsAdminGeo]

    def get(self, request):
        p = request.query_params
        qs = ServicioEmergencia.objects.select_related("fuente").filter(activo=True)
        if p.get("incluir_inactivos"):
            qs = ServicioEmergencia.objects.select_related("fuente")
        caja = _bbox(p)
        if caja:
            minx, miny, maxx, maxy = caja
            qs = qs.filter(longitud__gte=minx, longitud__lte=maxx, latitud__gte=miny, latitud__lte=maxy)
        if p.get("categoria"):
            qs = qs.filter(categoria__in=p["categoria"].split(","))
        if p.get("subcategoria"):
            qs = qs.filter(subcategoria__in=p["subcategoria"].split(","))
        if p.get("region"):
            qs = qs.filter(region_codigo=p["region"])
        if p.get("comuna"):
            qs = qs.filter(comuna__iexact=p["comuna"])
        if p.get("estado"):
            qs = qs.filter(estado_verificacion__in=p["estado"].split(","))
        if p.get("urgencia") in {"1", "true"}:
            qs = qs.filter(atencion_urgencia=True)
        if p.get("fuente"):
            qs = qs.filter(fuente__clave=p["fuente"])
        if p.get("q"):
            qs = qs.filter(Q(nombre__icontains=p["q"]) | Q(direccion__icontains=p["q"]) | Q(codigo_institucional__iexact=p["q"]))
        total, limite, desplazamiento, pagina = _paginar(request, qs.order_by("categoria", "nombre"))
        return Response({"total": total, "limit": limite, "offset": desplazamiento,
                         "results": [servicios.serializar_servicio(s) for s in pagina]})

    def post(self, request):
        """Alta manual (fuente «Ingreso manual»): queda pendiente de verificación."""
        datos = request.data
        lat, lon = _float(datos, "latitud"), _float(datos, "longitud")
        if not coordenadas_validas(lat, lon):
            raise ValidationError({"latitud": "Coordenadas fuera de Chile."})
        if datos.get("categoria") not in ServicioEmergencia.Categoria.values or not datos.get("nombre"):
            raise ValidationError({"detail": "nombre y categoria son obligatorios."})
        fuente, _ = FuenteGeografica.objects.get_or_create(clave="manual", defaults={
            "nombre": "Ingreso manual", "institucion": "INOUT", "tipo": FuenteGeografica.Tipo.MANUAL, "oficial": False, "frecuencia_dias": 0})
        comuna = servicios.comuna_de_punto(lat, lon)
        s = ServicioEmergencia.objects.create(
            fuente=fuente, clave_externa=f"manual-{timezone.now().timestamp()}", nombre=datos["nombre"],
            institucion=datos.get("institucion", ""), categoria=datos["categoria"], subcategoria=datos.get("subcategoria", ""),
            direccion=datos.get("direccion", ""), latitud=lat, longitud=lon, telefono=datos.get("telefono", ""),
            horario=datos.get("horario", ""), sitio_web=datos.get("sitio_web", ""),
            atencion_urgencia=datos.get("atencion_urgencia"), observaciones=datos.get("observaciones", ""),
            comuna=comuna.nombre if comuna else datos.get("comuna", ""),
            region_codigo=comuna.region_codigo if comuna else "", region=REGIONES.get(comuna.region_codigo, "") if comuna else "",
            telefono_emergencia={"carabineros": "133", "pdi": "134", "bomberos": "132", "samu": "131"}.get(datos["categoria"], ""),
            estado_verificacion=EstadoVerificacion.PENDIENTE, importado_en=timezone.now(),
        )
        auditar(s, CambioGeografico.Accion.CREACION, {}, servicios.serializar_servicio(s), request.user)
        return Response(servicios.serializar_servicio(s), status=status.HTTP_201_CREATED)


class ServicioDetalleView(GeoView):
    permission_classes = [EsAdminGeo]

    def get(self, request, pk):
        s = get_object_or_404(ServicioEmergencia.objects.select_related("fuente"), pk=pk)
        return Response({**servicios.serializar_servicio(s), "atributos_originales": s.atributos_originales,
                         "campos_bloqueados": s.campos_bloqueados, "valores_fuente_pendientes": s.valores_fuente_pendientes,
                         "observaciones": s.observaciones})

    def patch(self, request, pk):
        s = get_object_or_404(ServicioEmergencia.objects.select_related("fuente"), pk=pk)
        datos = dict(request.data)
        if "horario_semanal" in datos:
            datos["horario_semanal"] = mutual.validar_horario(datos["horario_semanal"])
        return Response(servicios.serializar_servicio(editar_registro(s, datos, EDITABLES_SERVICIO, request.user)))


class CercanosView(GeoView):
    def get(self, request):
        lat, lon = _latlon(request.query_params)
        radio = _float(request.query_params, "radio", requerido=False) or 5
        if radio not in RADIOS_KM:
            raise ValidationError({"radio": f"Usa uno de {RADIOS_KM}."})
        por_grupo = min(int(request.query_params.get("por_grupo", 3)), 10)
        grupos = request.query_params.get("grupos")
        return Response({"radio_km": radio, "grupos": servicios.servicios_cercanos(lat, lon, radio, por_grupo, grupos.split(",") if grupos else None)})


class DuplicadosView(GeoView):
    """Pares de servicios de la misma categoría a menos de 60 m con nombres parecidos."""

    def get(self, request):
        region = request.query_params.get("region", "13")
        lista = list(ServicioEmergencia.objects.filter(activo=True, region_codigo=region).select_related("fuente").order_by("latitud"))
        pares = []
        for i, a in enumerate(lista):
            for b in lista[i + 1:]:
                if b.latitud - a.latitud > 0.0006:
                    break
                if a.categoria == b.categoria and haversine_km(a.latitud, a.longitud, b.latitud, b.longitud) <= 0.06:
                    pares.append({"a": servicios.serializar_servicio(a), "b": servicios.serializar_servicio(b),
                                  "mismo_nombre": normalizar(a.nombre) == normalizar(b.nombre)})
        return Response({"total": len(pares), "pares": pares[:300]})


# ---------------------------------------------------------------- proveedores externos

class GeocodificarView(GeoView):
    def get(self, request):
        q = request.query_params.get("q", "")
        partes = q.replace(" ", "").split(",")
        if len(partes) == 2:
            try:
                lat, lon = float(partes[0]), float(partes[1])
                if coordenadas_validas(lat, lon):
                    return Response({"proveedor": "coordenadas", "resultados": [
                        {"etiqueta": f"{lat:.6f}, {lon:.6f}", "latitud": lat, "longitud": lon, "tipo": "coordenadas"}]})
            except ValueError:
                pass
        try:
            return Response(servicios.geocodificar(q))
        except ValueError as error:
            raise ValidationError({"q": str(error)})
        except ErrorImportacion as error:
            return Response({"detail": f"Proveedor de geocodificación no disponible: {error}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


class RutaView(GeoView):
    def get(self, request):
        p = request.query_params
        try:
            return Response(servicios.ruta(_latlon(p, "desde_"), _latlon(p, "hasta_")))
        except ValueError as error:
            raise ValidationError({"detail": str(error)})
        except ErrorImportacion as error:
            return Response({"detail": f"Motor de rutas no disponible: {error}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


# ---------------------------------------------------------------- fuentes

EDITABLES_FUENTE = ["url", "frecuencia_dias", "observaciones", "fecha_publicacion", "version", "licencia"]


def _fuente_dict(f):
    return {"id": f.id, "clave": f.clave, "nombre": f.nombre, "institucion": f.institucion, "url": f.url, "url_ficha": f.url_ficha,
            "tipo": f.tipo, "oficial": f.oficial, "fecha_publicacion": f.fecha_publicacion, "fecha_descarga": f.fecha_descarga,
            "ultima_sincronizacion": f.ultima_sincronizacion, "version": f.version, "hash_archivo": f.hash_archivo,
            "cantidad_registros": f.cantidad_registros, "licencia": f.licencia, "estado_importacion": f.estado_importacion,
            "ultimo_error": f.ultimo_error, "frecuencia_dias": f.frecuencia_dias, "observaciones": f.observaciones,
            "importable": f.clave in IMPORTADORES or f.clave == "osm-complementaria"}


class FuentesView(GeoView):
    permission_classes = [EsAdminGeo]

    def get(self, request):
        for clave in FUENTES:
            if not FuenteGeografica.objects.filter(clave=clave).exists():
                from .importadores.base import obtener_fuente
                obtener_fuente(clave)
        return Response([_fuente_dict(f) for f in FuenteGeografica.objects.all()])

    def patch(self, request, pk=None):
        fuente = get_object_or_404(FuenteGeografica, pk=pk)
        cambios = {k: v for k, v in request.data.items() if k in EDITABLES_FUENTE}
        antes = instantanea(fuente, list(cambios))
        for k, v in cambios.items():
            setattr(fuente, k, v)
        fuente.full_clean()
        fuente.save()
        auditar(fuente, CambioGeografico.Accion.EDICION, antes, cambios, request.user)
        return Response(_fuente_dict(fuente))


# ---------------------------------------------------------------- instalaciones

def _perfil(instalacion_id):
    instalacion = get_object_or_404(Instalacion, pk=instalacion_id, activa=True)
    perfil, _ = PerfilEmergenciaInstalacion.objects.get_or_create(instalacion=instalacion, defaults={"direccion": instalacion.direccion})
    return perfil


class InstalacionesView(GeoView):
    def get(self, request):
        perfiles = {p.instalacion_id: p for p in PerfilEmergenciaInstalacion.objects.select_related("cuadrante")}
        resultado = []
        for inst in Instalacion.objects.filter(activa=True).order_by("nombre"):
            p = perfiles.get(inst.id)
            resultado.append({
                "id": inst.id, "nombre": inst.nombre, "direccion": inst.direccion, "comuna": inst.comuna,
                "latitud": p.latitud if p else None, "longitud": p.longitud if p else None,
                "cuadrante": p.cuadrante.numero if p and p.cuadrante else None,
                "estado": "sin_ubicar" if not p or p.latitud is None else ("validado" if p.validado_en else "analizado"),
            })
        return Response(resultado)


class InstalacionDetalleView(GeoView):
    def get(self, request, pk):
        return Response(servicios.ficha(_perfil(pk)))


class AnalizarInstalacionView(GeoView):
    permission_classes = [EsAdminGeo]

    def post(self, request, pk):
        perfil = _perfil(pk)
        lat, lon = _float(request.data, "latitud"), _float(request.data, "longitud")
        if not coordenadas_validas(lat, lon):
            raise ValidationError({"latitud": "Coordenadas fuera de Chile."})
        radio = _float(request.data, "radio_km", requerido=False) or 5
        if radio not in RADIOS_KM:
            raise ValidationError({"radio_km": f"Usa uno de {RADIOS_KM}."})
        if request.data.get("direccion"):
            perfil.direccion = request.data["direccion"][:255]
        antes = {"latitud": perfil.latitud, "longitud": perfil.longitud, "cuadrante": perfil.cuadrante_id}
        resultado = servicios.analizar(perfil, lat, lon, radio, request.user, calcular_rutas=bool(request.data.get("calcular_rutas")))
        auditar(perfil, CambioGeografico.Accion.EDICION, antes, {"latitud": lat, "longitud": lon, "cuadrante": perfil.cuadrante_id},
                request.user, f"Análisis de {perfil.instalacion.nombre}")
        return Response({**servicios.ficha(perfil), "ubicacion": resultado["ubicacion"], "grupos": resultado["grupos"]})


class RutasInstalacionView(GeoView):
    """Calcula bajo demanda la ruta vehicular a los servicios indicados y la guarda en la ficha."""

    permission_classes = [EsAdminGeo]

    def post(self, request, pk):
        perfil = _perfil(pk)
        if perfil.latitud is None:
            raise ValidationError({"detail": "Analiza primero la instalación."})
        ids = {int(i) for i in request.data.get("servicios", [])}
        destinos = {s.id: s for s in ServicioEmergencia.objects.filter(id__in=ids)}
        rutas, errores = {}, {}
        for item in perfil.servicios:
            s = destinos.get(item["servicio"])
            if not s:
                continue
            try:
                r = servicios.ruta((perfil.latitud, perfil.longitud), (s.latitud, s.longitud))
            except (ErrorImportacion, ValueError) as error:
                errores[s.id] = str(error)
                continue
            item.update(ruta_km=r["distancia_km"], ruta_min=r["duracion_min"])
            rutas[s.id] = r
        perfil.save(update_fields=["servicios", "actualizado_en"])
        return Response({"rutas": rutas, "errores": errores, "ficha": servicios.ficha(perfil)})


class ValidarInstalacionView(GeoView):
    permission_classes = [EsAdminGeo]

    @transaction.atomic
    def post(self, request, pk):
        perfil = _perfil(pk)
        if perfil.latitud is None:
            raise ValidationError({"detail": "Analiza primero la instalación."})
        datos = request.data
        antes = servicios.ficha(perfil)
        if "cuadrante" in datos:
            candidatos = {c["id"] for c in perfil.cuadrantes_candidatos}
            if datos["cuadrante"] is None:
                perfil.cuadrante = None
            elif int(datos["cuadrante"]) in candidatos:
                perfil.cuadrante = CuadrantePolicial.objects.get(pk=datos["cuadrante"])
                perfil.unidad_jurisdiccional = servicios.unidad_jurisdiccional(perfil.cuadrante)
            else:
                raise ValidationError({"cuadrante": "Solo puedes elegir entre los cuadrantes candidatos de esta ubicación."})
        if "unidad_jurisdiccional" in datos:
            perfil.unidad_jurisdiccional = get_object_or_404(ServicioEmergencia, pk=datos["unidad_jurisdiccional"], categoria="carabineros") \
                if datos["unidad_jurisdiccional"] else None
        if "mutualidad" in datos:
            perfil.mutualidad = get_object_or_404(ServicioEmergencia, pk=datos["mutualidad"], categoria="mutualidad") if datos["mutualidad"] else None
        if "servicios" in datos:
            incluir = {int(s["servicio"]): bool(s.get("incluir")) for s in datos["servicios"]}
            existentes = {s["servicio"] for s in perfil.servicios}
            for item in perfil.servicios:
                if item["servicio"] in incluir:
                    item["incluir"] = incluir[item["servicio"]]
            for extra in set(incluir) - existentes:
                s = get_object_or_404(ServicioEmergencia, pk=extra)
                perfil.servicios.append({"servicio": s.id, "grupo": s.categoria, "incluir": incluir[extra],
                                         "distancia_km": round(haversine_km(perfil.latitud, perfil.longitud, s.latitud, s.longitud), 2)})
        for campo in ("observaciones", "contactos", "coordenadas_verificadas", "direccion"):
            if campo in datos:
                setattr(perfil, campo, datos[campo])
        if datos.get("validar", True):
            perfil.validado_en = timezone.now()
            perfil.validado_por = request.user
        perfil.actualizado_por = request.user
        perfil.save()
        auditar(perfil, CambioGeografico.Accion.VALIDACION, {"cuadrante": (antes.get("cuadrante") or {}).get("id")},
                {"cuadrante": perfil.cuadrante_id, "validado": bool(perfil.validado_en)}, request.user,
                f"Validación de {perfil.instalacion.nombre}")
        return Response(servicios.ficha(perfil))


class AplicarDirectivaView(GeoView):
    """Copia la ficha validada a la Directiva de Funcionamiento (bloques 1 y 5) como datos sugeridos."""

    permission_classes = [EsAdminGeo]

    def post(self, request, pk):
        from directivas.models import Directiva

        perfil = _perfil(pk)
        if not perfil.validado_en:
            raise ValidationError({"detail": "Valida la ficha antes de llevarla a la directiva."})
        datos_ficha = servicios.ficha(perfil)
        directiva, _ = Directiva.objects.get_or_create(instalacion=perfil.instalacion)
        datos = dict(directiva.datos or {})
        general = dict(datos.get("general") or {})
        cuadrante = datos_ficha.get("cuadrante")
        jurisdiccional = datos_ficha.get("unidad_jurisdiccional")
        if cuadrante:
            general["cuadrante"] = cuadrante["numero"]
            if cuadrante["telefono"] != servicios.PENDIENTE_VERIFICACION:
                general["tel_cuadrante"] = "".join(ch for ch in cuadrante["telefono"] if ch.isdigit())[-9:]
            general.setdefault("unidad_carabineros", titulo_unidad(cuadrante["unidad"]))
        if jurisdiccional:
            general["unidad_carabineros"] = titulo_unidad(jurisdiccional["nombre"])
            if jurisdiccional["telefono_verificado"]:
                general["tel_carabineros"] = "".join(ch for ch in jurisdiccional["telefono"] if ch.isdigit())[-9:]
        datos["general"] = general
        grupo_a_bloque = {"urgencia": "salud", "bomberos": "bomberos", "pdi": "pdi", "seguridad_municipal": "seguridad_municipal", "carabineros": "carabineros"}
        externa = dict(datos.get("externa") or {})
        for s in datos_ficha["servicios"]:
            clave = grupo_a_bloque.get(s.get("grupo"))
            if not clave or not s.get("incluir") or (externa.get(clave) or {}).get("estado") == "confirmado":
                continue
            externa[clave] = {
                "nombre": s["nombre"], "direccion": s["direccion"],
                "distancia": f"{(s.get('ruta_km') or s.get('distancia_km') or 0):.1f}",
                "telefono": "".join(ch for ch in s["telefono"] if ch.isdigit())[-9:] if s["telefono_verificado"] else "",
                "estado": "sugerido",
            }
        datos["externa"] = externa
        directiva.datos = datos
        directiva.save(update_fields=["datos", "actualizado_en"])
        return Response({"directiva": directiva.id, "general": general, "externa": externa})


def titulo_unidad(texto):
    from .geo import titulo
    return titulo(texto)


# ---------------------------------------------------------------- informes

class GenerarInformeView(GeoView):
    def post(self, request):
        formato = request.data.get("formato", "pdf")
        if formato not in reportes.FORMATOS:
            raise ValidationError({"formato": f"Usa uno de {list(reportes.FORMATOS)}."})
        perfil = _perfil(request.data.get("instalacion"))
        datos = servicios.ficha(perfil)
        seleccion = request.data.get("servicios")
        incluidos = reportes.servicios_incluidos(datos, seleccion)
        geometria = perfil.cuadrante.geometria if perfil.cuadrante else None
        try:
            contenido = reportes.generar(formato, datos, incluidos, geometria, emitido_por=str(request.user))
        except ValueError as error:
            raise ValidationError({"detail": str(error)})
        return _archivo(f"anexo-emergencias-{perfil.instalacion.nombre}", contenido, formato)


# ---------------------------------------------------------------- administración

class ImportarView(GeoView):
    permission_classes = [EsAdminGeo]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def post(self, request):
        datos = request.data
        archivo = request.FILES.get("archivo")
        try:
            if archivo:
                contenido = archivo.read()
                if datos.get("tipo") == "cuadrantes":
                    nombre = datos.get("nombre_fuente") or f"Cuadrantes Carabineros ({archivo.name})"
                    importador = ArchivoCuadrantes(archivo.name, contenido, f"archivo-cuadrantes-{slug_archivo(nombre)}", nombre,
                                                   vigencia=datos.get("vigencia", ""))
                else:
                    categoria = datos.get("categoria")
                    nombre = datos.get("nombre_fuente") or f"Carga {categoria} ({archivo.name})"
                    importador = ArchivoServicios(archivo.name, contenido, categoria, f"archivo-{categoria}-{slug_archivo(nombre)}", nombre,
                                                  datos.get("institucion", ""), oficial=str(datos.get("oficial")).lower() in {"1", "true"},
                                                  institucion_defecto=datos.get("institucion", ""))
                resultado = importador.ejecutar(forzar=True, usuario=request.user)
                servicios.completar_comunas()
                return Response(resultado)
            clave = datos.get("fuente")
            if clave == "osm-complementaria":
                resultado = ComplementariaOSM(region_codigo=datos.get("region", "13")).ejecutar(forzar=True, usuario=request.user)
            elif clave == "osm-mutualidad":
                resultado = MutualidadOSM(region_codigo=datos.get("region", "13")).ejecutar(forzar=True, usuario=request.user)
            elif clave in IMPORTADORES:
                resultado = IMPORTADORES[clave]().ejecutar(forzar=bool(datos.get("forzar")), usuario=request.user)
            else:
                raise ValidationError({"fuente": f"Fuente desconocida. Opciones: {list(IMPORTADORES) + ['osm-complementaria', 'osm-mutualidad']}"})
            servicios.completar_comunas()
            return Response(resultado)
        except ErrorImportacion as error:
            return Response({"detail": str(error)}, status=status.HTTP_502_BAD_GATEWAY)


class SincronizarView(GeoView):
    permission_classes = [EsAdminGeo]

    def post(self, request):
        return Response(sincronizar(request.data.get("fuentes"), forzar=bool(request.data.get("forzar")), usuario=request.user))


class HistorialView(GeoView):
    permission_classes = [EsAdminGeo]

    def get(self, request):
        qs = CambioGeografico.objects.select_related("usuario")
        if request.query_params.get("modelo"):
            qs = qs.filter(modelo=request.query_params["modelo"])
        if request.query_params.get("objeto_id"):
            qs = qs.filter(objeto_id=request.query_params["objeto_id"])
        total, limite, desplazamiento, pagina = _paginar(request, qs, defecto=50, maximo=200)
        return Response({"total": total, "results": [
            {"id": c.id, "modelo": c.modelo, "objeto_id": c.objeto_id, "accion": c.accion, "antes": c.antes, "despues": c.despues,
             "usuario": str(c.usuario or ""), "detalle": c.detalle, "fecha": c.fecha} for c in pagina]})


MODELOS_RESTAURABLES = {"ServicioEmergencia": ServicioEmergencia, "CuadrantePolicial": CuadrantePolicial}


class RestaurarView(GeoView):
    """Vuelve a los valores «antes» de una edición manual."""

    permission_classes = [EsAdminGeo]

    @transaction.atomic
    def post(self, request, pk):
        cambio = get_object_or_404(CambioGeografico, pk=pk, accion=CambioGeografico.Accion.EDICION)
        modelo = MODELOS_RESTAURABLES.get(cambio.modelo)
        if not modelo:
            raise ValidationError({"detail": "Este cambio no se puede restaurar."})
        objeto = get_object_or_404(modelo, pk=cambio.objeto_id)
        actual = instantanea(objeto, list(cambio.antes))
        for campo, valor in cambio.antes.items():
            setattr(objeto, campo, valor)
        objeto.save()
        auditar(objeto, CambioGeografico.Accion.RESTAURACION, actual, cambio.antes, request.user, f"Restaura el cambio #{cambio.id}")
        return Response({"restaurado": True, "valores": cambio.antes})


class PendientesView(GeoView):
    """Registros pendientes de verificación o en conflicto, con conteos por categoría."""

    permission_classes = [EsAdminGeo]

    def get(self, request):
        estados = request.query_params.get("estado", "pendiente,conflicto").split(",")
        qs = ServicioEmergencia.objects.filter(estado_verificacion__in=estados).select_related("fuente")
        if request.query_params.get("region"):
            qs = qs.filter(region_codigo=request.query_params["region"])
        total, limite, desplazamiento, pagina = _paginar(request, qs, defecto=100, maximo=500)
        return Response({
            "conteos": list(qs.values("categoria", "estado_verificacion").annotate(total=Count("id")).order_by("categoria")),
            "cuadrantes_en_conflicto": CuadrantePolicial.objects.filter(estado_verificacion=EstadoVerificacion.CONFLICTO).count(),
            "total": total,
            "results": [{**servicios.serializar_servicio(s), "valores_fuente_pendientes": s.valores_fuente_pendientes} for s in pagina],
        })


class ResolverConflictoView(GeoView):
    """aceptar_fuente=true aplica los valores de la fuente; false mantiene la corrección manual."""

    permission_classes = [EsAdminGeo]

    @transaction.atomic
    def post(self, request):
        modelo = MODELOS_RESTAURABLES.get(request.data.get("modelo", "ServicioEmergencia"))
        if not modelo:
            raise ValidationError({"modelo": "Modelo inválido."})
        objeto = get_object_or_404(modelo, pk=request.data.get("id"))
        pendientes = dict(objeto.valores_fuente_pendientes)
        antes = instantanea(objeto, list(pendientes))
        if request.data.get("aceptar_fuente"):
            for campo, valor in pendientes.items():
                setattr(objeto, campo, valor)
            objeto.campos_bloqueados = [c for c in objeto.campos_bloqueados if c not in pendientes]
        objeto.valores_fuente_pendientes = {}
        objeto.estado_verificacion = EstadoVerificacion.VERIFICADO
        objeto.verificado_en = timezone.now()
        objeto.verificado_por = request.user
        objeto.save()
        auditar(objeto, CambioGeografico.Accion.EDICION, antes, instantanea(objeto, list(pendientes)), request.user,
                "Conflicto resuelto: " + ("se aceptó la fuente" if request.data.get("aceptar_fuente") else "se mantuvo la corrección manual"))
        return Response({"ok": True})


class ResumenView(GeoView):
    """Conteos por región y categoría (para el panel de administración y el informe de importación)."""

    def get(self, request):
        return Response({
            "servicios": list(ServicioEmergencia.objects.filter(activo=True).values("region_codigo", "categoria", "subcategoria")
                              .annotate(total=Count("id")).order_by("region_codigo", "categoria", "subcategoria")),
            "cuadrantes": list(CuadrantePolicial.objects.values("region_codigo").annotate(total=Count("id")).order_by("region_codigo")),
            "areas": list(AreaAdministrativa.objects.values("tipo").annotate(total=Count("id"))),
            "fuentes": [_fuente_dict(f) for f in FuenteGeografica.objects.all()],
        })

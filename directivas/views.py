from datetime import timedelta

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email

from documentacion.services import r2_storage
from instalacion.models import Instalacion
from user.acceso import AccesoDirectivas

from . import excel, informe, respaldo
from .alertas import alertas_activas, hoy
from .geo_sync import sincronizar_seguro
from .models import ActividadDirectiva, AvisoEnviado, Directiva, DirectivaGuardia, ProtocoloDirectiva, ReglaAlerta, protocolo_upload_key
from .schema import BLOQUES, BLOQUES_POR_KEY, DOCUMENTOS, FUNCIONES_SUPERVISOR, calcular_progreso, chalecos_spd, schema_publico
from .serializers import (
    ActividadSerializer, AvisoEnviadoSerializer, DirectivaGuardiaSerializer, DirectivaSerializer, ProtocoloSerializer,
    ReglaAlertaSerializer,
)
from .territorio import autocompletar_territorio, regiones_y_comunas

# Actualizaciones del mismo usuario sobre el mismo bloque se agrupan en una sola línea de actividad.
VENTANA_ACTIVIDAD = timedelta(minutes=30)
MAX_PROTOCOLO_MB = 20
# Bloques cuyos datos alimentan el mapa de Georreferenciación.
BLOQUES_MAPA = {"general", "externa"}


def _nombre(usuario):
    if not usuario or not usuario.is_authenticated:
        return "Sistema"
    inicial = (usuario.nombres or " ")[0]
    return f"{inicial}. {(usuario.apellidos or '').split(' ')[0]}".strip()


def registrar_actividad(directiva, usuario, texto, agrupar=False):
    if agrupar:
        reciente = ActividadDirectiva.objects.filter(
            directiva=directiva, usuario=usuario, texto=texto,
            creado_en__gte=timezone.now() - VENTANA_ACTIVIDAD,
        ).first()
        if reciente:
            reciente.save(update_fields=["creado_en"])
            return
    ActividadDirectiva.objects.create(directiva=directiva, usuario=usuario, texto=texto)


def _faltantes(progreso):
    """Texto corto con lo pendiente, p. ej. «Bloque 6 sin datos · faltan 2 datos del bloque 2»."""
    sin_datos = [str(b["numero"]) for b in progreso["bloques"] if b["avance"] == 0]
    partes = []
    if sin_datos:
        lista = sin_datos[0] if len(sin_datos) == 1 else f"{', '.join(sin_datos[:-1])} y {sin_datos[-1]}"
        partes.append(f"{'Bloque' if len(sin_datos) == 1 else 'Bloques'} {lista} sin datos")
    for bloque in [b for b in progreso["bloques"] if 0 < b["avance"] < 100][:2]:
        faltan = bloque["total"] - bloque["completados"]
        partes.append(f"{'falta' if faltan == 1 else 'faltan'} {faltan} {'dato' if faltan == 1 else 'datos'} del bloque {bloque['numero']}")
    texto = " · ".join(partes)
    return texto[:1].upper() + texto[1:]


def estado_directiva(directiva, progreso):
    if directiva is None or progreso["total"] == 0:
        return "sin_iniciar"
    if directiva.enviada_en:
        return "enviada"
    return "lista" if progreso["total"] == 100 else "en_curso"


def _es_supervisor(usuario):
    return "supervisor" in str(getattr(getattr(usuario, "cargo", None), "nombre", "") or "").lower()


def _vencida(directiva):
    return bool(directiva and directiva.fecha_vencimiento and directiva.fecha_vencimiento < hoy())


class DirectivaViewSet(mixins.RetrieveModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """Ficha de directiva por instalación. El listado incluye las instalaciones aún sin ficha."""

    queryset = Directiva.objects.select_related("instalacion", "supervisor").prefetch_related("guardias", "protocolos")
    serializer_class = DirectivaSerializer
    permission_classes = [AccesoDirectivas]

    def retrieve(self, request, *args, **kwargs):
        directiva = self.get_object()
        cambio = autocompletar_territorio(directiva)
        if directiva.supervisor and not directiva.supervisor_correo and directiva.supervisor.email:
            directiva.supervisor_correo = directiva.supervisor.email
            directiva.save(update_fields=["supervisor_correo"])
            cambio = True
        if cambio:
            directiva = self.get_queryset().get(pk=directiva.pk)
        return Response(self.get_serializer(directiva).data)

    def list(self, request):
        directivas = {d.instalacion_id: d for d in self.get_queryset()}
        alertas_por_directiva = {}
        for alerta in alertas_activas():
            if alerta["nivel"] in {"vencido", "critico"}:
                alertas_por_directiva[alerta["directiva_id"]] = alertas_por_directiva.get(alerta["directiva_id"], 0) + 1
        resultado = []
        for inst in Instalacion.objects.filter(activa=True).order_by("nombre"):
            directiva = directivas.get(inst.id)
            progreso = calcular_progreso(directiva.datos, directiva.guardias.all()) if directiva else {
                "bloques": [{"key": b["key"], "numero": b["numero"], "titulo": b["titulo"], "completados": 0,
                             "total": 0, "avance": 0} for b in BLOQUES], "total": 0}
            sup = directiva.supervisor if directiva else None
            general = (directiva.datos.get("general") or {}) if directiva else {}
            resultado.append({
                "id": directiva.id if directiva else None,
                "instalacion": {"id": inst.id, "nombre": inst.nombre, "direccion": inst.direccion,
                                "comuna": inst.comuna, "zona": inst.zona},
                "region": general.get("region", ""),
                "comuna": general.get("comuna") or inst.comuna,
                "supervisor": {"id": sup.id, "nombre": f"{sup.nombres} {sup.apellidos}".strip()} if sup else None,
                "comentario": directiva.comentario if directiva else "",
                "notas": len(directiva.notas or {}) if directiva else 0,
                # Comentarios por bloque del dashboard: notas con clave «bloque.<key>».
                "notas_bloques": {k.split(".", 1)[1]: v for k, v in (directiva.notas or {}).items()
                                  if k.startswith("bloque.")} if directiva else {},
                "protocolos": len(directiva.protocolos.all()) if directiva else 0,
                "vencida": _vencida(directiva),
                "progreso": progreso,
                "estado": estado_directiva(directiva, progreso),
                "faltantes": _faltantes(progreso) if directiva else "Sin datos cargados",
                "alertas": alertas_por_directiva.get(directiva.id, 0) if directiva else 0,
                "copiados": len(directiva.copiados) if directiva else 0,
                "enviada_en": directiva.enviada_en if directiva else None,
                "fecha_vencimiento": directiva.fecha_vencimiento if directiva else None,
                "ley_anterior": bool(directiva and directiva.ley_anterior),
                "ley_anterior_vencimiento": directiva.ley_anterior_vencimiento if directiva else None,
                "chalecos_anticorte": directiva.chalecos_anticorte if directiva else None,
                "chalecos_series": directiva.chalecos_series if directiva else [],
                # Series escritas en el punto 3 (elementos defensivos) de la directiva para la SPD.
                "chalecos_spd": chalecos_spd(directiva.datos) if directiva else [],
                "actualizado_en": directiva.actualizado_en if directiva else None,
            })
        return Response(resultado)

    def create(self, request):
        instalacion = get_object_or_404(Instalacion, pk=request.data.get("instalacion"), activa=True)
        directiva, creada = Directiva.objects.get_or_create(
            instalacion=instalacion,
            defaults={"funciones": FUNCIONES_SUPERVISOR, "fecha_levantamiento": hoy(),
                      "supervisor": request.user if _es_supervisor(request.user) else None,
                      "supervisor_correo": request.user.email if _es_supervisor(request.user) else "",
                      "actualizado_por": request.user},
        )
        autocompletar_territorio(directiva)
        if creada:
            registrar_actividad(directiva, request.user, f"{_nombre(request.user)} inició la directiva de {instalacion.nombre}.")
        return Response(self.get_serializer(directiva).data, status=status.HTTP_201_CREATED if creada else status.HTTP_200_OK)

    def perform_update(self, serializer):
        directiva = serializer.instance
        antes = calcular_progreso(directiva.datos, directiva.guardias.all())
        datos_nuevos = self.request.data.get("datos")
        extra = {"actualizado_por": self.request.user}
        bloques_tocados = []
        if isinstance(datos_nuevos, dict):
            datos = dict(directiva.datos or {})
            for key, valor in datos_nuevos.items():
                if key not in BLOQUES_POR_KEY:
                    raise ValidationError({"datos": f"Bloque desconocido: {key}"})
                if isinstance(valor, dict):
                    actual = dict(datos.get(key) or {})
                    for campo, valor_campo in valor.items():
                        actual[campo] = ({**(actual.get(campo) or {}), **valor_campo}
                                         if isinstance(valor_campo, dict) else valor_campo)
                    datos[key] = actual
                else:
                    datos[key] = valor
                bloques_tocados.append(key)
            extra["datos"] = datos
        notas = self.request.data.get("notas")
        if isinstance(notas, dict):
            actuales = dict(directiva.notas or {})
            for clave, texto in notas.items():
                texto = str(texto or "").strip()
                if texto:
                    actuales[str(clave)[:120]] = texto[:2000]
                else:
                    actuales.pop(str(clave), None)
            extra["notas"] = actuales
        if not directiva.supervisor_id and _es_supervisor(self.request.user):
            extra["supervisor"] = self.request.user
        supervisor = extra.get("supervisor", serializer.validated_data.get("supervisor"))
        if supervisor and supervisor.id != directiva.supervisor_id and "supervisor_correo" not in serializer.validated_data:
            extra["supervisor_correo"] = supervisor.email or ""
        directiva = serializer.save(**extra)
        if BLOQUES_MAPA & set(bloques_tocados):
            sincronizar_seguro(directiva, self.request.user)

        despues = calcular_progreso(directiva.datos, directiva.guardias.all())
        nombre = _nombre(self.request.user)
        inst = directiva.instalacion.nombre
        for key in bloques_tocados:
            bloque = BLOQUES_POR_KEY[key]
            previo = next(b for b in antes["bloques"] if b["key"] == key)["avance"]
            actual = next(b for b in despues["bloques"] if b["key"] == key)["avance"]
            if actual == 100 and previo < 100:
                registrar_actividad(directiva, self.request.user, f"{nombre} completó el bloque {bloque['numero']} de {inst}.")
            else:
                registrar_actividad(directiva, self.request.user,
                                    f"{nombre} actualizó el bloque {bloque['numero']} de {inst}.", agrupar=True)
        if "ley_anterior" in self.request.data:
            if directiva.ley_anterior:
                texto = (f"{nombre} marcó {inst} como vigente con la ley anterior "
                         f"(vence el {directiva.ley_anterior_vencimiento.strftime('%d-%m-%Y')}).")
            else:
                texto = f"{nombre} quitó la marca de directiva vigente con la ley anterior en {inst}."
            registrar_actividad(directiva, self.request.user, texto)
        if despues["total"] == 100 and antes["total"] < 100:
            registrar_actividad(directiva, self.request.user, f"{inst} quedó con los 7 bloques completos.")

    @action(detail=True, methods=["post"])
    def copiado(self, request, pk=None):
        directiva = self.get_object()
        campos = request.data.get("campos") or []
        copiados = set(directiva.copiados)
        if request.data.get("valor", True):
            copiados.update(campos)
        else:
            copiados.difference_update(campos)
        directiva.copiados = sorted(copiados)
        directiva.save(update_fields=["copiados"])
        return Response({"copiados": directiva.copiados})

    @action(detail=True, methods=["post"])
    def enviar(self, request, pk=None):
        directiva = self.get_object()
        directiva.enviada_en = None if request.data.get("deshacer") else timezone.now()
        directiva.save(update_fields=["enviada_en"])
        if directiva.enviada_en:
            registrar_actividad(directiva, request.user,
                                f"{_nombre(request.user)} marcó la directiva de {directiva.instalacion.nombre} como enviada al portal.")
        return Response(self.get_serializer(directiva).data)

    @action(detail=True, methods=["post"], url_path="importar-excel", parser_classes=[MultiPartParser, FormParser])
    def importar_excel(self, request, pk=None):
        directiva = self.get_object()
        archivo = request.FILES.get("archivo")
        if not archivo:
            raise ValidationError({"detail": "Adjunta la planilla .xlsx."})
        try:
            with transaction.atomic():
                resumen = excel.importar(directiva, archivo)
        except Exception as error:  # openpyxl lanza tipos variados ante archivos dañados
            raise ValidationError({"detail": f"No se pudo leer la planilla: {error}"})
        registrar_actividad(directiva, request.user,
                            f"{_nombre(request.user)} importó la planilla Excel de {directiva.instalacion.nombre}.")
        directiva.refresh_from_db()
        sincronizar_seguro(directiva, request.user)
        return Response({"resumen": resumen, "directiva": self.get_serializer(directiva).data})

    @action(detail=True, methods=["get"])
    def excel(self, request, pk=None):
        directiva = self.get_object()
        respuesta = HttpResponse(
            excel.exportar(directiva),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        nombre = slugify(directiva.instalacion.nombre) or "directiva"
        respuesta["Content-Disposition"] = f'attachment; filename="directiva-{nombre}.xlsx"'
        return respuesta

    @action(detail=True, methods=["get"])
    def pdf(self, request, pk=None):
        """PDF de respaldo con toda la información de la directiva de la instalación."""
        directiva = self.get_object()
        respuesta = HttpResponse(respaldo.generar(directiva, request.user), content_type="application/pdf")
        nombre = slugify(directiva.instalacion.nombre) or "directiva"
        respuesta["Content-Disposition"] = f'attachment; filename="directiva-{nombre}-{timezone.localdate().isoformat()}.pdf"'
        return respuesta

    @action(detail=True, methods=["post"], url_path="protocolos", parser_classes=[MultiPartParser, FormParser])
    def subir_protocolos(self, request, pk=None):
        directiva = self.get_object()
        archivos = request.FILES.getlist("archivos") or request.FILES.getlist("archivo")
        if not archivos:
            raise ValidationError({"detail": "Adjunta al menos un PDF."})
        tipo = request.data.get("tipo") or ProtocoloDirectiva.TIPO_PROTOCOLO
        if tipo not in dict(ProtocoloDirectiva.TIPOS):
            raise ValidationError({"detail": "Tipo de documento inválido."})
        for archivo in archivos:
            inicio = archivo.read(5)
            archivo.seek(0)
            if inicio != b"%PDF-":
                raise ValidationError({"detail": f"{archivo.name} no es un PDF."})
            if archivo.size > MAX_PROTOCOLO_MB * 1024 * 1024:
                raise ValidationError({"detail": f"{archivo.name} supera los {MAX_PROTOCOLO_MB} MB."})
        try:
            r2_storage.validate_r2_settings()
        except r2_storage.R2ConfigurationError as error:
            raise ValidationError({"detail": str(error)})
        creados = []
        for archivo in archivos:
            key = protocolo_upload_key(directiva.id, archivo.name)
            archivo.content_type = "application/pdf"
            r2_storage.upload_document(archivo, key)
            creados.append(ProtocoloDirectiva.objects.create(
                directiva=directiva, tipo=tipo, nombre=archivo.name[:200], storage_key=key, tamano=archivo.size,
                subido_por=request.user))
        nombres = ", ".join(p.nombre for p in creados)
        que = "el directorio de comunicaciones" if tipo == ProtocoloDirectiva.TIPO_DIRECTORIO else "protocolos"
        registrar_actividad(directiva, request.user,
                            f"{_nombre(request.user)} subió {que} a {directiva.instalacion.nombre}: {nombres}"[:300])
        # directiva.protocolos.all() vendría del prefetch de get_object, sin los recién subidos.
        actuales = ProtocoloDirectiva.objects.filter(directiva=directiva).select_related("subido_por")
        return Response(ProtocoloSerializer(actuales, many=True).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get", "delete"], url_path=r"protocolos/(?P<protocolo_id>\d+)")
    def protocolo(self, request, pk=None, protocolo_id=None):
        directiva = self.get_object()
        protocolo = get_object_or_404(ProtocoloDirectiva, pk=protocolo_id, directiva=directiva)
        if request.method == "DELETE":
            try:
                r2_storage.delete_document(protocolo.storage_key)
            except Exception:  # noqa: BLE001 - si el archivo ya no está en R2, igual se quita de la lista
                pass
            protocolo.delete()
            registrar_actividad(directiva, request.user,
                                f"{_nombre(request.user)} quitó {'el directorio' if protocolo.tipo == ProtocoloDirectiva.TIPO_DIRECTORIO else 'el protocolo'} {protocolo.nombre} de {directiva.instalacion.nombre}."[:300])
            return Response(status=status.HTTP_204_NO_CONTENT)
        disposicion = "attachment" if request.query_params.get("descargar") else "inline"
        url = r2_storage.generate_signed_url(protocolo.storage_key, expires=300, filename=protocolo.nombre, disposition=disposicion)
        return Response({"url": url, "nombre": protocolo.nombre})


class DirectivaGuardiaViewSet(viewsets.ModelViewSet):
    serializer_class = DirectivaGuardiaSerializer
    permission_classes = [AccesoDirectivas]

    def get_queryset(self):
        queryset = DirectivaGuardia.objects.select_related("directiva__instalacion")
        directiva = self.request.query_params.get("directiva")
        return queryset.filter(directiva_id=directiva) if directiva else queryset

    def perform_create(self, serializer):
        guardia = serializer.save()
        registrar_actividad(guardia.directiva, self.request.user,
                            f"{_nombre(self.request.user)} agregó a {guardia.nombre_completo or guardia.rut} en {guardia.directiva.instalacion.nombre}.")

    def perform_update(self, serializer):
        fotos_antes = {k: getattr(serializer.instance, f"{k}_foto") for k in ("cedula", "os10", "antecedentes")}
        guardia = serializer.save()
        for documento, antes in fotos_antes.items():
            if getattr(guardia, f"{documento}_foto") and getattr(guardia, f"{documento}_foto") != antes:
                registrar_actividad(guardia.directiva, self.request.user,
                                    f"{_nombre(self.request.user)} subió {DOCUMENTOS[documento].lower()} de {guardia.nombre_completo} ({guardia.directiva.instalacion.nombre}).")


class ReglaAlertaViewSet(viewsets.ModelViewSet):
    queryset = ReglaAlerta.objects.all()
    serializer_class = ReglaAlertaSerializer
    permission_classes = [AccesoDirectivas]


class SchemaView(APIView):
    permission_classes = [AccesoDirectivas]

    def get(self, request):
        return Response(schema_publico())


class AlertasView(APIView):
    """GET: documentos que ya entraron en el plazo de aviso. POST: registra que se pidió la renovación."""

    permission_classes = [AccesoDirectivas]

    def get(self, request):
        directivas = Directiva.objects.filter(instalacion__activa=True)
        if request.query_params.get("mias"):
            directivas = directivas.filter(supervisor=request.user)
        if request.query_params.get("directiva"):
            directivas = directivas.filter(pk=request.query_params["directiva"])
        alertas = alertas_activas(directivas)
        resumen = {
            "vencidos": sum(1 for a in alertas if a["nivel"] == "vencido"),
            "criticos": sum(1 for a in alertas if a["nivel"] == "critico"),
            "proximos": sum(1 for a in alertas if a["nivel"] == "proximo"),
        }
        return Response({"resumen": resumen, "alertas": alertas})

    def post(self, request):
        referencia = str(request.data.get("referencia") or "")
        documento = request.data.get("documento")
        if documento not in DOCUMENTOS or ":" not in referencia:
            raise ValidationError({"detail": "Documento o referencia inválidos."})
        tipo, _, pk = referencia.partition(":")
        objeto = get_object_or_404(DirectivaGuardia if tipo == "guardia" else Directiva, pk=pk)
        objeto.renovaciones = {**objeto.renovaciones, documento: timezone.now().isoformat()}
        objeto.save(update_fields=["renovaciones"])
        directiva = objeto.directiva if tipo == "guardia" else objeto
        quien = f" de {objeto.nombre_completo}" if tipo == "guardia" else ""
        registrar_actividad(directiva, request.user,
                            f"{_nombre(request.user)} pidió renovar {DOCUMENTOS[documento].lower()}{quien} ({directiva.instalacion.nombre}).")
        return Response({"renovaciones": objeto.renovaciones})


class ActividadView(APIView):
    permission_classes = [AccesoDirectivas]

    def get(self, request):
        queryset = ActividadDirectiva.objects.select_related("directiva__instalacion")
        if request.query_params.get("directiva"):
            queryset = queryset.filter(directiva_id=request.query_params["directiva"])
        return Response(ActividadSerializer(queryset[:30], many=True).data)


class AvisosView(APIView):
    permission_classes = [AccesoDirectivas]

    def get(self, request):
        dias = int(request.query_params.get("dias") or 1)
        desde = timezone.now() - timedelta(days=dias)
        return Response(AvisoEnviadoSerializer(AvisoEnviado.objects.filter(enviado_en__gte=desde)[:50], many=True).data)


class TerritorioView(APIView):
    """Regiones y comunas (DPA) para los selectores del bloque 1."""

    permission_classes = [AccesoDirectivas]

    def get(self, request):
        return Response(regiones_y_comunas())


class ResumenView(APIView):
    """Indicadores para el panel general del admin (cualquier usuario autenticado)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        directivas = {d.instalacion_id: d for d in Directiva.objects.prefetch_related("guardias")}
        estados = {"sin_iniciar": 0, "en_curso": 0, "lista": 0, "enviada": 0, "vencida": 0}
        avance = []
        for inst in Instalacion.objects.filter(activa=True).order_by("nombre"):
            directiva = directivas.get(inst.id)
            progreso = calcular_progreso(directiva.datos, directiva.guardias.all()) if directiva else {"total": 0}
            estado = "vencida" if _vencida(directiva) else estado_directiva(directiva, progreso)
            estados[estado] += 1
            avance.append({"instalacion": inst.nombre, "avance": progreso["total"], "estado": estado})
        return Response({"estados": estados, "avance": avance, "total": len(avance)})


MAX_DESTINATARIOS_INFORME = 20


class InformeView(APIView):
    """GET: descarga el informe gerencial en PDF. POST {"correos": [...]}: lo envía por correo."""

    permission_classes = [AccesoDirectivas]

    def _generar(self, request):
        try:
            return informe.informe_pdf(request.user)
        except ValueError as error:
            raise ValidationError({"detail": str(error)})

    def get(self, request):
        ds, pdf = self._generar(request)
        respuesta = HttpResponse(pdf, content_type="application/pdf")
        respuesta["Content-Disposition"] = (
            f'attachment; filename="informe-directivas-{ds["fecha_corte"].isoformat()}.pdf"')
        return respuesta

    def post(self, request):
        crudos = request.data.get("correos") or []
        if isinstance(crudos, str):
            crudos = crudos.replace(";", ",").split(",")
        correos = []
        for correo in crudos:
            correo = str(correo or "").strip().lower()
            if not correo or correo in correos:
                continue
            try:
                validate_email(correo)
            except DjangoValidationError:
                raise ValidationError({"correos": f"Correo inválido: {correo}"})
            correos.append(correo)
        if not correos:
            raise ValidationError({"correos": "Ingresa al menos un correo."})
        if len(correos) > MAX_DESTINATARIOS_INFORME:
            raise ValidationError({"correos": f"Máximo {MAX_DESTINATARIOS_INFORME} destinatarios por envío."})

        ds, pdf = self._generar(request)
        k = ds["k"]
        corte = informe.fmt_fecha(ds["fecha_corte"])
        url_admin = f"{getattr(settings, 'POSTULACIONES_ADMIN_URL', '').rstrip('/')}/directivas"
        texto = (f"Informe de Directivas de Funcionamiento, corte {corte}.\n\n"
                 f"Cobertura normativa: {k['cumplimiento']}% ({k['respaldo']} de {k['total']} instalaciones con directiva "
                 f"vigente o presentada a la SPD).\nAvance promedio del levantamiento: {k['avance']}%.\n\n"
                 "El informe completo va adjunto en PDF.")
        mensaje = EmailMultiAlternatives(
            subject=f"Informe Directivas de Funcionamiento · {corte} · cobertura {k['cumplimiento']}%",
            body=texto, from_email=getattr(settings, "INFORMACIONES_FROM_EMAIL", None), to=correos,
            reply_to=[request.user.email] if request.user.email else None,
        )
        mensaje.attach_alternative(informe.generar_html_correo(ds, url_admin=url_admin), "text/html")
        mensaje.attach(f"informe-directivas-{ds['fecha_corte'].isoformat()}.pdf", pdf, "application/pdf")
        try:
            mensaje.send(fail_silently=False)
        except Exception as error:  # noqa: BLE001 - el SMTP lanza tipos variados
            raise ValidationError({"detail": f"No se pudo enviar el correo: {error}"})
        registrar_actividad(None, request.user, f"{_nombre(request.user)} envió el informe de directivas a "
                                                f"{', '.join(correos)}."[:300])
        return Response({"enviado_a": correos})

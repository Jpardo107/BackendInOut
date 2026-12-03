import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import models
from django.db import transaction
from django.db.utils import OperationalError, ProgrammingError
from django.utils.dateparse import parse_date, parse_datetime
from django.utils import timezone
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from documentacion.services.r2_storage import generate_signed_url, upload_document
from user.models import PersonalEmpresa

from .models import (
    AutorizacionEntregaInventario,
    ConfiguracionAlertaStock,
    ComprobanteEntregaInventario,
    MovimientoInventario,
    PrendaInventario,
    RegistroAlertaStock,
    comprobante_entrega_upload_key,
)
from .permissions import IsInventarioRole

CHILE = ZoneInfo("America/Santiago")
PREFIJO_REGISTRO_HISTORICO = "Registro historico informativo sin impacto en stock"
from .services.codigos import normalizar_texto
from .serializers import (
    ConfiguracionAlertaStockSerializer,
    ComprobanteEntregaInventarioSerializer,
    MovimientoInventarioSerializer,
    PrendaInventarioSerializer,
)


def user_has_inventory_admin_role(user):
    cargo = getattr(getattr(user, "cargo", None), "nombre", "") or ""
    cargo = cargo.strip().lower()
    return bool(
        user
        and user.is_authenticated
        and (
            user.is_staff
            or user.is_superuser
            or any(role in cargo for role in ("rrhh", "administrador", "administrativo", "admin"))
        )
    )


def get_email_delivery_diagnostics():
    backend = str(getattr(settings, "EMAIL_BACKEND", ""))
    host = str(getattr(settings, "EMAIL_HOST", ""))
    sender = str(getattr(settings, "INFORMACIONES_FROM_EMAIL", ""))
    backend_key = backend.lower()
    errors = []

    if any(name in backend_key for name in ("console", "locmem", "dummy")):
        errors.append("El backend de correo configurado es solo de prueba y no entrega mensajes reales.")
    if backend_key.endswith("smtp.emailbackend") and host.strip().lower() in ("", "localhost", "127.0.0.1"):
        errors.append("EMAIL_HOST no apunta a un servidor SMTP externo.")

    return {
        "backend": backend,
        "host": host,
        "port": getattr(settings, "EMAIL_PORT", None),
        "sender": sender,
        "smtp_user": str(getattr(settings, "EMAIL_HOST_USER", "")),
        "use_tls": bool(getattr(settings, "EMAIL_USE_TLS", False)),
        "use_ssl": bool(getattr(settings, "EMAIL_USE_SSL", False)),
        "entrega_real": not errors,
        "errores": errors,
    }


def get_cargo_name(user):
    return (getattr(getattr(user, "cargo", None), "nombre", "") or "").strip()


def get_cargo_key(user):
    return get_cargo_name(user).lower()


def user_is_rrhh(user):
    return "rrhh" in get_cargo_key(user)


def user_is_supervisor(user):
    cargo = get_cargo_key(user)
    return "supervisor" in cargo or "coordinador de operaciones" in cargo


def user_can_manage_delivery_authorizations(user):
    cargo = get_cargo_key(user)
    return bool(
        user
        and user.is_authenticated
        and (
            (user.is_superuser and "tecnico" in cargo)
            or "encargado rrhh" in cargo
        )
    )


def user_is_delivery_authorization_candidate(user):
    cargo = get_cargo_key(user)
    return any(role in cargo for role in ("gerente", "operaciones", "supervisor", "rrhh"))


def user_can_deliver_inventory(user):
    if not user or not user.is_authenticated:
        return False
    # RRHH y Supervisores pueden concretar entregas por las funciones propias de su cargo.
    if user.is_staff or user.is_superuser or user_is_rrhh(user) or user_is_supervisor(user):
        return True
    if not user_is_delivery_authorization_candidate(user):
        return False
    try:
        return AutorizacionEntregaInventario.objects.filter(usuario=user, autorizado=True).exists()
    except (OperationalError, ProgrammingError):
        return False


def normalize_scanned_code(value):
    code = str(value or "").strip()
    if not code:
        return ""
    return code.rstrip("/").split("/")[-1] if "/" in code else code


class PrendaInventarioViewSet(viewsets.ModelViewSet):
    serializer_class = PrendaInventarioSerializer
    permission_classes = [IsInventarioRole]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = [
        "nombre_prenda",
        "talla_prenda",
        "codigo_barra",
        "codigo_qr",
    ]
    ordering_fields = [
        "nombre_prenda",
        "talla_prenda",
        "stock_actual",
        "stock_critico",
        "actualizado_en",
    ]
    ordering = ["nombre_normalizado", "talla_normalizada"]

    def get_queryset(self):
        queryset = PrendaInventario.objects.all()
        activo = self.request.query_params.get("activo")
        bajo_stock = self.request.query_params.get("bajo_stock")

        if activo is not None:
            queryset = queryset.filter(activo=activo.lower() in ("1", "true", "si", "yes"))

        if bajo_stock is not None and bajo_stock.lower() in ("1", "true", "si", "yes"):
            queryset = queryset.filter(stock_actual__lte=models.F("stock_critico"))

        return queryset

    def perform_update(self, serializer):
        prenda = self.get_object()
        stock_antes = prenda.stock_actual
        with transaction.atomic():
            actualizada = serializer.save()
            stock_despues = actualizada.stock_actual
            if stock_antes != stock_despues:
                MovimientoInventario.objects.create(
                    prenda=actualizada,
                    tipo=MovimientoInventario.TIPO_AJUSTE,
                    cantidad=abs(stock_despues - stock_antes),
                    stock_antes=stock_antes,
                    stock_despues=stock_despues,
                    usuario_registro=self.request.user,
                    observacion="Ajuste manual por corrección de inventario.",
                )

    def _validate_inventory_delete_permission(self):
        if not user_has_inventory_admin_role(self.request.user):
            raise PermissionDenied("Solo RRHH o administración puede eliminar artículos del catálogo.")

    @action(detail=True, methods=["post"], url_path="eliminar-configuracion")
    def eliminar_configuracion(self, request, pk=None):
        self._validate_inventory_delete_permission()
        prenda = self.get_object()
        if prenda.movimientos.filter(tipo=MovimientoInventario.TIPO_ENTREGA).exists():
            raise ValidationError({"detail": "No se puede eliminar esta talla/variante porque tiene entregas asociadas."})
        prenda.activo = False
        prenda.save(update_fields=["activo", "actualizado_en"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["post"], url_path="eliminar-articulo")
    def eliminar_articulo(self, request):
        self._validate_inventory_delete_permission()
        categoria = request.data.get("categoria")
        nombre = str(request.data.get("nombre_prenda") or "").strip()
        configuraciones = PrendaInventario.objects.filter(
            categoria=categoria,
            nombre_normalizado=normalizar_texto(nombre),
            activo=True,
        )
        if not configuraciones.exists():
            raise NotFound("El artículo seleccionado ya no está activo.")
        if MovimientoInventario.objects.filter(
            prenda__in=configuraciones,
            tipo=MovimientoInventario.TIPO_ENTREGA,
        ).exists():
            raise ValidationError({"detail": "No se puede eliminar el artículo porque una de sus tallas/variantes tiene entregas asociadas."})
        configuraciones.update(activo=False, actualizado_en=timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"], url_path="buscar-codigo")
    def buscar_codigo(self, request):
        codigo = request.query_params.get("codigo", "")
        codigo_normalizado = normalize_scanned_code(codigo)

        if not codigo_normalizado:
            raise ValidationError({"codigo": "Debes indicar un codigo para buscar."})

        prenda = (
            self.get_queryset()
            .filter(
                models.Q(codigo_barra__iexact=codigo)
                | models.Q(codigo_qr__iexact=codigo)
                | models.Q(codigo_barra__iexact=codigo_normalizado)
                | models.Q(codigo_qr__iendswith=f"/{codigo_normalizado}")
            )
            .first()
        )

        if not prenda:
            raise NotFound("No existe una prenda asociada al codigo escaneado.")

        return Response(self.get_serializer(prenda).data)


class MovimientoInventarioViewSet(viewsets.ModelViewSet):
    serializer_class = MovimientoInventarioSerializer
    permission_classes = [IsInventarioRole]
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = [
        "prenda__nombre_prenda",
        "prenda__talla_prenda",
        "prenda__codigo_barra",
        "observacion",
    ]
    ordering_fields = ["creado_en", "tipo", "cantidad"]
    ordering = ["-creado_en", "-id"]
    # Los movimientos son el libro de auditoria del inventario. No se eliminan:
    # una anulacion se gestiona mediante cambiar-estado, que repone el stock.
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_queryset(self):
        queryset = (
            MovimientoInventario.objects
            .select_related("prenda", "usuario_registro", "usuario_final", "destinatario_personal")
        )
        tipo = self.request.query_params.get("tipo")
        prenda_id = self.request.query_params.get("prenda")
        estado_envio = self.request.query_params.get("estado_envio")
        usuario_final = self.request.query_params.get("usuario_final")
        mes = str(self.request.query_params.get("mes") or "").strip()
        fecha_desde = parse_date(str(self.request.query_params.get("fecha_desde") or "").strip())
        fecha_hasta = parse_date(str(self.request.query_params.get("fecha_hasta") or "").strip())

        if tipo:
            queryset = queryset.filter(tipo=tipo)

        if prenda_id:
            queryset = queryset.filter(prenda_id=prenda_id)

        if estado_envio:
            queryset = queryset.filter(estado_envio=estado_envio)

        if usuario_final:
            if usuario_final == "me":
                queryset = queryset.filter(usuario_final=self.request.user)
            else:
                queryset = queryset.filter(usuario_final_id=usuario_final)

        if mes:
            try:
                year, month = (int(part) for part in mes.split("-", 1))
                month_start = datetime(year, month, 1)
                next_month = (
                    datetime(year + 1, 1, 1)
                    if month == 12
                    else datetime(year, month + 1, 1)
                )
                current_tz = timezone.get_current_timezone()
                queryset = queryset.filter(
                    creado_en__gte=timezone.make_aware(month_start, current_tz),
                    creado_en__lt=timezone.make_aware(next_month, current_tz),
                )
            except (TypeError, ValueError):
                raise ValidationError({"mes": "Usa el formato AAAA-MM."})

        current_tz = timezone.get_current_timezone()
        if fecha_desde:
            desde = timezone.make_aware(datetime.combine(fecha_desde, time.min), current_tz)
            queryset = queryset.filter(creado_en__gte=desde)
        if fecha_hasta:
            hasta = timezone.make_aware(
                datetime.combine(fecha_hasta + timedelta(days=1), time.min),
                current_tz,
            )
            queryset = queryset.filter(creado_en__lt=hasta)

        return queryset

    @action(detail=False, methods=["post"], url_path="entrega-multiple")
    def entrega_multiple(self, request):
        if not user_can_deliver_inventory(request.user):
            raise PermissionDenied("No estás autorizado para entregar inventario.")

        destinatario_id = request.data.get("destinatario_personal")
        usuario_final = request.data.get("usuario_final")
        entrega_directa = bool(request.data.get("entrega_directa"))
        operaciones = bool(request.data.get("operaciones"))
        items = request.data.get("items")

        try:
            destinatario = PersonalEmpresa.objects.get(pk=destinatario_id, activo=True)
        except (PersonalEmpresa.DoesNotExist, TypeError, ValueError):
            raise ValidationError({"destinatario_personal": "Selecciona una persona activa."})

        if not isinstance(items, list) or not items:
            raise ValidationError({"items": "Agrega al menos un artículo a la entrega."})
        if len(items) > 50:
            raise ValidationError({"items": "Una entrega admite como máximo 50 artículos."})
        if sum(bool(value) for value in (entrega_directa, operaciones, usuario_final)) != 1:
            raise ValidationError(
                {"receptor": "Selecciona entrega directa, Operaciones o un supervisor."}
            )

        observacion = (
            "Entrega directa a solicitante"
            if entrega_directa
            else "Operaciones" if operaciones else ""
        )
        movimientos = []

        with transaction.atomic():
            for index, item in enumerate(items):
                if not isinstance(item, dict):
                    raise ValidationError({"items": f"El artículo {index + 1} no es válido."})
                payload = {
                    "prenda": item.get("prenda"),
                    "tipo": MovimientoInventario.TIPO_ENTREGA,
                    "cantidad": item.get("cantidad"),
                    "destinatario_personal": destinatario.pk,
                    "observacion": observacion,
                }
                if usuario_final:
                    payload["usuario_final"] = usuario_final

                serializer = self.get_serializer(data=payload)
                serializer.is_valid(raise_exception=True)
                movimientos.append(serializer.save())

        return Response(
            self.get_serializer(movimientos, many=True).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=["post"], url_path="entregas-recientes")
    def entregas_recientes(self, request):
        destinatario_id = request.data.get("destinatario_personal")
        prendas_ids = request.data.get("prendas", [])
        if not destinatario_id:
            raise ValidationError({"destinatario_personal": "Selecciona una persona."})
        if not isinstance(prendas_ids, list) or not prendas_ids:
            raise ValidationError({"prendas": "Selecciona al menos un articulo."})

        limite = timezone.now() - timedelta(days=30)
        recientes = (
            self.get_queryset()
            .filter(
                tipo=MovimientoInventario.TIPO_ENTREGA,
                destinatario_personal_id=destinatario_id,
                prenda_id__in=set(prendas_ids),
                creado_en__gte=limite,
            )
            .exclude(estado_envio__in=[
                MovimientoInventario.ESTADO_DEVUELTO,
                MovimientoInventario.ESTADO_CANCELADO,
            ])
            .order_by("-creado_en", "-id")
        )
        return Response(self.get_serializer(recientes, many=True).data)

    @action(detail=False, methods=["post"], url_path="registro-manual")
    def registro_manual(self, request):
        if not user_has_inventory_admin_role(request.user):
            raise ValidationError({"detail": "No tienes permisos para registrar entregas manuales."})

        prenda_id = request.data.get("prenda")
        destinatario_id = request.data.get("destinatario_personal")
        cantidad_raw = request.data.get("cantidad")
        fecha_raw = str(request.data.get("fecha_entrega") or "").strip()
        observacion = str(request.data.get("observacion") or "").strip()

        try:
            cantidad = int(cantidad_raw)
        except (TypeError, ValueError):
            raise ValidationError({"cantidad": "La cantidad debe ser un numero entero."})

        if cantidad <= 0:
            raise ValidationError({"cantidad": "La cantidad debe ser mayor a cero."})

        permitir_duplicado = str(request.data.get("permitir_duplicado") or "").lower() in ("1", "true", "si")

        fecha_entrega = parse_datetime(fecha_raw)
        if fecha_entrega is None:
            fecha_date = parse_date(fecha_raw)
            if fecha_date:
                # Mediodía en Chile: con medianoche UTC la entrega quedaba
                # registrada el día (o mes) anterior en el admin.
                fecha_entrega = min(
                    datetime.combine(fecha_date, time(12), tzinfo=CHILE),
                    timezone.now(),
                )

        if fecha_entrega is None:
            raise ValidationError({"fecha_entrega": "Indica una fecha de entrega valida."})

        if timezone.is_naive(fecha_entrega):
            fecha_entrega = timezone.make_aware(fecha_entrega, CHILE)

        if fecha_entrega > timezone.now():
            raise ValidationError({"fecha_entrega": "La fecha de entrega no puede ser futura."})

        try:
            destinatario = PersonalEmpresa.objects.get(pk=destinatario_id, activo=True)
        except PersonalEmpresa.DoesNotExist:
            raise ValidationError({"destinatario_personal": "Selecciona una persona activa."})

        with transaction.atomic():
            try:
                prenda = PrendaInventario.objects.select_for_update().get(pk=prenda_id, activo=True)
            except PrendaInventario.DoesNotExist:
                raise ValidationError({"prenda": "Selecciona una prenda activa."})

            # La prenda queda bloqueada, así que dos envíos simultáneos del
            # mismo registro también se detectan aquí.
            dia = fecha_entrega.astimezone(CHILE).date()
            inicio_dia = datetime.combine(dia, time.min, tzinfo=CHILE)
            duplicado = (
                MovimientoInventario.objects.filter(
                    prenda=prenda,
                    tipo=MovimientoInventario.TIPO_ENTREGA,
                    destinatario_personal=destinatario,
                    cantidad=cantidad,
                    observacion__startswith=PREFIJO_REGISTRO_HISTORICO,
                )
                .filter(
                    models.Q(creado_en__gte=inicio_dia, creado_en__lt=inicio_dia + timedelta(days=1))
                    # Registros antiguos guardados a medianoche UTC.
                    | models.Q(creado_en=datetime.combine(dia, time.min, tzinfo=ZoneInfo("UTC")))
                )
                .exists()
            )
            if duplicado and not permitir_duplicado:
                return Response(
                    {
                        "detail": (
                            f"Ya existe una entrega registrada de {cantidad} {prenda.nombre_prenda} "
                            f"{prenda.talla_prenda} para {destinatario.nombre_completo} "
                            f"el {dia.strftime('%d-%m-%Y')}."
                        ),
                        "duplicado": True,
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            stock_antes = prenda.stock_actual
            stock_despues = stock_antes

            detalle_observacion = PREFIJO_REGISTRO_HISTORICO
            if observacion:
                detalle_observacion = f"{detalle_observacion}: {observacion}"

            movimiento = MovimientoInventario.objects.create(
                prenda=prenda,
                tipo=MovimientoInventario.TIPO_ENTREGA,
                cantidad=cantidad,
                stock_antes=stock_antes,
                stock_despues=stock_despues,
                usuario_registro=request.user,
                destinatario_personal=destinatario,
                observacion=detalle_observacion,
                estado_envio=MovimientoInventario.ESTADO_RECIBIDO,
                fecha_estado_envio=fecha_entrega,
            )
            MovimientoInventario.objects.filter(pk=movimiento.pk).update(creado_en=fecha_entrega)
            movimiento.refresh_from_db()

        serializer = self.get_serializer(movimiento)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["patch"], url_path="cambiar-estado")
    def cambiar_estado(self, request, pk=None):
        nuevo_estado = request.data.get("estado_envio")
        observacion = str(request.data.get("observacion") or "").strip()
        estados_permitidos = {
            MovimientoInventario.ESTADO_RECIBIDO,
            MovimientoInventario.ESTADO_DEVUELTO,
            MovimientoInventario.ESTADO_CANCELADO,
        }

        if nuevo_estado not in estados_permitidos:
            raise ValidationError({
                "estado_envio": "Estado invalido. Usa recibido, devuelto o cancelado."
            })

        if nuevo_estado == MovimientoInventario.ESTADO_RECIBIDO and not user_can_deliver_inventory(request.user):
            raise ValidationError({"detail": "No estas autorizado para entregar inventario."})

        try:
            movimiento = (
                MovimientoInventario.objects
                .select_related("prenda", "usuario_final", "usuario_registro")
                .get(pk=pk)
            )
        except MovimientoInventario.DoesNotExist:
            raise NotFound("No existe el movimiento de inventario indicado.")

        response_data = {
            "id": movimiento.id,
            "estado_envio": movimiento.estado_envio,
            "fecha_estado_envio": movimiento.fecha_estado_envio,
            "observacion": movimiento.observacion,
        }

        if movimiento.tipo != MovimientoInventario.TIPO_ENTREGA:
            raise ValidationError({"detail": "Solo las entregas tienen estado de envio."})

        if (
            not user_has_inventory_admin_role(request.user)
            and movimiento.usuario_final_id != request.user.id
        ):
            raise ValidationError({"detail": "No puedes gestionar una entrega asignada a otro supervisor."})

        if movimiento.estado_envio == nuevo_estado:
            return Response(response_data)

        if movimiento.estado_envio in (
            MovimientoInventario.ESTADO_RECIBIDO,
            MovimientoInventario.ESTADO_DEVUELTO,
            MovimientoInventario.ESTADO_CANCELADO,
        ):
            raise ValidationError(
                {"estado_envio": "Esta entrega ya fue gestionada y no puede cambiar nuevamente."}
            )

        if movimiento.estado_envio != MovimientoInventario.ESTADO_EN_TRANSITO:
            raise ValidationError(
                {"estado_envio": "Solo una entrega en transito puede cambiar de estado."}
            )

        fecha_estado = timezone.now()
        nueva_observacion = movimiento.observacion
        if observacion:
            nueva_observacion = (
                f"{movimiento.observacion}\n{observacion}".strip()
                if movimiento.observacion else observacion
            )

        if nuevo_estado == MovimientoInventario.ESTADO_RECIBIDO:
            MovimientoInventario.objects.filter(pk=movimiento.pk).update(
                estado_envio=nuevo_estado,
                fecha_estado_envio=fecha_estado,
                observacion=nueva_observacion,
            )
            return Response({
                "id": movimiento.id,
                "estado_envio": nuevo_estado,
                "fecha_estado_envio": fecha_estado,
                "observacion": nueva_observacion,
            })

        with transaction.atomic():
            updated = MovimientoInventario.objects.filter(
                pk=movimiento.pk,
                estado_envio=MovimientoInventario.ESTADO_EN_TRANSITO,
            ).update(
                estado_envio=nuevo_estado,
                fecha_estado_envio=fecha_estado,
                observacion=nueva_observacion,
            )

            if not updated:
                raise ValidationError(
                    {"estado_envio": "Esta entrega ya fue gestionada por otro proceso."}
                )

            try:
                prenda = PrendaInventario.objects.select_for_update().get(pk=movimiento.prenda_id)
            except PrendaInventario.DoesNotExist:
                raise NotFound("No existe la prenda asociada al movimiento.")
            stock_antes = prenda.stock_actual
            stock_despues = stock_antes + movimiento.cantidad
            prenda.stock_actual = stock_despues
            prenda.save(update_fields=["stock_actual", "actualizado_en"])

            MovimientoInventario.objects.create(
                prenda=prenda,
                tipo=MovimientoInventario.TIPO_RECEPCION,
                cantidad=movimiento.cantidad,
                stock_antes=stock_antes,
                stock_despues=stock_despues,
                usuario_registro=request.user,
                usuario_final=movimiento.usuario_final,
                destinatario_personal=movimiento.destinatario_personal,
                observacion=f"Retorno por entrega {movimiento.id}: {nuevo_estado}",
                estado_envio=MovimientoInventario.ESTADO_NO_APLICA,
            )

        return Response({
            "id": movimiento.id,
            "estado_envio": nuevo_estado,
            "fecha_estado_envio": fecha_estado,
            "observacion": nueva_observacion,
        })


class ComprobanteEntregaInventarioViewSet(viewsets.ModelViewSet):
    serializer_class = ComprobanteEntregaInventarioSerializer
    permission_classes = [IsInventarioRole]
    parser_classes = [MultiPartParser, FormParser]
    http_method_names = ["get", "post", "head", "options"]
    ordering = ["-creado_en", "-id"]

    def get_queryset(self):
        return (
            ComprobanteEntregaInventario.objects
            .select_related("destinatario_personal", "supervisor")
            .prefetch_related("movimientos")
        )

    def create(self, request, *args, **kwargs):
        archivo = request.FILES.get("archivo")
        movimientos_raw = request.data.get("movimientos", "")

        if not archivo:
            raise ValidationError({"archivo": "Debes adjuntar el PDF del comprobante."})

        if getattr(archivo, "content_type", "") != "application/pdf":
            raise ValidationError({"archivo": "El comprobante debe ser un archivo PDF."})

        try:
            movimientos_ids = json.loads(movimientos_raw) if isinstance(movimientos_raw, str) else movimientos_raw
        except json.JSONDecodeError:
            movimientos_ids = []

        if not isinstance(movimientos_ids, list) or not movimientos_ids:
            raise ValidationError({"movimientos": "Debes indicar los movimientos incluidos en el comprobante."})

        movimientos = list(
            MovimientoInventario.objects
            .select_related("destinatario_personal", "usuario_final")
            .filter(id__in=movimientos_ids, tipo=MovimientoInventario.TIPO_ENTREGA)
        )

        if len(movimientos) != len(set(movimientos_ids)):
            raise ValidationError({"movimientos": "Uno o más movimientos no existen o no son entregas."})

        destinatario = next((movimiento.destinatario_personal for movimiento in movimientos if movimiento.destinatario_personal), None)
        supervisor = next((movimiento.usuario_final for movimiento in movimientos if movimiento.usuario_final), None)
        nombre_original = getattr(archivo, "name", "") or "comprobante-entrega.pdf"
        storage_key = comprobante_entrega_upload_key(nombre_original)
        upload_document(archivo, storage_key)

        comprobante = ComprobanteEntregaInventario.objects.create(
            destinatario_personal=destinatario,
            supervisor=supervisor or request.user,
            storage_key=storage_key,
            nombre_original=nombre_original,
            mime_type=getattr(archivo, "content_type", "") or "application/pdf",
            size=getattr(archivo, "size", 0) or 0,
        )
        comprobante.movimientos.set(movimientos)

        serializer = self.get_serializer(comprobante)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"], url_path="descargar")
    def descargar(self, request, pk=None):
        comprobante = self.get_object()
        try:
            url = generate_signed_url(
                comprobante.storage_key,
                expires=600,
                filename=comprobante.nombre_original or f"comprobante-entrega-{comprobante.id}.pdf",
                disposition="attachment",
            )
        except Exception:
            raise ValidationError({"detail": "No se pudo generar el enlace de descarga del comprobante."})

        return Response({"url": url})


class AutorizadosEntregaInventarioView(APIView):
    permission_classes = [IsInventarioRole]

    def get(self, request):
        usuarios = (
            request.user.__class__.objects
            .select_related("cargo")
            .filter(is_active=True)
            .filter(
                models.Q(cargo__nombre__icontains="gerente")
                | models.Q(cargo__nombre__icontains="operaciones")
                | models.Q(cargo__nombre__icontains="supervisor")
                | models.Q(cargo__nombre__icontains="rrhh")
            )
            .order_by("nombres", "apellidos")
        )
        try:
            autorizaciones = {
                item.usuario_id: item
                for item in AutorizacionEntregaInventario.objects.filter(usuario__in=usuarios)
            }
        except (OperationalError, ProgrammingError):
            autorizaciones = {}

        return Response([
            {
                "id": usuario.id,
                "nombre": f"{usuario.nombres} {usuario.apellidos}".strip(),
                "username": usuario.username,
                "email": usuario.email,
                "cargo": get_cargo_name(usuario),
                "autorizado": True if (user_is_rrhh(usuario) or user_is_supervisor(usuario)) else bool(autorizaciones.get(usuario.id) and autorizaciones[usuario.id].autorizado),
                "obligatorio": user_is_rrhh(usuario) or user_is_supervisor(usuario),
                "editable": not (user_is_rrhh(usuario) or user_is_supervisor(usuario)),
            }
            for usuario in usuarios
        ])

    def post(self, request):
        usuario_id = request.data.get("usuario")
        autorizado = bool(request.data.get("autorizado"))
        password = str(request.data.get("password") or "")

        if not request.user.check_password(password):
            raise ValidationError({"password": "La autenticacion no es valida."})

        if not user_can_manage_delivery_authorizations(request.user):
            raise ValidationError({"detail": "Solo el tecnico superadmin o el encargado de RRHH puede modificar autorizaciones."})

        try:
            usuario = request.user.__class__.objects.select_related("cargo").get(pk=usuario_id, is_active=True)
        except request.user.__class__.DoesNotExist:
            raise NotFound("No existe el usuario indicado.")

        if user_is_rrhh(usuario) or user_is_supervisor(usuario):
            raise ValidationError({"usuario": "RRHH y Supervisores siempre estan autorizados por su cargo."})

        if not user_is_delivery_authorization_candidate(usuario):
            raise ValidationError({"usuario": "Solo gerentes, operaciones y supervisores pueden ser autorizados."})

        try:
            autorizacion, _ = AutorizacionEntregaInventario.objects.update_or_create(
                usuario=usuario,
                defaults={
                    "autorizado": autorizado,
                    "actualizado_por": request.user,
                },
            )
        except (OperationalError, ProgrammingError):
            raise ValidationError({"detail": "La tabla de autorizaciones no existe. Ejecuta las migraciones del backend."})

        return Response({
            "id": usuario.id,
            "nombre": f"{usuario.nombres} {usuario.apellidos}".strip(),
            "username": usuario.username,
            "email": usuario.email,
            "cargo": get_cargo_name(usuario),
            "autorizado": autorizacion.autorizado,
            "obligatorio": False,
            "editable": True,
        })


class ConfiguracionAlertaStockView(APIView):
    permission_classes = [IsInventarioRole]

    def get_object(self):
        configuracion, _ = ConfiguracionAlertaStock.objects.get_or_create(pk=1)
        return configuracion

    def get(self, request):
        data = ConfiguracionAlertaStockSerializer(self.get_object()).data
        ultimo = RegistroAlertaStock.objects.select_related("prenda").first()
        data["ultimo_intento"] = (
            {
                "prenda": f"{ultimo.prenda.nombre_prenda} / {ultimo.prenda.talla_prenda}",
                "stock_actual": ultimo.stock_actual,
                "stock_critico": ultimo.stock_critico,
                "destinatarios": ultimo.destinatarios,
                "enviado": ultimo.enviado,
                "error": ultimo.error,
                "creado_en": ultimo.creado_en,
            }
            if ultimo else None
        )
        return Response(data)

    def put(self, request):
        if not user_has_inventory_admin_role(request.user):
            raise PermissionDenied("Solo usuarios administrativos pueden configurar alertas de stock.")
        configuracion = self.get_object()
        serializer = ConfiguracionAlertaStockSerializer(configuracion, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(actualizado_por=request.user)
        return Response(serializer.data)

    patch = put

    def post(self, request):
        if not user_has_inventory_admin_role(request.user):
            raise PermissionDenied("Solo usuarios administrativos pueden probar alertas de stock.")

        destinatarios = self.get_object().destinatarios
        if not destinatarios:
            raise ValidationError({"detail": "Guarda al menos un correo destinatario antes de realizar la prueba."})

        diagnostico = get_email_delivery_diagnostics()
        if not diagnostico["entrega_real"]:
            return Response(
                {
                    "detail": " ".join(diagnostico["errores"]),
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            message = EmailMultiAlternatives(
                subject="PRUEBA: Alertas de stock INOUT",
                body=(
                    "Este es un correo de prueba del sistema de alertas de stock de INOUT.\n\n"
                    "La configuración de correo está operativa."
                ),
                from_email=settings.INFORMACIONES_FROM_EMAIL,
                to=destinatarios,
            )
            message.attach_alternative(
                '<div style="font-family:Arial,sans-serif;color:#1f2937;max-width:620px">'
                '<div style="background:#193040;color:white;padding:16px 20px;font-size:18px;font-weight:bold">'
                'Prueba de alertas de stock INOUT</div>'
                '<div style="border:1px solid #d9e2ec;padding:20px">'
                '<p>La configuración de correo está operativa.</p></div></div>',
                "text/html",
            )
            enviados = message.send(fail_silently=False)
            if enviados != 1:
                raise RuntimeError("El servidor de correo no confirmó el envío.")
        except Exception as exc:
            return Response(
                {"detail": f"No fue posible enviar el correo de prueba: {str(exc)[:500]}"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response({
            "detail": "El servidor SMTP aceptó el correo de prueba.",
            "destinatarios": destinatarios,
        })

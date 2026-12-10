"""Cálculo de vencimientos y envío de avisos según las reglas configuradas en el admin."""
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMessage
from django.db.models import Q
from django.utils import timezone

from user.models import Usuario

from .models import ActividadDirectiva, AvisoEnviado, Directiva, ReglaAlerta
from .schema import DOCUMENTOS, VIGENCIA_ANTECEDENTES_DIAS, es_si

# Palabras del cargo que identifican a cada destinatario de las reglas.
CARGOS_DESTINATARIO = {
    "rrhh": ("rrhh", "recursos humanos"),
    "prevencion": ("preven",),
    "gerencia": ("gerent", "gerencia"),
    "encargado": ("directiva",),
}


def hoy():
    return timezone.localdate()


def _guardia_docs(guardia):
    if guardia.os10_vencimiento:
        yield "os10", guardia.os10_vencimiento
    if guardia.cedula_vencimiento:
        yield "cedula", guardia.cedula_vencimiento
    if guardia.antecedentes_emision:
        yield "antecedentes", guardia.antecedentes_emision + timedelta(days=VIGENCIA_ANTECEDENTES_DIAS)


def vencimientos(directivas=None):
    """Todos los documentos con fecha de vencimiento conocida, de guardias e instalaciones."""
    if directivas is None:
        directivas = Directiva.objects.filter(instalacion__activa=True)
    directivas = directivas.select_related("instalacion", "supervisor").prefetch_related("guardias")
    hoy_ = hoy()
    items = []
    for directiva in directivas:
        base = {"directiva_id": directiva.id, "instalacion": directiva.instalacion.nombre,
                "instalacion_id": directiva.instalacion_id, "supervisor": str(directiva.supervisor or "")}
        for guardia in directiva.guardias.all():
            for documento, vence in _guardia_docs(guardia):
                items.append({**base, "documento": documento, "referencia": f"guardia:{guardia.id}",
                              "guardia_id": guardia.id, "persona": guardia.nombre_completo or guardia.rut,
                              "fecha_vencimiento": vence, "dias_restantes": (vence - hoy_).days,
                              "renovacion_solicitada_en": guardia.renovaciones.get(documento)})
        sistemas = directiva.datos.get("sistemas") or {}
        docs_directiva = [("directiva", directiva.fecha_vencimiento)]
        if es_si(sistemas.get("alarmas_externalizado")) or es_si(sistemas.get("cctv_externalizado")):
            docs_directiva.append(("autorizacion_monitoreo", directiva.autorizacion_monitoreo_vencimiento))
        for documento, vence in docs_directiva:
            if vence:
                items.append({**base, "documento": documento, "referencia": f"directiva:{directiva.id}",
                              "guardia_id": None, "persona": "",
                              "fecha_vencimiento": vence, "dias_restantes": (vence - hoy_).days,
                              "renovacion_solicitada_en": directiva.renovaciones.get(documento)})
    for item in items:
        item["documento_label"] = DOCUMENTOS[item["documento"]]
    return sorted(items, key=lambda item: item["dias_restantes"])


def umbral_actual(dias_restantes, dias_regla):
    """Menor umbral ya alcanzado (0 si venció), o None si aún no corresponde avisar."""
    if dias_restantes < 0:
        return 0
    alcanzados = [d for d in dias_regla if dias_restantes <= d]
    return min(alcanzados) if alcanzados else None


def alertas_activas(directivas=None):
    reglas = {r.documento: r for r in ReglaAlerta.objects.all()}
    enviados = {}
    for aviso in AvisoEnviado.objects.order_by("enviado_en"):
        enviados[(aviso.referencia, aviso.documento, aviso.fecha_vencimiento)] = aviso
    alertas = []
    for item in vencimientos(directivas):
        regla = reglas.get(item["documento"])
        if not regla or not regla.activa:
            continue
        umbral = umbral_actual(item["dias_restantes"], regla.dias)
        if umbral is None:
            continue
        ultimo = enviados.get((item["referencia"], item["documento"], item["fecha_vencimiento"]))
        pendientes = sorted((d for d in regla.dias if d < item["dias_restantes"]), reverse=True)
        item.update({
            "nivel": "vencido" if item["dias_restantes"] < 0 else "critico" if item["dias_restantes"] <= 15 else "proximo",
            "umbral": umbral,
            "ultimo_aviso": {"umbral": ultimo.umbral, "enviado_en": ultimo.enviado_en} if ultimo else None,
            "proximo_aviso": pendientes[0] if pendientes else None,
            "destinatarios": regla.destinatarios,
            "canales": regla.canales,
        })
        alertas.append(item)
    return alertas


def correos_destinatarios(regla, directiva, vencido):
    correos = set()
    for destinatario in regla.destinatarios:
        if destinatario == "supervisor":
            if directiva.supervisor and directiva.supervisor.email:
                correos.add(directiva.supervisor.email)
            continue
        if destinatario == "gerencia" and not vencido:
            continue
        filtro = Q()
        for palabra in CARGOS_DESTINATARIO.get(destinatario, ()):
            filtro |= Q(cargo__nombre__icontains=palabra)
        if filtro:
            correos.update(Usuario.objects.filter(filtro, is_active=True).exclude(email="").values_list("email", flat=True))
    correos.update(c.strip() for c in regla.correos_extra.replace(";", ",").split(",") if c.strip())
    return sorted(correos)


def mensaje_alerta(item):
    quien = f" de {item['persona']}" if item["persona"] else ""
    if item["dias_restantes"] < 0:
        estado = f"venció hace {-item['dias_restantes']} días"
    elif item["dias_restantes"] == 0:
        estado = "vence hoy"
    else:
        estado = f"vence en {item['dias_restantes']} días"
    return (f"{item['documento_label']}{quien} ({item['instalacion']}) {estado}, "
            f"el {item['fecha_vencimiento'].strftime('%d-%m-%Y')}.")


def enviar_avisos(dry_run=False):
    """Envía los avisos cuyo umbral se alcanzó y aún no se habían enviado. Devuelve los enviados."""
    reglas = {r.documento: r for r in ReglaAlerta.objects.filter(activa=True)}
    directivas = {d.id: d for d in Directiva.objects.select_related("supervisor", "instalacion")}
    enviados = []
    for item in vencimientos():
        regla = reglas.get(item["documento"])
        if not regla:
            continue
        umbral = umbral_actual(item["dias_restantes"], regla.dias)
        if umbral is None:
            continue
        clave = {"referencia": item["referencia"], "documento": item["documento"],
                 "fecha_vencimiento": item["fecha_vencimiento"], "umbral": umbral}
        if AvisoEnviado.objects.filter(**clave).exists():
            continue
        directiva = directivas[item["directiva_id"]]
        correos = correos_destinatarios(regla, directiva, umbral == 0) if "correo" in regla.canales else []
        mensaje = mensaje_alerta(item)
        if dry_run:
            enviados.append({**clave, "mensaje": mensaje, "correos": correos})
            continue
        if correos:
            EmailMessage(
                subject=f"[Directivas] {mensaje}",
                body=f"{mensaje}\n\nRevisa el módulo de directivas de funcionamiento para gestionar la renovación.",
                from_email=getattr(settings, "INFORMACIONES_FROM_EMAIL", None), to=correos,
            ).send(fail_silently=False)
        AvisoEnviado.objects.create(**clave, mensaje=mensaje, destinatarios=", ".join(correos), canales=regla.canales)
        ActividadDirectiva.objects.create(directiva=directiva, texto=f"Aviso automático: {mensaje}")
        enviados.append({**clave, "mensaje": mensaje, "correos": correos})
    return enviados

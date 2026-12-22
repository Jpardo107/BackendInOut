"""Mutual de Seguridad más cercana que está atendiendo.

Cada centro de la mutualidad (ServicioEmergencia, categoría «mutualidad») declara si atiende 24 horas o su
horario semanal. De noche, fines de semana y festivos solo atienden los centros 24 horas (en Santiago, los
principales), así que «la más cercana» depende del momento: se elige siempre entre los que están abiertos.
"""
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from rest_framework.exceptions import ValidationError

from .geo import haversine_km
from .models import EstadoVerificacion, ServicioEmergencia

ZONA_CHILE = ZoneInfo("America/Santiago")
TRAMOS = {"lun_vie": "Lunes a viernes", "sab": "Sábado", "dom": "Domingo y festivos"}
RANGO_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")
# Momentos de referencia para la directiva: un martes a media mañana y un sábado de noche.
REFERENCIA_HABIL = (1, time(11, 0))
REFERENCIA_FUERA = (5, time(23, 0))
# Festivos de fecha fija (Chile). Los que se trasladan cada año se agregan en settings.FERIADOS_EXTRA ("AAAA-MM-DD").
FESTIVOS_FIJOS = {(1, 1), (5, 1), (5, 21), (7, 16), (8, 15), (9, 18), (9, 19), (11, 1), (12, 8), (12, 25)}


def ahora_chile():
    return datetime.now(ZONA_CHILE)


def _pascua(anio):
    """Domingo de Pascua (algoritmo anónimo gregoriano)."""
    a, b, c = anio % 19, anio // 100, anio % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    return date(anio, mes, ((h + l - 7 * m + 114) % 31) + 1)


def es_festivo(dia):
    if (dia.month, dia.day) in FESTIVOS_FIJOS:
        return True
    pascua = _pascua(dia.year)
    if dia in (pascua - timedelta(days=2), pascua - timedelta(days=1)):  # Viernes y Sábado Santo
        return True
    return dia.isoformat() in set(getattr(settings, "FERIADOS_EXTRA", []))


def _tramo(dia):
    if es_festivo(dia) or dia.weekday() == 6:
        return "dom"
    return "sab" if dia.weekday() == 5 else "lun_vie"


def _rango(texto):
    m = RANGO_RE.match(str(texto or ""))
    if not m:
        return None
    h1, m1, h2, m2 = map(int, m.groups())
    if h1 > 24 or h2 > 24 or m1 > 59 or m2 > 59:
        return None
    return h1 * 60 + m1, h2 * 60 + m2


def validar_horario(horario):
    """{"lun_vie": "08:00-20:00", "sab": "09:00-13:00", "dom": ""}; vacío = cerrado."""
    if not isinstance(horario, dict) or set(horario) - set(TRAMOS):
        raise ValidationError({"horario_semanal": f"Usa las claves {', '.join(TRAMOS)}."})
    limpio = {}
    for clave, valor in horario.items():
        valor = str(valor or "").strip()
        if valor and not _rango(valor):
            raise ValidationError({"horario_semanal": f"{TRAMOS[clave]}: usa el formato HH:MM-HH:MM."})
        limpio[clave] = valor
    return limpio


def atiende(servicio, momento):
    """True si el centro está abierto en ese momento (hora de Chile). Sin horario informado: no se asume abierto."""
    if servicio.atiende_24h:
        return True
    momento = momento.astimezone(ZONA_CHILE)
    minuto = momento.hour * 60 + momento.minute
    horario = servicio.horario_semanal or {}
    rango = _rango(horario.get(_tramo(momento.date())))
    if rango:
        inicio, fin = rango
        if inicio <= fin and inicio <= minuto < fin:
            return True
        if inicio > fin and minuto >= inicio:  # turno que cruza la medianoche
            return True
    # Turno nocturno iniciado el día anterior (ej. 20:00-08:00).
    previo = _rango(horario.get(_tramo(momento.date() - timedelta(days=1))))
    return bool(previo and previo[0] > previo[1] and minuto < previo[1])


def texto_horario(servicio):
    if servicio.atiende_24h:
        return "24 horas, todos los días"
    horario = servicio.horario_semanal or {}
    partes = [f"{TRAMOS[k]} {horario[k]}" for k in TRAMOS if horario.get(k)]
    return " · ".join(partes) or servicio.horario or "Horario no informado"


def centros(lat=None, lon=None):
    qs = (ServicioEmergencia.objects.filter(categoria="mutualidad", activo=True)
          .exclude(estado_verificacion=EstadoVerificacion.DESACTUALIZADO).select_related("fuente"))
    institucion = getattr(settings, "MUTUALIDAD_NOMBRE", "Mutual de Seguridad")
    if institucion:
        qs = [s for s in qs if institucion.lower() in f"{s.nombre} {s.institucion}".lower()]
    else:
        qs = list(qs)
    if lat is not None:
        qs.sort(key=lambda s: haversine_km(lat, lon, s.latitud, s.longitud))
    return qs


def _momento_referencia(dia_semana, hora):
    hoy = ahora_chile().date()
    dia = hoy + timedelta(days=(dia_semana - hoy.weekday()) % 7 or 7)
    while es_festivo(dia):
        dia += timedelta(days=7)
    return datetime.combine(dia, hora, ZONA_CHILE)


def mas_cercana_abierta(lat, lon, momento, lista=None):
    for s in lista if lista is not None else centros(lat, lon):
        if atiende(s, momento):
            return s
    return None


def serializar(s, lat, lon):
    from .servicios import serializar_servicio

    return {**serializar_servicio(s, lat, lon), "atiende_24h": bool(s.atiende_24h),
            "horario_texto": texto_horario(s), "pendiente": s.estado_verificacion != EstadoVerificacion.VERIFICADO}


def resumen(lat, lon, momento=None):
    """La mutual atendiendo ahora y las de referencia para días hábiles y para noches/fines de semana."""
    if lat is None or lon is None:
        return None
    momento = momento or ahora_chile()
    lista = centros(lat, lon)
    ahora = mas_cercana_abierta(lat, lon, momento, lista)
    habil = mas_cercana_abierta(lat, lon, _momento_referencia(*REFERENCIA_HABIL), lista)
    fuera = mas_cercana_abierta(lat, lon, _momento_referencia(*REFERENCIA_FUERA), lista)
    return {
        "momento": momento.astimezone(ZONA_CHILE).isoformat(),
        "tramo": TRAMOS[_tramo(momento.astimezone(ZONA_CHILE).date())],
        "ahora": serializar(ahora, lat, lon) if ahora else None,
        "habil": serializar(habil, lat, lon) if habil else None,
        "fuera_horario": serializar(fuera, lat, lon) if fuera else None,
        "centros": len(lista),
        "sin_horario": sum(1 for s in lista if not s.atiende_24h and not any((s.horario_semanal or {}).values())),
    }

"""Al crear una instalación se ubica sola: se geocodifica la dirección y se analiza (cuadrante, servicios y mutual).

Corre en segundo plano después de guardar, para no demorar el alta. Si la dirección no se encuentra, la
instalación queda «sin ubicar» como siempre y se ubica a mano en Georreferenciación.
"""
import logging
import threading

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


def ubicar_instalacion(instalacion_id):
    from instalacion.models import Instalacion

    from . import servicios
    from .models import PerfilEmergenciaInstalacion

    close_old_connections()
    try:
        inst = Instalacion.objects.filter(pk=instalacion_id, activa=True).first()
        if not inst or not (inst.direccion or "").strip():
            return
        perfil, _ = PerfilEmergenciaInstalacion.objects.get_or_create(instalacion=inst, defaults={"direccion": inst.direccion})
        if perfil.latitud is not None:
            return
        texto = ", ".join(x for x in (inst.direccion, inst.comuna, "Chile") if x)
        resultados = servicios.geocodificar(texto)["resultados"]
        if not resultados:
            logger.info("Ubicación automática: sin resultados para %s", texto)
            return
        mejor = resultados[0]
        servicios.analizar(perfil, mejor["latitud"], mejor["longitud"])
        logger.info("Instalación %s ubicada automáticamente", inst.pk)
    except Exception:  # noqa: BLE001 - nunca debe romper el alta de la instalación
        logger.exception("No se pudo ubicar automáticamente la instalación %s", instalacion_id)
    finally:
        close_old_connections()


@receiver(post_save, sender="instalacion.Instalacion")
def al_crear_instalacion(sender, instance, created, **kwargs):
    if not created or not getattr(settings, "GEO_UBICAR_AL_CREAR", True):
        return
    transaction.on_commit(lambda: threading.Thread(target=ubicar_instalacion, args=(instance.pk,), daemon=True).start())

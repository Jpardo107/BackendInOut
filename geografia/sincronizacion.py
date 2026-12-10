"""Sincronización periódica de fuentes oficiales (la ejecuta el cron del backend, nunca el navegador)."""
import logging
from datetime import timedelta

from django.utils import timezone

from .importadores.base import ErrorImportacion, obtener_fuente
from .importadores.oficiales import IMPORTADORES, ORDEN_SINCRONIZACION

logger = logging.getLogger(__name__)


def fuentes_vencidas():
    ahora = timezone.now()
    vencidas = []
    for clave in ORDEN_SINCRONIZACION:
        fuente = obtener_fuente(clave)
        if fuente.frecuencia_dias == 0:
            continue
        if not fuente.ultima_sincronizacion or fuente.ultima_sincronizacion <= ahora - timedelta(days=fuente.frecuencia_dias):
            vencidas.append(clave)
    return vencidas


def sincronizar(claves=None, forzar=False, usuario=None):
    """Importa las fuentes indicadas (o las vencidas). Una fuente caída no detiene a las demás
    y conserva su última versión válida."""
    from .servicios import completar_comunas

    claves = [c for c in (claves or fuentes_vencidas()) if c in IMPORTADORES]
    claves.sort(key=ORDEN_SINCRONIZACION.index)
    resultados = []
    for clave in claves:
        try:
            resultados.append(IMPORTADORES[clave]().ejecutar(forzar=forzar, usuario=usuario))
        except ErrorImportacion as error:
            logger.error("Sincronización de %s falló: %s", clave, error)
            resultados.append({"fuente": clave, "estado": "error", "detalle": str(error)[:500]})
    if resultados:
        completar_comunas()
    return {"ejecutadas": claves, "resultados": resultados}

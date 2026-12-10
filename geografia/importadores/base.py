"""Infraestructura común de importación.

Reglas:
- Se descarga y valida todo antes de tocar la base. Si algo falla, se conserva la última versión válida.
- La escritura es transaccional (todo o nada).
- Un campo corregido a mano (campos_bloqueados) no se sobrescribe: el valor nuevo queda en
  valores_fuente_pendientes y el registro pasa a «En conflicto» para que un administrador lo resuelva.
- Lo que deja de venir en la fuente no se borra: queda «Desactualizado».
"""
import hashlib
import io
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ..constantes import FUENTES
from ..models import CambioGeografico, EstadoVerificacion, FuenteGeografica

logger = logging.getLogger(__name__)


class ErrorImportacion(Exception):
    pass


def user_agent():
    return getattr(settings, "GEO_USER_AGENT", "INOUT-backend/1.0 (contacto@inout.cl)")


def descargar(url, params=None, data=None, intentos=3, timeout=None):
    """GET/POST con reintentos y espera creciente. Devuelve bytes."""
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    timeout = timeout or getattr(settings, "GEO_HTTP_TIMEOUT", 60)
    cuerpo = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    ultimo = None
    for intento in range(intentos):
        try:
            solicitud = urllib.request.Request(url, data=cuerpo, headers={"User-Agent": user_agent()})
            with urllib.request.urlopen(solicitud, timeout=timeout) as respuesta:
                return respuesta.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            ultimo = error
            logger.warning("Descarga fallida (%s/%s) %s: %s", intento + 1, intentos, url[:120], error)
            time.sleep(2 ** intento)
    raise ErrorImportacion(f"No se pudo descargar {url[:200]}: {ultimo}")


def descargar_json(url, params=None, data=None):
    contenido = descargar(url, params=params, data=data)
    try:
        datos = json.loads(contenido)
    except ValueError as error:
        raise ErrorImportacion(f"Respuesta no es JSON: {contenido[:200]!r}") from error
    if isinstance(datos, dict) and datos.get("error"):
        raise ErrorImportacion(f"El servicio respondió con error: {datos['error']}")
    return datos


def leer_zip(contenido):
    try:
        return zipfile.ZipFile(io.BytesIO(contenido))
    except zipfile.BadZipFile as error:
        raise ErrorImportacion("El archivo descargado no es un ZIP válido") from error


def hash_contenido(contenido):
    if not isinstance(contenido, (bytes, bytearray)):
        contenido = json.dumps(contenido, sort_keys=True, ensure_ascii=False, default=str).encode()
    return hashlib.sha256(contenido).hexdigest()


def obtener_fuente(clave, **extra):
    existente = FuenteGeografica.objects.filter(clave=clave).first()
    if existente:
        return existente
    definicion = {**FUENTES.get(clave, {}), **extra}
    if not definicion:
        raise ErrorImportacion(f"Fuente desconocida: {clave}")
    fuente, _ = FuenteGeografica.objects.get_or_create(
        clave=clave,
        defaults={k: v for k, v in definicion.items() if k in {f.name for f in FuenteGeografica._meta.fields}},
    )
    return fuente


def _valor_registro(objeto, campo):
    valor = getattr(objeto, campo)
    return valor if not hasattr(valor, "isoformat") else valor.isoformat()


def aplicar_registros(modelo, fuente, registros, desactivar_faltantes=True, estado_nuevo=EstadoVerificacion.OFICIAL):
    """Inserta o actualiza registros (dicts con clave_externa). Debe llamarse dentro de una transacción."""
    ahora = timezone.now()
    existentes = {o.clave_externa: o for o in modelo.objects.filter(fuente=fuente)}
    vistos = set()
    resumen = {"creados": 0, "actualizados": 0, "sin_cambios": 0, "conflictos": 0, "desactualizados": 0}
    for registro in registros:
        clave = str(registro["clave_externa"])
        if clave in vistos:
            continue
        vistos.add(clave)
        objeto = existentes.get(clave)
        if objeto is None:
            modelo.objects.create(fuente=fuente, importado_en=ahora, estado_verificacion=estado_nuevo, **registro)
            resumen["creados"] += 1
            continue
        cambios, conflictos = [], {}
        for campo, valor in registro.items():
            if campo == "clave_externa" or _valor_registro(objeto, campo) == valor:
                continue
            if campo in objeto.campos_bloqueados:
                conflictos[campo] = valor
            else:
                setattr(objeto, campo, valor)
                cambios.append(campo)
        if conflictos:
            objeto.valores_fuente_pendientes = {**objeto.valores_fuente_pendientes, **conflictos}
            objeto.estado_verificacion = EstadoVerificacion.CONFLICTO
            resumen["conflictos"] += 1
        elif objeto.estado_verificacion == EstadoVerificacion.DESACTUALIZADO:
            objeto.estado_verificacion = estado_nuevo
        if hasattr(objeto, "activo"):
            objeto.activo = True
        objeto.importado_en = ahora
        objeto.save()
        resumen["actualizados" if cambios else "sin_cambios"] += 1
    if desactivar_faltantes:
        faltantes = [o for clave, o in existentes.items() if clave not in vistos]
        for objeto in faltantes:
            objeto.estado_verificacion = EstadoVerificacion.DESACTUALIZADO
            if hasattr(objeto, "activo"):
                objeto.activo = False
            objeto.save()
        resumen["desactualizados"] = len(faltantes)
    return resumen


class Importador:
    """Subclases implementan obtener() -> (contenido_para_hash, registros) y escribir(fuente, registros)."""

    clave = None
    minimo_registros = 1

    def __init__(self, url=None, contenido=None, **opciones):
        self.url = url
        self.contenido = contenido
        self.opciones = opciones

    def obtener(self, fuente):
        raise NotImplementedError

    def escribir(self, fuente, registros):
        raise NotImplementedError

    def ejecutar(self, forzar=False, usuario=None):
        fuente = obtener_fuente(self.clave)
        self.url = self.url or fuente.url
        fuente.estado_importacion = FuenteGeografica.EstadoImportacion.EN_CURSO
        fuente.save(update_fields=["estado_importacion"])
        try:
            contenido, registros = self.obtener(fuente)
            huella = hash_contenido(contenido)
            fuente.fecha_descarga = timezone.now()
            if huella == fuente.hash_archivo and not forzar:
                fuente.estado_importacion = FuenteGeografica.EstadoImportacion.SIN_CAMBIOS
                fuente.ultima_sincronizacion = timezone.now()
                fuente.ultimo_error = ""
                fuente.save()
                return {"fuente": fuente.clave, "estado": "sin_cambios", "registros": fuente.cantidad_registros}
            if len(registros) < self.minimo_registros:
                raise ErrorImportacion(f"La fuente entregó {len(registros)} registros (mínimo esperado {self.minimo_registros}).")
            with transaction.atomic():
                resumen = self.escribir(fuente, registros)
                fuente.hash_archivo = huella
                fuente.cantidad_registros = len(registros)
                fuente.estado_importacion = FuenteGeografica.EstadoImportacion.OK
                fuente.ultima_sincronizacion = timezone.now()
                fuente.ultimo_error = ""
                fuente.save()
                CambioGeografico.objects.create(
                    modelo="FuenteGeografica", objeto_id=fuente.id, accion=CambioGeografico.Accion.IMPORTACION,
                    despues={"registros": len(registros), **resumen}, usuario=usuario,
                    detalle=f"Importación de {fuente.nombre}",
                )
            return {"fuente": fuente.clave, "estado": "ok", "registros": len(registros), **resumen}
        except Exception as error:
            logger.exception("Importación fallida de %s", self.clave)
            FuenteGeografica.objects.filter(pk=fuente.pk).update(
                estado_importacion=FuenteGeografica.EstadoImportacion.ERROR, ultimo_error=str(error)[:2000],
            )
            raise ErrorImportacion(str(error)) from error

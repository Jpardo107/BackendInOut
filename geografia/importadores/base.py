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
import tempfile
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


def obtener_fuente(clave, **extra):
    existente = FuenteGeografica.objects.filter(clave=clave).first()
    if existente:
        return existente
    definicion = {**FUENTES.get(clave, {}), **extra}
    if not definicion:
        raise ErrorImportacion(f"Fuente desconocida: {clave}")
    campos = {f.name for f in FuenteGeografica._meta.fields}
    fuente, _ = FuenteGeografica.objects.get_or_create(
        clave=clave, defaults=ajustar_largos(FuenteGeografica, {k: v for k, v in definicion.items() if k in campos}),
    )
    return fuente


def _valor_registro(objeto, campo):
    valor = getattr(objeto, campo)
    return valor if not hasattr(valor, "isoformat") else valor.isoformat()


def ajustar_largos(modelo, datos):
    """Recorta textos al largo del campo: PostgreSQL rechaza lo que SQLite acepta y las fuentes cambian."""
    largos = {f.name: f.max_length for f in modelo._meta.fields if getattr(f, "max_length", None) and f.get_internal_type() in {"CharField", "SlugField", "URLField"}}
    return {k: (v[:largos[k]] if isinstance(v, str) and k in largos and len(v) > largos[k] else v) for k, v in datos.items()}


def _tiene_campo(modelo, nombre):
    return any(f.name == nombre for f in modelo._meta.fields)


def aplicar_registros(modelo, fuente, registros, desactivar_faltantes=True, estado_nuevo=EstadoVerificacion.OFICIAL):
    """Inserta o actualiza registros (dicts con clave_externa). Debe llamarse dentro de una transacción.

    Procesa de a un registro y solo mantiene en memoria las claves: las geometrías completas de una
    fuente nacional no caben en la instancia de 512 MB.
    """
    ahora = timezone.now()
    existentes = dict(modelo.objects.filter(fuente=fuente).values_list("clave_externa", "id"))
    vistos = set()
    resumen = {"creados": 0, "actualizados": 0, "sin_cambios": 0, "conflictos": 0, "desactualizados": 0}
    for registro in registros:
        registro = ajustar_largos(modelo, registro)
        clave = str(registro["clave_externa"])
        if clave in vistos:
            continue
        vistos.add(clave)
        pk = existentes.get(clave)
        if pk is None:
            modelo.objects.create(fuente=fuente, importado_en=ahora, estado_verificacion=estado_nuevo, **registro)
            resumen["creados"] += 1
            continue
        objeto = modelo.objects.get(pk=pk)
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
        faltantes = [pk for clave, pk in existentes.items() if clave not in vistos]
        campos = {"estado_verificacion": EstadoVerificacion.DESACTUALIZADO}
        if _tiene_campo(modelo, "activo"):
            campos["activo"] = False
        modelo.objects.filter(pk__in=faltantes).update(**campos)
        resumen["desactualizados"] = len(faltantes)
    return resumen


class Importador:
    """Subclases implementan:
    - obtener(fuente) -> (_, registros): registros puede ser un generador (se recomienda para fuentes grandes).
    - escribir(fuente, registros): recibe un iterable que se lee desde disco.
    - validar(total): opcional, para rechazar la importación antes de escribir.
    """

    clave = None
    minimo_registros = 1

    def __init__(self, url=None, contenido=None, **opciones):
        self.url = url
        self.contenido = contenido
        self.opciones = opciones

    def obtener(self, fuente):
        raise NotImplementedError

    def validar(self, total):
        if total < self.minimo_registros:
            raise ErrorImportacion(f"La fuente entregó {total} registros (mínimo esperado {self.minimo_registros}).")

    def escribir(self, fuente, registros):
        raise NotImplementedError

    def ejecutar(self, forzar=False, usuario=None):
        fuente = obtener_fuente(self.clave)
        self.url = self.url or fuente.url
        fuente.estado_importacion = FuenteGeografica.EstadoImportacion.EN_CURSO
        fuente.save(update_fields=["estado_importacion"])
        try:
            # 1) Descarga y normalización completas a un archivo temporal: nada se escribe todavía.
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as temporal:
                huella, total = hashlib.sha256(), 0
                _, registros = self.obtener(fuente)
                for registro in registros:
                    linea = json.dumps(registro, ensure_ascii=False, sort_keys=True, default=str)
                    huella.update(linea.encode())
                    temporal.write(linea + "\n")
                    total += 1
                self.validar(total)
                huella = huella.hexdigest()
                fuente.fecha_descarga = timezone.now()
                if huella == fuente.hash_archivo and not forzar:
                    fuente.estado_importacion = FuenteGeografica.EstadoImportacion.SIN_CAMBIOS
                    fuente.ultima_sincronizacion = timezone.now()
                    fuente.ultimo_error = ""
                    fuente.save()
                    return {"fuente": fuente.clave, "estado": "sin_cambios", "registros": fuente.cantidad_registros}
                # 2) Escritura transaccional leyendo desde disco, de a un registro.
                temporal.seek(0)
                with transaction.atomic():
                    resumen = self.escribir(fuente, (json.loads(linea) for linea in temporal))
                    fuente.hash_archivo = huella
                    fuente.cantidad_registros = total
                    fuente.estado_importacion = FuenteGeografica.EstadoImportacion.OK
                    fuente.ultima_sincronizacion = timezone.now()
                    fuente.ultimo_error = ""
                    fuente.save()
                    CambioGeografico.objects.create(
                        modelo="FuenteGeografica", objeto_id=fuente.id, accion=CambioGeografico.Accion.IMPORTACION,
                        despues={"registros": total, **resumen}, usuario=usuario, detalle=f"Importación de {fuente.nombre}",
                    )
            return {"fuente": fuente.clave, "estado": "ok", "registros": total, **resumen}
        except Exception as error:
            logger.exception("Importación fallida de %s", self.clave)
            FuenteGeografica.objects.filter(pk=fuente.pk).update(
                estado_importacion=FuenteGeografica.EstadoImportacion.ERROR, ultimo_error=str(error)[:2000],
            )
            raise ErrorImportacion(str(error)) from error

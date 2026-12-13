"""Lleva lo que se ingresa en la directiva al módulo de Georreferenciación.

- Teléfonos de cuadrante, unidad de Carabineros y servicios externos completan los registros del mapa
  que aún no tienen teléfono (nunca reemplazan un dato oficial).
- Si el cuadrante coincide con uno cargado, queda asignado a la instalación cuando esta aún no tiene uno.
- Lo que no calza con ningún registro del mapa (p. ej. un cuadrante que la fuente oficial aún no publica)
  queda como contacto de la ficha de la instalación, con origen «directiva», y se ve en el mapa.
"""
import logging
import re
from difflib import SequenceMatcher

from geografia import servicios as geo_servicios
from geografia.geo import normalizar, normalizar_unidad
from geografia.models import CambioGeografico, CuadrantePolicial, PerfilEmergenciaInstalacion, ServicioEmergencia

from .schema import solo_digitos

ORIGEN = "directiva"
FUENTE_TELEFONO = "Directiva de funcionamiento"
# Bloque 5 de la directiva → categorías del mapa.
CATEGORIAS_EXTERNA = {
    "salud": ("salud", "samu", "mutualidad"),
    "bomberos": ("bomberos",),
    "pdi": ("pdi",),
    "seguridad_municipal": ("seguridad_municipal",),
    "carabineros": ("carabineros",),
}
ETIQUETAS = {
    "cuadrante": "Cuadrante", "unidad_carabineros": "Unidad de Carabineros", "salud": "Salud",
    "bomberos": "Bomberos", "pdi": "PDI", "seguridad_municipal": "Seguridad municipal", "carabineros": "Carabineros",
}


def _telefono(valor):
    digitos = solo_digitos(valor)
    return digitos if len(digitos) == 9 else ""


def _numero_cuadrante(valor):
    encontrado = re.search(r"\d+", str(valor or ""))
    return str(int(encontrado.group())) if encontrado else ""


def _nombre_unidad(texto):
    # «7ma.», «7ª» y «7°» se comparan como «7».
    return re.sub(r"\b(\d+)\s*(?:MA|VA|TA|RA|DA|NA|ER|ERA|A|O)\b", r"\1", normalizar_unidad(texto))


def mismo_nombre(a, b):
    a, b = _nombre_unidad(a), _nombre_unidad(b)
    if not a or not b:
        return False
    return a in b or b in a or SequenceMatcher(None, a, b).ratio() >= 0.8


def _completar_telefono(objeto, telefono, usuario, detalle):
    """Escribe el teléfono solo si el registro no tiene uno. Devuelve True si lo agregó."""
    if not telefono or objeto.telefono:
        return False
    objeto.telefono = telefono
    objeto.campos_bloqueados = sorted(set(objeto.campos_bloqueados) | {"telefono"})
    objeto.atributos_originales = {**(objeto.atributos_originales or {}), "telefono_fuente": FUENTE_TELEFONO}
    objeto.save(update_fields=["telefono", "campos_bloqueados", "atributos_originales", "actualizado_en"])
    CambioGeografico.objects.create(
        modelo=objeto.__class__.__name__, objeto_id=objeto.pk, accion=CambioGeografico.Accion.EDICION,
        antes={"telefono": ""}, despues={"telefono": telefono}, usuario=usuario, detalle=detalle[:300],
    )
    return True


def _comunas(perfil, general, instalacion):
    return {normalizar(c) for c in (general.get("comuna"), perfil.comuna, instalacion.comuna) if c}


def _buscar_cuadrante(perfil, numero, comunas):
    if perfil.cuadrante and _numero_cuadrante(perfil.cuadrante.numero) == numero:
        return perfil.cuadrante
    candidatos = [c for c in perfil.cuadrantes_candidatos or [] if _numero_cuadrante(c.get("numero")) == numero]
    if len(candidatos) == 1:
        return CuadrantePolicial.objects.filter(pk=candidatos[0]["id"]).first()
    por_comuna = [c for c in CuadrantePolicial.objects.filter(numero__in=[numero, numero.zfill(2)])
                  if normalizar(c.comuna) in comunas]
    return por_comuna[0] if len(por_comuna) == 1 else None


def _numero(texto):
    encontrado = re.search(r"\d+", str(texto or ""))
    return int(encontrado.group()) if encontrado else None


def _misma_compania(servicio, nombre):
    """Bomberos: «21ª Compañía» de la directiva es «CB-21 · Cuerpo de Bomberos…» en el mapa."""
    return servicio.categoria == "bomberos" and _numero(nombre) is not None and _numero(servicio.nombre) == _numero(nombre)


def _servicio_del_perfil(perfil, categorias, nombre):
    ids = [s["servicio"] for s in perfil.servicios or []]
    if perfil.unidad_jurisdiccional_id:
        ids.append(perfil.unidad_jurisdiccional_id)
    if perfil.unidad_cercana_id:
        ids.append(perfil.unidad_cercana_id)
    candidatos = list(ServicioEmergencia.objects.filter(id__in=ids, categoria__in=categorias))
    for servicio in candidatos:
        if mismo_nombre(servicio.nombre, nombre):
            return servicio
    companias = [s for s in candidatos if _misma_compania(s, nombre)]
    return companias[0] if len(companias) == 1 else None


def sincronizar(directiva, usuario=None):
    """Devuelve un resumen {"telefonos": n, "contactos": n, "cuadrante": bool}."""
    datos = directiva.datos or {}
    general = datos.get("general") or {}
    externa = datos.get("externa") or {}
    instalacion = directiva.instalacion
    resumen = {"telefonos": 0, "contactos": 0, "cuadrante": False}
    hay_datos = any(general.get(k) for k in ("cuadrante", "unidad_carabineros", "calle")) or any(
        (externa.get(k) or {}).get("nombre") for k in CATEGORIAS_EXTERNA)
    perfil = PerfilEmergenciaInstalacion.objects.filter(instalacion=instalacion).select_related("cuadrante").first()
    if not perfil:
        if not hay_datos:
            return resumen
        perfil = PerfilEmergenciaInstalacion.objects.create(instalacion=instalacion, direccion=instalacion.direccion)

    contactos = []
    campos = {"contactos"}
    detalle = f"Desde la directiva de {instalacion.nombre}"

    # Dirección: solo mientras la instalación no esté ubicada en el mapa (la ubicación manda).
    if perfil.latitud is None and general.get("calle"):
        direccion = " ".join(str(general.get(k) or "").strip() for k in ("calle", "numero")).strip()
        if general.get("comuna"):
            direccion = f"{direccion}, {general['comuna']}"
        if direccion and direccion != perfil.direccion:
            perfil.direccion = direccion[:255]
            campos.add("direccion")
    if not perfil.comuna and general.get("comuna"):
        perfil.comuna = str(general["comuna"])[:120]
        campos.add("comuna")

    numero = _numero_cuadrante(general.get("cuadrante"))
    tel_cuadrante = _telefono(general.get("tel_cuadrante"))
    if numero:
        cuadrante = _buscar_cuadrante(perfil, numero, _comunas(perfil, general, instalacion))
        if cuadrante:
            if not perfil.cuadrante_id:
                perfil.cuadrante = cuadrante
                campos.add("cuadrante")
                if not perfil.unidad_jurisdiccional_id:
                    perfil.unidad_jurisdiccional = geo_servicios.unidad_jurisdiccional(cuadrante)
                    campos.add("unidad_jurisdiccional")
                resumen["cuadrante"] = True
            resumen["telefonos"] += _completar_telefono(cuadrante, tel_cuadrante, usuario, detalle)
        else:
            mapa = perfil.cuadrante.numero if perfil.cuadrante_id else None
            contactos.append({"tipo": "cuadrante", "etiqueta": f"Cuadrante {numero}",
                              "nombre": str(general.get("unidad_carabineros") or ""), "telefono": tel_cuadrante,
                              "nota": f"Distinto del cuadrante del mapa ({mapa}): revisar" if mapa
                              else "No figura en los datos oficiales cargados"})

    unidad = str(general.get("unidad_carabineros") or "").strip()
    tel_unidad = _telefono(general.get("tel_carabineros"))
    if unidad:
        servicio = _servicio_del_perfil(perfil, ("carabineros",), unidad)
        if servicio:
            resumen["telefonos"] += _completar_telefono(servicio, tel_unidad, usuario, detalle)
        elif tel_unidad:
            contactos.append({"tipo": "unidad_carabineros", "etiqueta": ETIQUETAS["unidad_carabineros"],
                              "nombre": unidad, "telefono": tel_unidad})

    for clave, categorias in CATEGORIAS_EXTERNA.items():
        fila = externa.get(clave) or {}
        nombre = str(fila.get("nombre") or "").strip()
        if not nombre:
            continue
        servicio = _servicio_del_perfil(perfil, categorias, nombre)
        telefono = _telefono(fila.get("telefono"))
        if servicio:
            resumen["telefonos"] += _completar_telefono(servicio, telefono, usuario, detalle)
        else:
            contactos.append({"tipo": clave, "etiqueta": ETIQUETAS[clave], "nombre": nombre,
                              "direccion": str(fila.get("direccion") or ""), "telefono": telefono,
                              "distancia_km": str(fila.get("distancia") or "")})

    for contacto in contactos:
        contacto["origen"] = ORIGEN
    otros = [c for c in perfil.contactos or [] if not (isinstance(c, dict) and c.get("origen") == ORIGEN)]
    nuevos = otros + contactos
    if nuevos != (perfil.contactos or []) or len(campos) > 1:
        perfil.contactos = nuevos
        perfil.actualizado_por = usuario if usuario and usuario.is_authenticated else perfil.actualizado_por
        perfil.save(update_fields=[*campos, "actualizado_por", "actualizado_en"])
    resumen["contactos"] = len(contactos)
    return resumen


def sincronizar_seguro(directiva, usuario=None):
    """La sincronización con el mapa nunca debe impedir guardar la directiva."""
    try:
        return sincronizar(directiva, usuario)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("No se pudo sincronizar la directiva %s con el mapa", directiva.pk)
        return None


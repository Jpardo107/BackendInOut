"""Regiones y comunas para los selectores de la directiva, y autocompletado desde la instalación."""
from geografia.constantes import REGIONES
from geografia.geo import normalizar
from geografia.models import AreaAdministrativa, PerfilEmergenciaInstalacion


def regiones_y_comunas():
    comunas = {}
    for codigo, nombre, region in (AreaAdministrativa.objects.filter(tipo="comuna")
                                   .values_list("codigo", "nombre", "region_codigo")):
        comunas.setdefault(region, []).append(nombre)
    return [{"codigo": codigo, "nombre": nombre, "comunas": sorted(comunas.get(codigo, []), key=normalizar)}
            for codigo, nombre in REGIONES.items()]


def _area_comuna(nombre):
    clave = normalizar(nombre)
    if not clave:
        return None
    for area in AreaAdministrativa.objects.filter(tipo="comuna", nombre__iexact=nombre.strip()):
        return area
    for area in AreaAdministrativa.objects.filter(tipo="comuna").only("nombre", "region_codigo"):
        if normalizar(area.nombre) == clave:
            return area
    return None


def autocompletar_territorio(directiva):
    """Completa región y comuna del bloque 1 con lo que ya se sabe de la instalación. True si cambió algo."""
    datos = dict(directiva.datos or {})
    general = dict(datos.get("general") or {})
    if general.get("region") and general.get("comuna"):
        return False
    perfil = PerfilEmergenciaInstalacion.objects.filter(instalacion=directiva.instalacion).first()
    region_codigo = perfil.region_codigo if perfil else ""
    nombre_comuna = general.get("comuna") or (perfil.comuna if perfil else "") or directiva.instalacion.comuna
    area = _area_comuna(str(nombre_comuna or ""))
    if area:
        nombre_comuna, region_codigo = area.nombre, area.region_codigo or region_codigo
    cambios = {}
    if not general.get("comuna") and nombre_comuna:
        cambios["comuna"] = str(nombre_comuna).strip()
    if not general.get("region") and REGIONES.get(region_codigo):
        cambios["region"] = REGIONES[region_codigo]
    if not cambios:
        return False
    datos["general"] = {**general, **cambios}
    directiva.datos = datos
    directiva.save(update_fields=["datos"])
    return True

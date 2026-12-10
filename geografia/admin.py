from django.contrib import admin

from .models import AreaAdministrativa, CambioGeografico, CuadrantePolicial, FuenteGeografica, PerfilEmergenciaInstalacion, ServicioEmergencia


@admin.register(FuenteGeografica)
class FuenteAdmin(admin.ModelAdmin):
    list_display = ("clave", "nombre", "estado_importacion", "cantidad_registros", "ultima_sincronizacion", "frecuencia_dias")


@admin.register(CuadrantePolicial)
class CuadranteAdmin(admin.ModelAdmin):
    list_display = ("numero", "comuna", "unidad", "anio", "estado_verificacion")
    list_filter = ("region_codigo", "estado_verificacion")
    search_fields = ("numero", "comuna", "unidad", "codigo_oficial")
    exclude = ("geometria", "geometria_simplificada")


@admin.register(ServicioEmergencia)
class ServicioAdmin(admin.ModelAdmin):
    list_display = ("nombre", "categoria", "subcategoria", "comuna", "telefono", "estado_verificacion", "activo")
    list_filter = ("categoria", "region_codigo", "estado_verificacion", "activo")
    search_fields = ("nombre", "direccion", "codigo_institucional")


admin.site.register(AreaAdministrativa)
admin.site.register(PerfilEmergenciaInstalacion)
admin.site.register(CambioGeografico)

from django.contrib import admin

from .models import ActividadDirectiva, AvisoEnviado, Directiva, DirectivaGuardia, ReglaAlerta


class GuardiaInline(admin.TabularInline):
    model = DirectivaGuardia
    extra = 0


@admin.register(Directiva)
class DirectivaAdmin(admin.ModelAdmin):
    list_display = ("instalacion", "supervisor", "fecha_vencimiento", "enviada_en", "actualizado_en")
    inlines = [GuardiaInline]


admin.site.register(ReglaAlerta)
admin.site.register(AvisoEnviado)
admin.site.register(ActividadDirectiva)

from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    ActividadView, AlertasView, AvisosView, InformeView, DirectivaGuardiaViewSet, DirectivaViewSet, ReglaAlertaViewSet, ResumenView,
    SchemaView, TerritorioView,
)

router = DefaultRouter()
router.register(r"fichas", DirectivaViewSet, basename="directiva")
router.register(r"guardias", DirectivaGuardiaViewSet, basename="directiva-guardia")
router.register(r"reglas", ReglaAlertaViewSet, basename="directiva-regla")

urlpatterns = [
    path("schema/", SchemaView.as_view(), name="directivas-schema"),
    path("alertas/", AlertasView.as_view(), name="directivas-alertas"),
    path("actividad/", ActividadView.as_view(), name="directivas-actividad"),
    path("avisos/", AvisosView.as_view(), name="directivas-avisos"),
    path("territorio/", TerritorioView.as_view(), name="directivas-territorio"),
    path("resumen/", ResumenView.as_view(), name="directivas-resumen"),
    path("informe/", InformeView.as_view(), name="directivas-informe"),
    path("", include(router.urls)),
]

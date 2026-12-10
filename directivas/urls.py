from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import ActividadView, AlertasView, AvisosView, DirectivaGuardiaViewSet, DirectivaViewSet, ReglaAlertaViewSet, SchemaView

router = DefaultRouter()
router.register(r"fichas", DirectivaViewSet, basename="directiva")
router.register(r"guardias", DirectivaGuardiaViewSet, basename="directiva-guardia")
router.register(r"reglas", ReglaAlertaViewSet, basename="directiva-regla")

urlpatterns = [
    path("schema/", SchemaView.as_view(), name="directivas-schema"),
    path("alertas/", AlertasView.as_view(), name="directivas-alertas"),
    path("actividad/", ActividadView.as_view(), name="directivas-actividad"),
    path("avisos/", AvisosView.as_view(), name="directivas-avisos"),
    path("", include(router.urls)),
]

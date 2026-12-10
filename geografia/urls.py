from django.urls import path

from . import views

urlpatterns = [
    path("config/", views.ConfigView.as_view(), name="geo-config"),
    path("areas/", views.AreasView.as_view(), name="geo-areas"),
    path("quadrants/", views.CuadrantesView.as_view(), name="geo-quadrants"),
    path("quadrants/locate/", views.UbicarCuadranteView.as_view(), name="geo-quadrants-locate"),
    path("quadrants/<int:pk>/", views.CuadranteDetalleView.as_view(), name="geo-quadrant"),
    path("emergency-services/", views.ServiciosView.as_view(), name="geo-services"),
    path("emergency-services/nearby/", views.CercanosView.as_view(), name="geo-services-nearby"),
    path("emergency-services/duplicates/", views.DuplicadosView.as_view(), name="geo-services-duplicates"),
    path("emergency-services/<int:pk>/", views.ServicioDetalleView.as_view(), name="geo-service"),
    path("geocode/", views.GeocodificarView.as_view(), name="geo-geocode"),
    path("route/", views.RutaView.as_view(), name="geo-route"),
    path("sources/", views.FuentesView.as_view(), name="geo-sources"),
    path("sources/<int:pk>/", views.FuentesView.as_view(), name="geo-source"),
    path("installations/", views.InstalacionesView.as_view(), name="geo-installations"),
    path("installations/<int:pk>/", views.InstalacionDetalleView.as_view(), name="geo-installation"),
    path("installations/<int:pk>/analyze/", views.AnalizarInstalacionView.as_view(), name="geo-installation-analyze"),
    path("installations/<int:pk>/routes/", views.RutasInstalacionView.as_view(), name="geo-installation-routes"),
    path("installations/<int:pk>/validate/", views.ValidarInstalacionView.as_view(), name="geo-installation-validate"),
    path("installations/<int:pk>/apply-directiva/", views.AplicarDirectivaView.as_view(), name="geo-installation-directiva"),
    path("reports/generate/", views.GenerarInformeView.as_view(), name="geo-report"),
    path("summary/", views.ResumenView.as_view(), name="geo-summary"),
    path("admin/import/", views.ImportarView.as_view(), name="geo-admin-import"),
    path("admin/synchronize/", views.SincronizarView.as_view(), name="geo-admin-sync"),
    path("admin/history/", views.HistorialView.as_view(), name="geo-admin-history"),
    path("admin/history/<int:pk>/restore/", views.RestaurarView.as_view(), name="geo-admin-restore"),
    path("admin/pending/", views.PendientesView.as_view(), name="geo-admin-pending"),
    path("admin/resolve-conflict/", views.ResolverConflictoView.as_view(), name="geo-admin-resolve"),
]

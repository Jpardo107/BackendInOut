from django.apps import AppConfig


class GeografiaConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "geografia"
    verbose_name = "Georreferenciación y servicios de emergencia"

    def ready(self):
        from . import senales  # noqa: F401

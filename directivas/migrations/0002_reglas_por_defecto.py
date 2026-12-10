from django.db import migrations

REGLAS = [
    {"documento": "os10", "dias": [60, 30, 15, 7], "canales": ["app", "correo"], "destinatarios": ["supervisor", "rrhh"]},
    {"documento": "antecedentes", "dias": [30, 15, 7], "canales": ["app", "correo"], "destinatarios": ["rrhh"]},
    {"documento": "cedula", "dias": [60, 15], "canales": ["app"], "destinatarios": ["rrhh"]},
    {"documento": "directiva", "dias": [90, 60, 30], "canales": ["correo"], "destinatarios": ["encargado", "gerencia"]},
    {"documento": "autorizacion_monitoreo", "dias": [60, 30], "canales": ["correo"], "destinatarios": ["prevencion"]},
]


def crear_reglas(apps, schema_editor):
    ReglaAlerta = apps.get_model("directivas", "ReglaAlerta")
    for regla in REGLAS:
        ReglaAlerta.objects.get_or_create(documento=regla["documento"], defaults=regla)


class Migration(migrations.Migration):
    dependencies = [("directivas", "0001_initial")]
    operations = [migrations.RunPython(crear_reglas, migrations.RunPython.noop)]

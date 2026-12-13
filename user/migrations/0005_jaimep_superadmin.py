"""JaimeP (supervisor) entra al admin web con permisos de superadmin, sin cambiar su cargo."""
from django.db import migrations


def dar_superadmin(apps, schema_editor):
    Usuario = apps.get_model("user", "Usuario")
    Usuario.objects.filter(username__iexact="JaimeP").update(is_staff=True, is_superuser=True)


class Migration(migrations.Migration):

    dependencies = [
        ("user", "0004_vincular_personas_instalaciones"),
    ]

    operations = [
        migrations.RunPython(dar_superadmin, migrations.RunPython.noop),
    ]

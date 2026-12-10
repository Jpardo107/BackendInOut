from django.core.management.base import BaseCommand, CommandError

from geografia.constantes import FUENTES
from geografia.importadores.base import ErrorImportacion
from geografia.importadores.oficiales import COPIA_CARABINEROS_CL, guardar_copia_carabineros_cl


class Command(BaseCommand):
    help = ("Descarga las unidades vigentes de carabineros.cl y actualiza la copia del repositorio. "
            "Ejecutar desde un equipo en Chile (el sitio rechaza servidores extranjeros) y commitear el archivo.")

    def handle(self, *args, **opciones):
        try:
            datos = guardar_copia_carabineros_cl(FUENTES["carabineros-unidades"]["url"])
        except ErrorImportacion as error:
            raise CommandError(str(error))
        total = sum(len(v) for v in datos["regiones"].values())
        telefonos = sum(1 for v in datos["regiones"].values() for u in v if u.get("phone"))
        self.stdout.write(self.style.SUCCESS(f"{total} unidades ({telefonos} con teléfono) guardadas en {COPIA_CARABINEROS_CL}"))

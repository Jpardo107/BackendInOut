from django.core.management.base import BaseCommand, CommandError

from geografia.importadores.base import ErrorImportacion
from geografia.importadores.oficiales import IMPORTADORES
from geografia.importadores.osm import ComplementariaOSM
from geografia.servicios import completar_comunas


class Command(BaseCommand):
    help = "Importa fuentes geográficas oficiales. Ej: geo_importar carabineros-cuadrantes bomberos-catastro-2025 | geo_importar --todas"

    def add_arguments(self, parser):
        parser.add_argument("fuentes", nargs="*", help=f"Claves: {', '.join(IMPORTADORES)}, osm-complementaria")
        parser.add_argument("--todas", action="store_true", help="Todas las fuentes oficiales (no incluye OSM)")
        parser.add_argument("--forzar", action="store_true", help="Reimportar aunque el archivo no haya cambiado")
        parser.add_argument("--region", default="13", help="Región CUT para OSM (por defecto 13)")

    def handle(self, *args, **opciones):
        claves = list(IMPORTADORES) if opciones["todas"] else opciones["fuentes"]
        if not claves:
            raise CommandError("Indica fuentes o --todas.")
        fallidas = 0
        for clave in claves:
            self.stdout.write(f"→ {clave}…")
            try:
                if clave == "osm-complementaria":
                    resultado = ComplementariaOSM(region_codigo=opciones["region"]).ejecutar(forzar=True)
                elif clave in IMPORTADORES:
                    resultado = IMPORTADORES[clave]().ejecutar(forzar=opciones["forzar"])
                else:
                    raise CommandError(f"Fuente desconocida: {clave}")
                self.stdout.write(self.style.SUCCESS(f"  {resultado}"))
            except ErrorImportacion as error:
                fallidas += 1
                self.stdout.write(self.style.ERROR(f"  Error (se conserva la versión anterior): {error}"))
        self.stdout.write(f"Comunas asignadas por ubicación: {completar_comunas()}")
        if fallidas:
            raise CommandError(f"{fallidas} fuente(s) fallaron.")

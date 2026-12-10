from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from geografia.importadores.archivos import ArchivoCuadrantes, ArchivoServicios, slug_archivo
from geografia.importadores.base import ErrorImportacion
from geografia.servicios import completar_comunas


class Command(BaseCommand):
    help = ("Carga un archivo (CSV, XLSX, GeoJSON, KML, GPKG o SHP en ZIP). "
            "Ej: geo_importar_archivo samu.xlsx --categoria samu --nombre 'Bases SAMU RM' --institucion 'SAMU Metropolitano'")

    def add_arguments(self, parser):
        parser.add_argument("archivo")
        parser.add_argument("--tipo", choices=["servicios", "cuadrantes"], default="servicios")
        parser.add_argument("--categoria", help="carabineros, pdi, bomberos, salud, samu, seguridad_municipal, mutualidad")
        parser.add_argument("--nombre", required=True, help="Nombre de la fuente")
        parser.add_argument("--institucion", default="")
        parser.add_argument("--oficial", action="store_true", help="Marca los registros como importados de fuente oficial")
        parser.add_argument("--vigencia", default="", help="Vigencia acreditada (solo cuadrantes)")

    def handle(self, *args, **o):
        ruta = Path(o["archivo"])
        if not ruta.is_file():
            raise CommandError(f"No existe {ruta}")
        contenido = ruta.read_bytes()
        try:
            if o["tipo"] == "cuadrantes":
                importador = ArchivoCuadrantes(ruta.name, contenido, f"archivo-cuadrantes-{slug_archivo(o['nombre'])}", o["nombre"], vigencia=o["vigencia"])
            else:
                if not o["categoria"]:
                    raise CommandError("--categoria es obligatoria para servicios")
                importador = ArchivoServicios(ruta.name, contenido, o["categoria"], f"archivo-{o['categoria']}-{slug_archivo(o['nombre'])}",
                                              o["nombre"], o["institucion"], oficial=o["oficial"], institucion_defecto=o["institucion"])
            self.stdout.write(self.style.SUCCESS(str(importador.ejecutar(forzar=True))))
            completar_comunas()
        except ErrorImportacion as error:
            raise CommandError(str(error))

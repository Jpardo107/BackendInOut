from django.core.management.base import BaseCommand

from geografia.sincronizacion import fuentes_vencidas, sincronizar


class Command(BaseCommand):
    help = "Sincroniza las fuentes oficiales cuya frecuencia venció (para el Cron Job; por defecto mensual)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opciones):
        vencidas = fuentes_vencidas()
        if opciones["dry_run"]:
            self.stdout.write(f"Fuentes por sincronizar: {vencidas or 'ninguna'}")
            return
        resultado = sincronizar(vencidas)
        for r in resultado["resultados"]:
            estilo = self.style.ERROR if r.get("estado") == "error" else self.style.SUCCESS
            self.stdout.write(estilo(str(r)))
        self.stdout.write(f"{len(resultado['ejecutadas'])} fuente(s) procesadas.")

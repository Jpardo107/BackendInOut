from django.core.management.base import BaseCommand

from directivas.alertas import enviar_avisos


class Command(BaseCommand):
    help = "Envía los avisos de vencimiento de documentos según las reglas de alerta de directivas."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Muestra los avisos sin enviarlos ni registrarlos.")

    def handle(self, *args, **options):
        enviados = enviar_avisos(dry_run=options["dry_run"])
        for aviso in enviados:
            self.stdout.write(f"- {aviso['mensaje']} → {', '.join(aviso['correos']) or 'solo app'}")
        self.stdout.write(self.style.SUCCESS(f"{len(enviados)} aviso(s) {'por enviar' if options['dry_run'] else 'enviados'}."))

from django.conf import settings
from django.db import models

from .schema import DOCUMENTOS


class Directiva(models.Model):
    """Levantamiento de la Directiva de Funcionamiento de una instalación."""

    instalacion = models.OneToOneField(
        "instalacion.Instalacion", on_delete=models.CASCADE, related_name="directiva_funcionamiento"
    )
    # Respuestas por bloque, con las keys de schema.BLOQUES: {"general": {...}, "externa": {...}, "vulnerabilidades": [...]}
    datos = models.JSONField(default=dict, blank=True)
    supervisor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="directivas"
    )
    supervisor_telefono = models.CharField(max_length=30, blank=True)
    supervisor_correo = models.EmailField(blank=True)
    funciones = models.TextField(blank=True)
    fecha_levantamiento = models.DateField(null=True, blank=True)
    fecha_vencimiento = models.DateField(null=True, blank=True, help_text="Vencimiento de la directiva aprobada")
    autorizacion_monitoreo_vencimiento = models.DateField(null=True, blank=True)
    # Keys "bloque.campo" ya copiadas al portal SPD.
    copiados = models.JSONField(default=list, blank=True)
    enviada_en = models.DateTimeField(null=True, blank=True)
    renovaciones = models.JSONField(default=dict, blank=True)
    # Comentarios tipo Excel: {"general.calle": "texto", "guardia.12.rut": "texto"}.
    notas = models.JSONField(default=dict, blank=True)
    comentario = models.TextField(blank=True, help_text="Comentario general de la instalación")
    # Directiva aprobada en papel antes de la Ley 21.659 y aún vigente.
    ley_anterior = models.BooleanField(default=False)
    ley_anterior_vencimiento = models.DateField(null=True, blank=True)
    chalecos_anticorte = models.BooleanField(null=True, blank=True, help_text="None = no informado")
    chalecos_series = models.JSONField(default=list, blank=True, help_text="N° de serie de cada chaleco anticorte")
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)
    actualizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ("instalacion__nombre",)

    def __str__(self):
        return f"Directiva {self.instalacion}"


def protocolo_upload_key(directiva_id, nombre):
    import uuid
    return f"directivas/directiva_{directiva_id}/protocolos/{uuid.uuid4().hex}.pdf"


class ProtocoloDirectiva(models.Model):
    """PDF que se adjuntan en el portal SPD: protocolos (punto 8) y directorio de comunicaciones."""

    TIPO_PROTOCOLO = "protocolo"
    TIPO_DIRECTORIO = "directorio"
    TIPOS = ((TIPO_PROTOCOLO, "Protocolo"), (TIPO_DIRECTORIO, "Directorio de comunicaciones ante la SPD"))

    directiva = models.ForeignKey(Directiva, on_delete=models.CASCADE, related_name="protocolos")
    tipo = models.CharField(max_length=20, choices=TIPOS, default=TIPO_PROTOCOLO)
    nombre = models.CharField(max_length=200)
    storage_key = models.CharField(max_length=300)
    tamano = models.PositiveIntegerField(default=0)
    subido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("creado_en", "id")

    def __str__(self):
        return self.nombre


class DirectivaGuardia(models.Model):
    directiva = models.ForeignKey(Directiva, on_delete=models.CASCADE, related_name="guardias")
    rut = models.CharField(max_length=14, blank=True)
    nombres = models.CharField(max_length=150, blank=True)
    apellidos = models.CharField(max_length=150, blank=True)
    telefono = models.CharField(max_length=20, blank=True)
    turno = models.CharField(max_length=60, blank=True)
    os10_resolucion = models.CharField(max_length=60, blank=True)
    os10_fecha = models.DateField(null=True, blank=True)
    os10_autoridad = models.CharField(max_length=60, blank=True)
    os10_vencimiento = models.DateField(null=True, blank=True)
    tipo_contratacion = models.CharField(max_length=30, blank=True)
    cedula_vencimiento = models.DateField(null=True, blank=True)
    antecedentes_emision = models.DateField(null=True, blank=True)
    cedula_foto = models.URLField(max_length=500, blank=True)
    os10_foto = models.URLField(max_length=500, blank=True)
    antecedentes_foto = models.URLField(max_length=500, blank=True)
    # {"os10": "2026-12-09T10:00:00"}: cuándo se pidió la renovación de cada documento.
    renovaciones = models.JSONField(default=dict, blank=True)
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("apellidos", "nombres", "id")

    @property
    def nombre_completo(self):
        return f"{self.nombres} {self.apellidos}".strip()

    def __str__(self):
        return self.nombre_completo or self.rut


class ReglaAlerta(models.Model):
    documento = models.CharField(max_length=40, choices=list(DOCUMENTOS.items()), unique=True)
    dias = models.JSONField(default=list, help_text="Días antes del vencimiento en que se avisa")
    canales = models.JSONField(default=list)
    destinatarios = models.JSONField(default=list)
    correos_extra = models.TextField(blank=True)
    activa = models.BooleanField(default=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("id",)

    def __str__(self):
        return self.get_documento_display()


class AvisoEnviado(models.Model):
    documento = models.CharField(max_length=40)
    referencia = models.CharField(max_length=60, help_text="guardia:<id> o directiva:<id>")
    fecha_vencimiento = models.DateField()
    umbral = models.IntegerField(help_text="Días del umbral que disparó el aviso; 0 = vencido")
    mensaje = models.TextField()
    destinatarios = models.TextField(blank=True)
    canales = models.JSONField(default=list)
    enviado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-enviado_en",)
        constraints = [
            models.UniqueConstraint(fields=["referencia", "documento", "fecha_vencimiento", "umbral"],
                                    name="aviso_directiva_unico"),
        ]


class ActividadDirectiva(models.Model):
    directiva = models.ForeignKey(Directiva, on_delete=models.CASCADE, null=True, blank=True, related_name="actividad")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    texto = models.CharField(max_length=300)
    creado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-creado_en",)

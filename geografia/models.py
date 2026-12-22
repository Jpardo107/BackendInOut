"""Información geográfica importada desde fuentes oficiales.

Las geometrías se guardan como GeoJSON (JSONField) con su caja envolvente en columnas indexadas:
la base de producción es PostgreSQL sin PostGIS, así que el filtro espacial grueso se hace por bbox en
SQL y el cálculo exacto (punto en polígono, distancias) con Shapely en el backend.
"""
from django.conf import settings
from django.db import models


class EstadoVerificacion(models.TextChoices):
    VERIFICADO = "verificado", "Verificado"
    OFICIAL = "oficial", "Importado desde fuente oficial"
    PENDIENTE = "pendiente", "Pendiente de verificación"
    DESACTUALIZADO = "desactualizado", "Desactualizado"
    CONFLICTO = "conflicto", "En conflicto"


class FuenteGeografica(models.Model):
    """Una fuente de datos (servicio ArcGIS, shapefile oficial, carga manual, OpenStreetMap…)."""

    class Tipo(models.TextChoices):
        ARCGIS = "arcgis", "Servicio ArcGIS REST"
        SHAPEFILE = "shapefile", "Shapefile descargable"
        ARCHIVO = "archivo", "Archivo cargado (CSV, Excel, GeoJSON, KML, SHP)"
        OSM = "osm", "OpenStreetMap (complementaria)"
        MANUAL = "manual", "Ingreso manual"

    class EstadoImportacion(models.TextChoices):
        NUNCA = "nunca", "Sin importar"
        OK = "ok", "Importada"
        SIN_CAMBIOS = "sin_cambios", "Sin cambios"
        ERROR = "error", "Error"
        EN_CURSO = "en_curso", "En curso"

    clave = models.SlugField(max_length=60, unique=True)
    nombre = models.CharField(max_length=200)
    institucion = models.CharField(max_length=200)
    url = models.URLField(max_length=500, blank=True)
    url_ficha = models.URLField(max_length=500, blank=True)
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    oficial = models.BooleanField(default=True)
    fecha_publicacion = models.CharField(max_length=200, blank=True, help_text="Fecha o año informado por la fuente")
    fecha_descarga = models.DateTimeField(null=True, blank=True)
    ultima_sincronizacion = models.DateTimeField(null=True, blank=True)
    version = models.CharField(max_length=100, blank=True)
    hash_archivo = models.CharField(max_length=64, blank=True)
    cantidad_registros = models.PositiveIntegerField(default=0)
    licencia = models.CharField(max_length=200, blank=True)
    estado_importacion = models.CharField(max_length=20, choices=EstadoImportacion.choices, default=EstadoImportacion.NUNCA)
    ultimo_error = models.TextField(blank=True)
    frecuencia_dias = models.PositiveIntegerField(default=30, help_text="Cada cuántos días se sincroniza (0 = solo manual)")
    observaciones = models.TextField(blank=True)

    class Meta:
        ordering = ("nombre",)

    def __str__(self):
        return self.nombre


class AreaAdministrativa(models.Model):
    class Tipo(models.TextChoices):
        REGION = "region", "Región"
        COMUNA = "comuna", "Comuna"

    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    codigo = models.CharField(max_length=10, help_text="Código CUT")
    nombre = models.CharField(max_length=120)
    region_codigo = models.CharField(max_length=4, blank=True)
    region_nombre = models.CharField(max_length=120, blank=True)
    geometria = models.JSONField()
    geometria_simplificada = models.JSONField()
    min_lon = models.FloatField(db_index=True)
    min_lat = models.FloatField(db_index=True)
    max_lon = models.FloatField(db_index=True)
    max_lat = models.FloatField(db_index=True)
    fuente = models.ForeignKey(FuenteGeografica, on_delete=models.PROTECT, related_name="areas")
    atributos_originales = models.JSONField(default=dict, blank=True)
    importado_en = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("tipo", "nombre")
        constraints = [models.UniqueConstraint(fields=["tipo", "codigo"], name="area_tipo_codigo_unica")]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.nombre}"


class RegistroImportado(models.Model):
    """Campos comunes de los registros que vienen de una fuente y pueden corregirse a mano."""

    fuente = models.ForeignKey(FuenteGeografica, on_delete=models.PROTECT)
    clave_externa = models.CharField(max_length=120, help_text="Identificador del registro en la fuente")
    estado_verificacion = models.CharField(max_length=20, choices=EstadoVerificacion.choices, default=EstadoVerificacion.OFICIAL)
    # Campos corregidos a mano: una nueva importación no los sobrescribe.
    campos_bloqueados = models.JSONField(default=list, blank=True)
    # Valores que trajo la fuente y difieren de una corrección manual (para resolver conflictos).
    valores_fuente_pendientes = models.JSONField(default=dict, blank=True)
    atributos_originales = models.JSONField(default=dict, blank=True)
    importado_en = models.DateTimeField(null=True, blank=True)
    verificado_en = models.DateTimeField(null=True, blank=True)
    verificado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    observaciones = models.TextField(blank=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class CuadrantePolicial(RegistroImportado):
    fuente = models.ForeignKey(FuenteGeografica, on_delete=models.PROTECT, related_name="cuadrantes")
    codigo_oficial = models.CharField(max_length=30, blank=True, db_index=True)
    numero = models.CharField(max_length=20, db_index=True)
    region_codigo = models.CharField(max_length=4, blank=True, db_index=True)
    region = models.CharField(max_length=120, blank=True)
    comuna_codigo = models.CharField(max_length=10, blank=True, db_index=True)
    comuna = models.CharField(max_length=120, blank=True, db_index=True)
    unidad = models.CharField(max_length=160, blank=True)
    unidad_codigo = models.CharField(max_length=30, blank=True)
    destacamento = models.CharField(max_length=160, blank=True)
    prefectura = models.CharField(max_length=160, blank=True)
    zona = models.CharField(max_length=160, blank=True)
    descripcion = models.TextField(blank=True)
    tipo = models.CharField(max_length=60, blank=True)
    estado = models.CharField(max_length=30, blank=True)
    anio = models.CharField(max_length=10, blank=True, help_text="Año informado por la fuente (CUA_ANO)")
    superficie_km2 = models.FloatField(null=True, blank=True)
    telefono = models.CharField(max_length=40, blank=True, help_text="Teléfono institucional del cuadrante")
    vigencia = models.CharField(max_length=200, blank=True, help_text="Vigencia acreditada de la delimitación, si se conoce")
    geometria = models.JSONField()
    geometria_simplificada = models.JSONField()
    min_lon = models.FloatField(db_index=True)
    min_lat = models.FloatField(db_index=True)
    max_lon = models.FloatField(db_index=True)
    max_lat = models.FloatField(db_index=True)
    centro_lat = models.FloatField()
    centro_lon = models.FloatField()

    class Meta:
        ordering = ("comuna", "numero")
        constraints = [models.UniqueConstraint(fields=["fuente", "clave_externa"], name="cuadrante_fuente_clave_unica")]
        indexes = [models.Index(fields=["min_lon", "max_lon", "min_lat", "max_lat"], name="cuadrante_bbox_idx")]

    def __str__(self):
        return f"Cuadrante {self.numero} · {self.comuna}"


class ServicioEmergencia(RegistroImportado):
    class Categoria(models.TextChoices):
        CARABINEROS = "carabineros", "Carabineros"
        PDI = "pdi", "PDI"
        BOMBEROS = "bomberos", "Bomberos"
        SALUD = "salud", "Salud"
        SAMU = "samu", "SAMU"
        SEGURIDAD_MUNICIPAL = "seguridad_municipal", "Seguridad municipal"
        MUTUALIDAD = "mutualidad", "Mutualidad"

    fuente = models.ForeignKey(FuenteGeografica, on_delete=models.PROTECT, related_name="servicios")
    nombre = models.CharField(max_length=255)
    institucion = models.CharField(max_length=160)
    categoria = models.CharField(max_length=30, choices=Categoria.choices, db_index=True)
    subcategoria = models.CharField(max_length=60, blank=True, db_index=True)
    region_codigo = models.CharField(max_length=4, blank=True, db_index=True)
    region = models.CharField(max_length=120, blank=True)
    comuna = models.CharField(max_length=120, blank=True, db_index=True)
    direccion = models.CharField(max_length=255, blank=True)
    latitud = models.FloatField(db_index=True)
    longitud = models.FloatField(db_index=True)
    telefono = models.CharField(max_length=80, blank=True, help_text="Vacío = pendiente de verificación")
    telefono_emergencia = models.CharField(max_length=10, blank=True)
    horario = models.CharField(max_length=200, blank=True)
    # Mutualidad: si atiende 24 h y su horario semanal {"lun_vie": "08:00-20:00", "sab": "", "dom": ""} (vacío = cerrado).
    atiende_24h = models.BooleanField(null=True, blank=True)
    horario_semanal = models.JSONField(default=dict, blank=True)
    atencion_urgencia = models.BooleanField(null=True, blank=True, help_text="Solo verdadero si la fuente lo acredita")
    sitio_web = models.URLField(max_length=300, blank=True)
    codigo_institucional = models.CharField(max_length=60, blank=True, db_index=True)
    estado_operativo = models.CharField(max_length=120, blank=True)
    activo = models.BooleanField(default=True, help_text="Falso si dejó de venir en la fuente")

    class Meta:
        ordering = ("categoria", "nombre")
        constraints = [models.UniqueConstraint(fields=["fuente", "clave_externa"], name="servicio_fuente_clave_unica")]
        indexes = [models.Index(fields=["categoria", "latitud", "longitud"], name="servicio_cat_pos_idx")]

    def __str__(self):
        return self.nombre


class PerfilEmergenciaInstalacion(models.Model):
    """Ficha territorial y de servicios de emergencia de una instalación de INOUT."""

    instalacion = models.OneToOneField("instalacion.Instalacion", on_delete=models.CASCADE, related_name="perfil_emergencia")
    direccion = models.CharField(max_length=255, blank=True)
    latitud = models.FloatField(null=True, blank=True)
    longitud = models.FloatField(null=True, blank=True)
    coordenadas_verificadas = models.BooleanField(default=False)
    region_codigo = models.CharField(max_length=4, blank=True)
    comuna = models.CharField(max_length=120, blank=True)
    cuadrante = models.ForeignKey(CuadrantePolicial, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # Cuadrantes que contienen el punto o lo tocan (límite): se valida a mano si hay más de uno.
    cuadrantes_candidatos = models.JSONField(default=list, blank=True)
    sin_cobertura_cuadrante = models.BooleanField(default=False)
    unidad_jurisdiccional = models.ForeignKey(ServicioEmergencia, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    unidad_cercana = models.ForeignKey(ServicioEmergencia, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # [{"servicio": id, "categoria": "...", "distancia_km": 1.2, "ruta_km": 1.6, "ruta_min": 4.1, "incluir": true}]
    servicios = models.JSONField(default=list, blank=True)
    contactos = models.JSONField(default=list, blank=True)
    mutualidad = models.ForeignKey(ServicioEmergencia, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    observaciones = models.TextField(blank=True)
    generado_en = models.DateTimeField(null=True, blank=True)
    validado_en = models.DateTimeField(null=True, blank=True)
    validado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    actualizado_en = models.DateTimeField(auto_now=True)
    actualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    def __str__(self):
        return f"Perfil de emergencia · {self.instalacion}"


class CambioGeografico(models.Model):
    """Auditoría de cambios manuales e importaciones; permite restaurar versiones anteriores."""

    class Accion(models.TextChoices):
        EDICION = "edicion", "Edición manual"
        IMPORTACION = "importacion", "Importación"
        VALIDACION = "validacion", "Validación"
        RESTAURACION = "restauracion", "Restauración"
        CREACION = "creacion", "Creación"

    modelo = models.CharField(max_length=60)
    objeto_id = models.PositiveBigIntegerField(null=True, blank=True)
    accion = models.CharField(max_length=20, choices=Accion.choices)
    antes = models.JSONField(default=dict, blank=True)
    despues = models.JSONField(default=dict, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    detalle = models.CharField(max_length=300, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-fecha",)
        indexes = [models.Index(fields=["modelo", "objeto_id"])]


class ConsultaExterna(models.Model):
    """Caché persistente de geocodificación y rutas para no repetir consultas a proveedores externos."""

    tipo = models.CharField(max_length=20)
    clave = models.CharField(max_length=64)
    respuesta = models.JSONField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tipo", "clave"], name="consulta_externa_unica")]

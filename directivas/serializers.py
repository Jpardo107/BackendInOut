from rest_framework import serializers

from .models import ActividadDirectiva, AvisoEnviado, Directiva, DirectivaGuardia, ProtocoloDirectiva, ReglaAlerta
from .schema import CANALES, DESTINATARIOS, calcular_progreso, chalecos_spd, validar


class DirectivaGuardiaSerializer(serializers.ModelSerializer):
    nombre_completo = serializers.CharField(read_only=True)

    class Meta:
        model = DirectivaGuardia
        exclude = ("creado_en",)
        read_only_fields = ("renovaciones", "actualizado_en")


class ProtocoloSerializer(serializers.ModelSerializer):
    subido_por_nombre = serializers.SerializerMethodField()

    class Meta:
        model = ProtocoloDirectiva
        fields = ("id", "tipo", "nombre", "tamano", "subido_por_nombre", "creado_en")

    def get_subido_por_nombre(self, obj):
        return f"{obj.subido_por.nombres} {obj.subido_por.apellidos}".strip() if obj.subido_por else ""


class DirectivaSerializer(serializers.ModelSerializer):
    instalacion_detalle = serializers.SerializerMethodField()
    supervisor_detalle = serializers.SerializerMethodField()
    guardias = DirectivaGuardiaSerializer(many=True, read_only=True)
    protocolos = ProtocoloSerializer(many=True, read_only=True)
    progreso = serializers.SerializerMethodField()
    validacion = serializers.SerializerMethodField()
    chalecos_spd = serializers.SerializerMethodField()

    class Meta:
        model = Directiva
        fields = (
            "id", "instalacion", "instalacion_detalle", "datos", "supervisor", "supervisor_detalle",
            "supervisor_telefono", "supervisor_correo", "funciones", "fecha_levantamiento", "fecha_vencimiento",
            "autorizacion_monitoreo_vencimiento", "copiados", "enviada_en", "renovaciones", "notas", "comentario",
            "ley_anterior", "ley_anterior_vencimiento", "chalecos_anticorte", "chalecos_series", "chalecos_spd",
            "guardias", "protocolos", "progreso", "validacion", "actualizado_en",
        )
        # Las notas se fusionan campo a campo en la vista (PATCH {"notas": {"general.calle": "texto"}}).
        read_only_fields = ("instalacion", "copiados", "enviada_en", "renovaciones", "notas", "actualizado_en")

    def validate_chalecos_series(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("Envía una lista de números de serie.")
        series = []
        for serie in value:
            serie = str(serie or "").strip()[:60]
            if serie and serie.upper() not in {s.upper() for s in series}:
                series.append(serie)
        return series

    def validate(self, attrs):
        actual = lambda campo: attrs.get(campo, getattr(self.instance, campo, None))  # noqa: E731
        if actual("ley_anterior"):
            if not actual("ley_anterior_vencimiento"):
                raise serializers.ValidationError({"ley_anterior_vencimiento": "Indica la fecha de vencimiento de la directiva."})
            if actual("chalecos_anticorte") and not actual("chalecos_series"):
                raise serializers.ValidationError({"chalecos_series": "Ingresa al menos un número de serie de chaleco."})
        if "chalecos_anticorte" in attrs and not attrs["chalecos_anticorte"]:
            attrs["chalecos_series"] = []
        return attrs

    def get_instalacion_detalle(self, obj):
        inst = obj.instalacion
        return {"id": inst.id, "nombre": inst.nombre, "direccion": inst.direccion,
                "comuna": inst.comuna, "zona": inst.zona}

    def get_supervisor_detalle(self, obj):
        sup = obj.supervisor
        if not sup:
            return None
        return {"id": sup.id, "nombre": f"{sup.nombres} {sup.apellidos}".strip(),
                "rut": sup.rut, "email": sup.email}

    def get_progreso(self, obj):
        return calcular_progreso(obj.datos, obj.guardias.all())

    def get_chalecos_spd(self, obj):
        return chalecos_spd(obj.datos)

    def get_validacion(self, obj):
        return validar(obj.datos, obj.guardias.all())


class ReglaAlertaSerializer(serializers.ModelSerializer):
    documento_label = serializers.CharField(source="get_documento_display", read_only=True)

    class Meta:
        model = ReglaAlerta
        fields = ("id", "documento", "documento_label", "dias", "canales", "destinatarios",
                  "correos_extra", "activa", "actualizado_en")

    def validate_dias(self, value):
        try:
            dias = sorted({int(d) for d in value}, reverse=True)
        except (TypeError, ValueError):
            raise serializers.ValidationError("Los días deben ser números enteros.")
        if not dias or any(d <= 0 or d > 365 for d in dias):
            raise serializers.ValidationError("Indica al menos un plazo entre 1 y 365 días.")
        return dias

    def validate_canales(self, value):
        if set(value) - set(CANALES):
            raise serializers.ValidationError("Canal desconocido.")
        return value

    def validate_destinatarios(self, value):
        if set(value) - set(DESTINATARIOS):
            raise serializers.ValidationError("Destinatario desconocido.")
        return value


class ActividadSerializer(serializers.ModelSerializer):
    instalacion = serializers.CharField(source="directiva.instalacion.nombre", default="", read_only=True)

    class Meta:
        model = ActividadDirectiva
        fields = ("id", "directiva", "instalacion", "texto", "creado_en")


class AvisoEnviadoSerializer(serializers.ModelSerializer):
    class Meta:
        model = AvisoEnviado
        fields = ("id", "documento", "referencia", "fecha_vencimiento", "umbral", "mensaje",
                  "destinatarios", "canales", "enviado_en")

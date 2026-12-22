"""Estructura de la Directiva de Funcionamiento (planilla «Levantamiento por recinto»).

Es la única definición de bloques y campos: la app de supervisión y el admin la leen
desde /api/directivas/schema/ y el avance, la validación y el Excel salen de aquí.
"""
import re
from datetime import date, datetime

# Vigencia que se asume para el certificado de antecedentes desde su emisión.
VIGENCIA_ANTECEDENTES_DIAS = 60

FUNCIONES_SUPERVISOR = (
    "- Supervisar y fiscalizar al personal de seguridad en las instalaciones asignadas.\n"
    "- Controlar asistencia, dotaciones, relevos, presentación personal y equipamiento.\n"
    "- Verificar el cumplimiento de las consignas, procedimientos y Directivas de Funcionamiento.\n"
    "- Fiscalizar los controles de acceso, rondas preventivas y registros de novedades.\n"
    "- Detectar vulnerabilidades y proponer medidas preventivas y correctivas de seguridad.\n"
    "- Coordinar la respuesta ante emergencias, incidentes y contingencias operacionales.\n"
    "- Instruir y capacitar al personal en procedimientos y protocolos de seguridad.\n"
    "- Elaborar informes de supervisión, novedades e incidentes de seguridad.\n"
    "- Mantener coordinación permanente con clientes, Operaciones y Central de Monitoreo.\n"
    "- Supervisar el funcionamiento de los sistemas tecnológicos y electrónicos de seguridad."
)


def _campo(key, label, ejemplo="", formato="texto", obligatorio=True, depende_de=None):
    return {"key": key, "label": label, "ejemplo": ejemplo, "formato": formato,
            "obligatorio": obligatorio, "depende_de": depende_de}


BLOQUES = [
    {
        "key": "general", "numero": 1, "titulo": "Información general", "tipo": "campos",
        "responsable": "Supervisor",
        "campos": [
            _campo("fecha_inicio", "Fecha de inicio del servicio", "01-03-2027", "fecha"),
            _campo("receptor", "Persona natural o entidad receptora del servicio", "Razón social del cliente"),
            _campo("rut_receptor", "RUN o RUT receptor del servicio", "12.345.678-9", "rut"),
            _campo("naturaleza", "Naturaleza del lugar", "Bodega, condominio, centro de salud, colegio…"),
            _campo("rep_legal", "Nombre representante legal entidad receptora", "Nombre y apellidos"),
            _campo("rut_rep_legal", "RUN representante legal entidad receptora", "12.345.678-9", "rut"),
            _campo("tel_rep_legal", "N° de teléfono representante legal del recinto", "9 1234 5678", "telefono"),
            _campo("region", "Región", "Metropolitana de Santiago", "region"),
            _campo("comuna", "Comuna", "Estación Central", "comuna"),
            _campo("tel_principal", "Teléfono principal del recinto", "2 2345 6789", "telefono"),
            _campo("tel_porteria", "Teléfono portería del recinto", "9 dígitos", "telefono"),
            _campo("calle", "Calle", "Av. Ejemplo"),
            _campo("numero", "Número", "1234"),
            _campo("oficina", "Oficina", "Si no aplica, escribir «—»", obligatorio=False),
            _campo("unidad_carabineros", "Unidad de Carabineros del sector", "Ej: 21ª Comisaría Estación Central"),
            _campo("tel_carabineros", "Teléfono unidad de Carabineros", "9 dígitos", "telefono"),
            _campo("cuadrante", "Cuadrante N°", "Número del cuadrante"),
            _campo("tel_cuadrante", "Teléfono cuadrante", "9 dígitos", "telefono"),
        ],
    },
    {
        "key": "lugar", "numero": 2, "titulo": "Descripción del lugar", "tipo": "campos",
        "responsable": "Supervisor",
        "campos": [
            _campo("superficie_terreno", "Superficie total del terreno (m²)", "4200", "numero"),
            _campo("superficie_construida", "Superficie construida (m²)", "3100", "numero"),
            _campo("pisos", "Cantidad de pisos / niveles", "2", "numero"),
            _campo("accesos_peatonales", "Cantidad de accesos peatonales", "3", "numero"),
            _campo("accesos_vehiculares", "Cantidad de accesos vehiculares", "1", "numero"),
            _campo("acceso_principal", "Ubicación acceso principal", "Ej: fachada poniente, portón 1"),
            _campo("generador", "Recinto cuenta con generador eléctrico", "Sí / No", "sino"),
            _campo("red_humeda", "Recinto cuenta con red húmeda", "Sí / No", "sino"),
            _campo("red_seca", "Recinto cuenta con red seca", "Sí / No", "sino"),
            _campo("red_inerte", "Recinto cuenta con red inerte", "Sí / No", "sino"),
            _campo("combustibles", "Recinto almacena combustibles", "Sí / No", "sino"),
        ],
    },
    {
        "key": "servicio", "numero": 3, "titulo": "Servicio y dotación", "tipo": "campos",
        "responsable": "Supervisor",
        "campos": [
            _campo("guardias_turno", "Cantidad de guardias por turno y horarios",
                   "Ej: Turno día 2 guardias 08:00-20:00; turno noche 2 guardias 20:00-08:00", "textarea"),
            _campo("puestos", "Cantidad y ubicación de puestos de servicio por turno",
                   "Ej: Día: portería principal, ronda perimetral; Noche: portería, ronda", "textarea"),
            _campo("elementos_defensivos", "Elementos defensivos y de protección",
                   "Ej: Bastón retráctil, linterna, chaleco, radio…", "textarea"),
            _campo("uniforme", "Cantidad de prendas de uniforme y frecuencia de renovación",
                   "Ej: 2 pantalones, 3 camisas, 1 parka; renovación anual", "textarea"),
        ],
    },
    {
        "key": "personal", "numero": 4, "titulo": "Personal", "tipo": "personal",
        "responsable": "Supervisor / RR.HH.",
    },
    {
        "key": "externa", "numero": 5, "titulo": "Información externa", "tipo": "externa",
        "responsable": "Supervisor",
        "servicios": [
            {"key": "salud", "label": "Hospital o servicio de salud"},
            {"key": "bomberos", "label": "Bomberos"},
            {"key": "pdi", "label": "Policía de Investigaciones (PDI)"},
            {"key": "seguridad_municipal", "label": "Seguridad Municipal"},
            {"key": "carabineros", "label": "Carabineros de Chile"},
        ],
        "columnas": [
            {"key": "nombre", "label": "Nombre (Bomberos: N° de compañía)", "formato": "texto"},
            {"key": "direccion", "label": "Dirección", "formato": "texto"},
            {"key": "distancia", "label": "Distancia (km)", "formato": "numero"},
            {"key": "telefono", "label": "Teléfono (9 dígitos)", "formato": "telefono"},
        ],
    },
    {
        "key": "vulnerabilidades", "numero": 6, "titulo": "Vulnerabilidades", "tipo": "vulnerabilidades",
        "responsable": "Supervisor",
        "ejemplo": {
            "vulnerabilidad": "Muro perimetral poniente de baja altura, colinda con sitio eriazo.",
            "medida": "Concertina en el tramo y ronda cada 2 horas con registro en bitácora.",
        },
    },
    {
        "key": "sistemas", "numero": 7, "titulo": "Comunicaciones, alarmas y CCTV", "tipo": "campos",
        "responsable": "Supervisor",
        "campos": [
            _campo("radio", "Sistema de radiocomunicaciones del servicio en el recinto",
                   "Equipos, cantidad, canal, base, cobertura…", "textarea"),
            _campo("alarmas", "Sistema de alarmas robo / asalto / incendio",
                   "Tipo de central, zonas, sensores, botones de pánico…", "textarea"),
            _campo("alarmas_externalizado", "¿Monitoreo de alarmas externalizado?",
                   "Si es Sí, Prevención pide la autorización de la empresa", "sino"),
            _campo("alarmas_empresa", "Empresa de monitoreo de alarmas", "Nombre de la empresa",
                   depende_de="alarmas_externalizado"),
            _campo("cctv", "Sistema de videovigilancia",
                   "N° de cámaras, grabador, días de respaldo, quién monitorea…", "textarea"),
            _campo("cctv_externalizado", "¿Monitoreo de videovigilancia externalizado?", "Sí / No", "sino"),
            _campo("cctv_empresa", "Empresa de monitoreo de videovigilancia", "Nombre de la empresa",
                   depende_de="cctv_externalizado"),
        ],
    },
]

BLOQUES_POR_KEY = {bloque["key"]: bloque for bloque in BLOQUES}

# Campos del guardia que deben estar completos para contar en el avance del bloque Personal.
CAMPOS_GUARDIA = [
    ("rut", "Cédula de identidad"),
    ("nombres", "Nombres"),
    ("apellidos", "Apellidos"),
    ("telefono", "Fono contacto"),
    ("os10_resolucion", "N° resolución OS10"),
    ("os10_fecha", "Fecha acreditación"),
    ("os10_autoridad", "Autoridad"),
    ("os10_vencimiento", "Vencimiento OS10"),
    ("tipo_contratacion", "Tipo de contratación"),
]

DOCUMENTOS = {
    "os10": "Credencial OS10",
    "cedula": "Cédula de identidad",
    "antecedentes": "Certificado de antecedentes",
    "directiva": "Directiva de funcionamiento",
    "autorizacion_monitoreo": "Autorización empresa de monitoreo",
}

DESTINATARIOS = {
    "supervisor": "Supervisor de la instalación",
    "rrhh": "RR.HH.",
    "prevencion": "Prevención de riesgos",
    "encargado": "Encargado de directivas",
    "gerencia": "Gerencia (solo vencidos)",
}

CANALES = {"app": "Notificación en la app", "correo": "Correo electrónico", "whatsapp": "WhatsApp"}


# ---------------------------------------------------------------- validación

def _vacio(valor):
    return valor is None or str(valor).strip() == ""


def es_si(valor):
    return str(valor or "").strip().lower() in {"si", "sí", "s", "yes", "true"}


def solo_digitos(valor):
    return re.sub(r"\D", "", str(valor or ""))


def rut_valido(valor):
    limpio = re.sub(r"[^0-9kK]", "", str(valor or "")).upper()
    if len(limpio) < 2 or not limpio[:-1].isdigit():
        return False
    cuerpo, dv = limpio[:-1], limpio[-1]
    suma, factor = 0, 2
    for digito in reversed(cuerpo):
        suma += int(digito) * factor
        factor = 2 if factor == 7 else factor + 1
    esperado = 11 - (suma % 11)
    esperado = "0" if esperado == 11 else "K" if esperado == 10 else str(esperado)
    return dv == esperado


def parse_fecha(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    texto = str(valor or "").strip()
    for formato in ("%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    return None


def error_formato(formato, valor):
    """Devuelve el motivo por el que el portal rechazaría el valor, o None."""
    if _vacio(valor):
        return None
    if formato == "telefono" and len(solo_digitos(valor)) != 9:
        return "Debe tener 9 dígitos"
    if formato == "rut" and not rut_valido(valor):
        return "RUT inválido"
    if formato == "fecha" and not parse_fecha(valor):
        return "Fecha inválida (dd-mm-aaaa)"
    if formato == "numero":
        try:
            float(str(valor).replace(",", "."))
        except ValueError:
            return "Debe ser un número"
    if formato == "sino" and str(valor).strip().lower() not in {"si", "sí", "no"}:
        return "Responder Sí o No"
    return None


def campo_aplica(campo, datos_bloque):
    return not campo.get("depende_de") or es_si(datos_bloque.get(campo["depende_de"]))


def guardia_completo(guardia):
    return all(not _vacio(getattr(guardia, key)) for key, _ in CAMPOS_GUARDIA)


# ---------------------------------------------------------------- avance

def progreso_bloque(bloque, datos, guardias):
    """(completados, total) del bloque, con el mismo criterio que la hoja Resumen."""
    tipo = bloque["tipo"]
    if tipo == "campos":
        datos_bloque = datos.get(bloque["key"]) or {}
        campos = [c for c in bloque["campos"] if c["obligatorio"] and campo_aplica(c, datos_bloque)]
        hechos = sum(1 for c in campos if not _vacio(datos_bloque.get(c["key"])))
        return hechos, len(campos)
    if tipo == "personal":
        return sum(1 for g in guardias if guardia_completo(g)), len(guardias)
    if tipo == "externa":
        datos_bloque = datos.get("externa") or {}
        total = len(bloque["servicios"]) * len(bloque["columnas"])
        hechos = sum(
            1 for s in bloque["servicios"] for c in bloque["columnas"]
            if not _vacio((datos_bloque.get(s["key"]) or {}).get(c["key"]))
        )
        return hechos, total
    if tipo == "vulnerabilidades":
        filas = [f for f in (datos.get("vulnerabilidades") or []) if not _vacio(f.get("vulnerabilidad"))]
        return sum(1 for f in filas if not _vacio(f.get("medida"))), len(filas)
    return 0, 0


# N° de serie de chaleco anticorte en el formato de la SPD: 7 dígitos, guion y 3 dígitos (ej. 2177645-242).
SERIE_CHALECO_RE = re.compile(r"(?<![\d-])(\d{7})\s*[-‐‑–—]\s*(\d{3})(?![\d-])")


def chalecos_spd(datos):
    """Series de chalecos anticorte escritas en el punto 3 «Elementos defensivos y de protección»."""
    texto = str(((datos or {}).get("servicio") or {}).get("elementos_defensivos") or "")
    vistas = []
    for numero, sufijo in SERIE_CHALECO_RE.findall(texto):
        serie = f"{numero}-{sufijo}"
        if serie not in vistas:
            vistas.append(serie)
    return vistas


# Se completan solos desde la instalación: por sí solos no cuentan como avance.
AUTOCOMPLETADOS = ("region", "comuna")


def calcular_progreso(datos, guardias):
    guardias = list(guardias)
    conteos = [progreso_bloque(bloque, datos, guardias) for bloque in BLOQUES]
    general = datos.get("general") or {}
    auto = sum(1 for k in AUTOCOMPLETADOS if not _vacio(general.get(k)))
    if auto and sum(h for h, _ in conteos) == auto:
        # Solo región y comuna (autocompletadas): la directiva sigue sin iniciar.
        conteos = [(0 if bloque["key"] == "general" else h, t) for bloque, (h, t) in zip(BLOQUES, conteos)]
    bloques = []
    for bloque, (hechos, total) in zip(BLOQUES, conteos):
        avance = min(1, hechos / total) if total else 0
        bloques.append({"key": bloque["key"], "numero": bloque["numero"], "titulo": bloque["titulo"],
                        "completados": hechos, "total": total, "avance": round(avance * 100)})
    total = round(sum(b["avance"] for b in bloques) / len(bloques))
    return {"bloques": bloques, "total": total}


def validar(datos, guardias):
    """Lista de problemas que el portal SPD rechazaría o que faltan por confirmar."""
    problemas = []
    for bloque in BLOQUES:
        if bloque["tipo"] == "campos":
            datos_bloque = datos.get(bloque["key"]) or {}
            for campo in bloque["campos"]:
                motivo = error_formato(campo["formato"], datos_bloque.get(campo["key"]))
                if motivo:
                    problemas.append({"bloque": bloque["key"], "campo": campo["key"],
                                      "label": campo["label"], "mensaje": motivo})
        elif bloque["tipo"] == "externa":
            datos_bloque = datos.get("externa") or {}
            for servicio in bloque["servicios"]:
                fila = datos_bloque.get(servicio["key"]) or {}
                for columna in bloque["columnas"]:
                    motivo = error_formato(columna["formato"], fila.get(columna["key"]))
                    if motivo:
                        problemas.append({"bloque": "externa", "campo": f"{servicio['key']}.{columna['key']}",
                                          "label": f"{servicio['label']} · {columna['label']}", "mensaje": motivo})
    for guardia in guardias:
        nombre = f"{guardia.nombres} {guardia.apellidos}".strip() or guardia.rut or "Guardia"
        if guardia.rut and not rut_valido(guardia.rut):
            problemas.append({"bloque": "personal", "campo": f"guardia.{guardia.id}.rut",
                              "label": nombre, "mensaje": "RUT inválido"})
        if guardia.telefono and len(solo_digitos(guardia.telefono)) != 9:
            problemas.append({"bloque": "personal", "campo": f"guardia.{guardia.id}.telefono",
                              "label": nombre, "mensaje": "Teléfono debe tener 9 dígitos"})
    return problemas


def schema_publico():
    return {
        "bloques": BLOQUES,
        "campos_guardia": [{"key": k, "label": l} for k, l in CAMPOS_GUARDIA],
        "documentos": DOCUMENTOS,
        "destinatarios": DESTINATARIOS,
        "canales": CANALES,
        "vigencia_antecedentes_dias": VIGENCIA_ANTECEDENTES_DIAS,
        "funciones_supervisor": FUNCIONES_SUPERVISOR,
    }

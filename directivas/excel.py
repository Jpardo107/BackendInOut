"""Importa y exporta la planilla «Levantamiento por recinto» (mismo formato que usan los supervisores)."""
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import DirectivaGuardia
from .schema import BLOQUES_POR_KEY, CAMPOS_GUARDIA, FUNCIONES_SUPERVISOR, parse_fecha

# Hoja de la planilla y primera fila de respuestas de cada bloque de campos.
HOJAS_CAMPOS = {"general": ("B1_General", 4), "lugar": ("B2_Lugar", 4),
                "servicio": ("B3_Servicio", 4), "sistemas": ("B7_Sistemas", 4)}
COLUMNAS_PERSONAL = ["rut", "nombres", "apellidos", "telefono", "os10_resolucion", "os10_fecha",
                     "os10_autoridad", "os10_vencimiento", "tipo_contratacion"]
FECHAS_GUARDIA = {"os10_fecha", "os10_vencimiento"}


def _texto(valor):
    if valor is None:
        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%d-%m-%Y")
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    return str(valor).strip()


def _normalizar(campo, valor):
    texto = _texto(valor)
    if campo["formato"] == "fecha":
        fecha = parse_fecha(valor if isinstance(valor, (date, datetime)) else texto)
        return fecha.strftime("%d-%m-%Y") if fecha else texto
    return texto


def importar(directiva, archivo):
    """Carga la planilla en la directiva. Devuelve un resumen de lo importado."""
    libro = load_workbook(archivo, data_only=True)
    hojas = set(libro.sheetnames)
    datos = dict(directiva.datos or {})
    resumen = {"campos": 0, "guardias": 0, "vulnerabilidades": 0}

    for bloque_key, (hoja, fila_inicial) in HOJAS_CAMPOS.items():
        if hoja not in hojas:
            continue
        ws = libro[hoja]
        bloque = dict(datos.get(bloque_key) or {})
        for i, campo in enumerate(BLOQUES_POR_KEY[bloque_key]["campos"]):
            valor = _normalizar(campo, ws.cell(row=fila_inicial + i, column=3).value)
            if valor:
                bloque[campo["key"]] = valor
                resumen["campos"] += 1
        datos[bloque_key] = bloque

    if "B5_Externa" in hojas:
        ws = libro["B5_Externa"]
        externa = dict(datos.get("externa") or {})
        for i, servicio in enumerate(BLOQUES_POR_KEY["externa"]["servicios"]):
            fila = {col["key"]: _texto(ws.cell(row=4 + i, column=2 + j).value)
                    for j, col in enumerate(BLOQUES_POR_KEY["externa"]["columnas"])}
            if any(fila.values()):
                externa[servicio["key"]] = {**fila, "estado": "confirmado"}
                resumen["campos"] += sum(1 for v in fila.values() if v)
        datos["externa"] = externa

    if "B6_Vulnerab" in hojas:
        ws = libro["B6_Vulnerab"]
        filas = []
        for row in ws.iter_rows(min_row=4, values_only=True):
            numero, vulnerabilidad, medida = (list(row) + [None] * 3)[:3]
            if str(numero or "").strip().lower().startswith("ej") or not _texto(vulnerabilidad):
                continue
            filas.append({"vulnerabilidad": _texto(vulnerabilidad), "medida": _texto(medida)})
        if filas:
            datos["vulnerabilidades"] = filas
            resumen["vulnerabilidades"] = len(filas)

    if "Resumen" in hojas:
        ws = libro["Resumen"]
        fecha = parse_fecha(ws["B4"].value)
        if fecha:
            directiva.fecha_levantamiento = fecha
        if _texto(ws["B7"].value):
            directiva.supervisor_telefono = _texto(ws["B7"].value)
        if "@" in _texto(ws["B8"].value):
            directiva.supervisor_correo = _texto(ws["B8"].value)[:254]
        if _texto(ws["B9"].value):
            directiva.funciones = _texto(ws["B9"].value)

    directiva.datos = datos
    directiva.save()

    if "B4_Personal" in hojas:
        ws = libro["B4_Personal"]
        for row in ws.iter_rows(min_row=3, values_only=True):
            valores = dict(zip(COLUMNAS_PERSONAL, list(row) + [None] * len(COLUMNAS_PERSONAL)))
            if not _texto(valores["rut"]):
                continue
            campos = {}
            for key, valor in valores.items():
                campos[key] = parse_fecha(valor) if key in FECHAS_GUARDIA else _texto(valor)
            DirectivaGuardia.objects.update_or_create(directiva=directiva, rut=campos.pop("rut"), defaults=campos)
            resumen["guardias"] += 1
    return resumen


# ---------------------------------------------------------------- exportación

TITULO = Font(bold=True, size=14)
CABECERA = Font(bold=True, color="FFFFFF")
FONDO_CABECERA = PatternFill("solid", fgColor="1F5F5B")
AJUSTE = Alignment(wrap_text=True, vertical="top")


def _cabecera(ws, fila, valores):
    for col, valor in enumerate(valores, start=1):
        celda = ws.cell(row=fila, column=col, value=valor)
        celda.font = CABECERA
        celda.fill = FONDO_CABECERA


def _anchos(ws, anchos):
    for i, ancho in enumerate(anchos, start=1):
        ws.column_dimensions[get_column_letter(i)].width = ancho


def exportar(directiva):
    libro = Workbook()
    ws = libro.active
    ws.title = "Resumen"
    sup = directiva.supervisor
    ws["A1"] = "Directiva de Funcionamiento · Levantamiento por recinto"
    ws["A1"].font = TITULO
    filas_resumen = [
        ("Recinto", directiva.instalacion.nombre),
        ("Fecha de levantamiento", directiva.fecha_levantamiento.strftime("%d-%m-%Y") if directiva.fecha_levantamiento else ""),
        ("Nombre completo de supervisor", f"{sup.nombres} {sup.apellidos}" if sup else ""),
        ("RUT", sup.rut if sup else ""),
        ("Teléfono", directiva.supervisor_telefono),
        ("Correo", directiva.supervisor_correo or (sup.email if sup else "")),
        ("Funciones y responsabilidades", directiva.funciones or FUNCIONES_SUPERVISOR),
    ]
    for i, (label, valor) in enumerate(filas_resumen, start=3):
        ws.cell(row=i, column=1, value=label).font = Font(bold=True)
        ws.cell(row=i, column=2, value=valor).alignment = AJUSTE
    _anchos(ws, [34, 90])

    for bloque_key, (hoja, fila_inicial) in HOJAS_CAMPOS.items():
        bloque = BLOQUES_POR_KEY[bloque_key]
        ws = libro.create_sheet(hoja)
        ws["A1"] = f"Bloque {bloque['numero']} · {bloque['titulo']}"
        ws["A1"].font = TITULO
        _cabecera(ws, 3, ["N°", "Campo del portal", "Respuesta", "Formato / ejemplo", "Obligatorio"])
        respuestas = directiva.datos.get(bloque_key) or {}
        for i, campo in enumerate(bloque["campos"]):
            obligatorio = "Si aplica" if campo["depende_de"] else "Sí" if campo["obligatorio"] else "No"
            for col, valor in enumerate([i + 1, campo["label"], respuestas.get(campo["key"], ""),
                                         campo["ejemplo"], obligatorio], start=1):
                ws.cell(row=fila_inicial + i, column=col, value=valor).alignment = AJUSTE
        _anchos(ws, [5, 48, 60, 40, 12])

    ws = libro.create_sheet("B4_Personal")
    _cabecera(ws, 1, [label.upper() for _, label in CAMPOS_GUARDIA])
    for fila, guardia in enumerate(directiva.guardias.all(), start=3):
        for col, key in enumerate(COLUMNAS_PERSONAL, start=1):
            valor = getattr(guardia, key)
            ws.cell(row=fila, column=col, value=valor.strftime("%d-%m-%Y") if isinstance(valor, date) else valor)
    _anchos(ws, [14, 20, 22, 14, 14, 12, 14, 12, 14])

    ws = libro.create_sheet("B5_Externa")
    ws["A1"] = "Bloque 5 · Servicios de utilidad pública cercanos"
    ws["A1"].font = TITULO
    externa_schema = BLOQUES_POR_KEY["externa"]
    _cabecera(ws, 3, ["Servicio"] + [c["label"] for c in externa_schema["columnas"]])
    externa = directiva.datos.get("externa") or {}
    for i, servicio in enumerate(externa_schema["servicios"]):
        ws.cell(row=4 + i, column=1, value=servicio["label"])
        for j, columna in enumerate(externa_schema["columnas"]):
            ws.cell(row=4 + i, column=2 + j, value=(externa.get(servicio["key"]) or {}).get(columna["key"], ""))
    _anchos(ws, [32, 36, 36, 14, 16])

    ws = libro.create_sheet("B6_Vulnerab")
    ws["A1"] = "Bloque 6 · Vulnerabilidades y medidas de seguridad"
    ws["A1"].font = TITULO
    _cabecera(ws, 3, ["N°", "Vulnerabilidad", "Medidas de seguridad para neutralizar o mitigar"])
    for i, fila in enumerate(directiva.datos.get("vulnerabilidades") or [], start=1):
        for col, valor in enumerate([i, fila.get("vulnerabilidad", ""), fila.get("medida", "")], start=1):
            ws.cell(row=4 + i, column=col, value=valor).alignment = AJUSTE
    _anchos(ws, [5, 60, 70])

    orden = ["Resumen", "B1_General", "B2_Lugar", "B3_Servicio", "B4_Personal", "B5_Externa", "B6_Vulnerab", "B7_Sistemas"]
    libro._sheets.sort(key=lambda hoja: orden.index(hoja.title))
    salida = BytesIO()
    libro.save(salida)
    return salida.getvalue()

"""PDF de respaldo con toda la información de la directiva de una instalación."""
import io
from datetime import date, datetime
from xml.sax.saxutils import escape

from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .informe import (
    ANCHO, AZUL, AZUL_OSC, CELESTE, LOGO, ST, TINTA3, P, barra, cab, tabla,
)
from .schema import BLOQUES, CAMPOS_GUARDIA, FUNCIONES_SUPERVISOR, calcular_progreso, campo_aplica

SIN_DATO = '<font color="#A7AEBB">Sin dato</font>'


def _t(valor, vacio=SIN_DATO):
    if valor in (None, "", []):
        return vacio
    if isinstance(valor, datetime):
        valor = timezone.localtime(valor).strftime("%d-%m-%Y %H:%M") if timezone.is_aware(valor) else valor.strftime("%d-%m-%Y")
    elif isinstance(valor, date):
        valor = valor.strftime("%d-%m-%Y")
    return escape(str(valor)).replace("\n", "<br/>")


def _c(valor, estilo="cell", vacio=SIN_DATO):
    return P(_t(valor, vacio), estilo)


def _nota(notas, clave):
    texto = notas.get(clave)
    return f'<br/><font size="6.8" color="#B26B00">Nota: {escape(str(texto))}</font>' if texto else ""


TITULO = ST["h2"].clone("rh2", keepWithNext=1, spaceBefore=4 * mm)
NOTA_TITULO = ST["small"].clone("rnt", keepWithNext=1, spaceAfter=1.5 * mm)


def _titulo(numero, texto, nota=""):
    """Título de sección; queda pegado a lo que sigue para no quedar solo al pie de página."""
    titulo = Paragraph(f"{numero}. {escape(texto)}" if numero else escape(texto), TITULO)
    if not nota:
        titulo.style = TITULO.clone("rh2b", spaceAfter=1.5 * mm)
        return [titulo]
    return [titulo, Paragraph(escape(nota), NOTA_TITULO)]


def _ficha(filas, ancho_etq=52 * mm):
    """Tabla de dos columnas etiqueta / valor."""
    return tabla([[P(f"<b>{escape(e)}</b>", "cell"), v if not isinstance(v, str) else P(v, "cell")] for e, v in filas],
                 [ancho_etq, ANCHO - ancho_etq], cabecera=False)


def _estado(directiva, progreso):
    if directiva.enviada_en:
        return f"Enviada a la SPD el {_t(directiva.enviada_en.date())}"
    if progreso["total"] >= 100:
        return "Lista para enviar"
    return "Sin iniciar" if progreso["total"] == 0 else "En levantamiento"


def generar(directiva, usuario=None):
    inst = directiva.instalacion
    guardias = list(directiva.guardias.all())
    datos = directiva.datos or {}
    notas = directiva.notas or {}
    progreso = calcular_progreso(datos, guardias)
    avance = {b["key"]: b for b in progreso["bloques"]}
    ahora = timezone.localtime()
    generado_por = f"{getattr(usuario, 'nombres', '')} {getattr(usuario, 'apellidos', '')}".strip() if usuario else ""
    h = []

    # ---------------------------------------------------------------- encabezado
    logo = Image(str(LOGO), width=34 * mm, height=34 * mm * 428 / 1662) if LOGO.exists() else P("<b>INOUT</b>")
    t = Table([[logo, P(f'<para alignment="right"><font size="7.5" color="#8A93A6">RESPALDO DE DIRECTIVA · CONFIDENCIAL</font><br/>'
                        f'<font size="9"><b>Generado el {ahora.strftime("%d-%m-%Y %H:%M")}</b></font></para>')]],
              colWidths=[ANCHO / 2, ANCHO / 2])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    h += [t, Spacer(1, 4 * mm)]
    hero = Table([[[Paragraph("DIRECTIVA DE FUNCIONAMIENTO · LEY N° 21.659", ST["kicker"].clone("rk", textColor=colors.HexColor("#9FC4FF"))), Spacer(1, 1 * mm),
                    Paragraph(escape(inst.nombre), ST["h1"].clone("hn", textColor=colors.white)),
                    Spacer(1, 1 * mm),
                    Paragraph(escape(", ".join(x for x in [inst.direccion, inst.comuna] if x)),
                              ST["p"].clone("hd", textColor=colors.HexColor("#D6E2FF")))]]], colWidths=[ANCHO])
    hero.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), AZUL_OSC), ("ROUNDEDCORNERS", [3 * mm] * 4),
                              ("LEFTPADDING", (0, 0), (-1, -1), 6 * mm), ("TOPPADDING", (0, 0), (-1, -1), 5 * mm),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 5 * mm)]))
    h += [hero, Spacer(1, 3 * mm)]

    resumen = [
        ("Estado", _t(_estado(directiva, progreso))),
        ("Avance del levantamiento", barra(progreso["total"], ancho=50 * mm)),
        ("Fecha de levantamiento", _t(directiva.fecha_levantamiento)),
        ("Vencimiento directiva aprobada", _t(directiva.fecha_vencimiento)),
        ("Vencimiento autorización monitoreo", _t(directiva.autorizacion_monitoreo_vencimiento)),
        ("Última actualización", _t(directiva.actualizado_en)),
    ]
    if directiva.ley_anterior:
        resumen.append(("Directiva ley anterior (papel)", f"Vigente hasta el {_t(directiva.ley_anterior_vencimiento)}"))
    if directiva.chalecos_anticorte is not None:
        series = ", ".join(directiva.chalecos_series or [])
        resumen.append(("Chalecos anticorte", _t(f"Sí · {len(directiva.chalecos_series or [])} chaleco(s): {series}"
                                                 if directiva.chalecos_anticorte else "No")))
    if directiva.comentario:
        resumen.append(("Comentario general", _t(directiva.comentario)))
    h.append(_ficha(resumen))

    # ---------------------------------------------------------------- supervisor
    sup = directiva.supervisor
    h += _titulo("", "Supervisor encargado")
    h.append(_ficha([
        ("Nombre completo", _t(f"{sup.nombres} {sup.apellidos}".strip() if sup else "")),
        ("RUT", _t(getattr(sup, "rut", "") if sup else "")),
        ("Teléfono", _t(directiva.supervisor_telefono)),
        ("Correo", _t(directiva.supervisor_correo or (getattr(sup, "email", "") if sup else ""))),
        ("Funciones y responsabilidades", _t(directiva.funciones or FUNCIONES_SUPERVISOR)),
    ]))

    # ---------------------------------------------------------------- bloques
    for bloque in BLOQUES:
        b = avance[bloque["key"]]
        h += _titulo(bloque["numero"], bloque["titulo"],
                     f"Responsable: {bloque['responsable']} · avance {b['avance']}% ({b['completados']} de {b['total']})")
        if notas.get(bloque["key"]):
            h.append(Paragraph(f'<font color="#B26B00"><b>Nota del bloque:</b> {escape(str(notas[bloque["key"]]))}</font>',
                               NOTA_TITULO))
        tipo = bloque["tipo"]
        if tipo == "campos":
            datos_b = datos.get(bloque["key"]) or {}
            filas = [[cab("N°"), cab("Campo del portal"), cab("Respuesta")]]
            for i, campo in enumerate(bloque["campos"], start=1):
                vacio = '<font color="#A7AEBB">No aplica</font>' if not campo_aplica(campo, datos_b) else SIN_DATO
                filas.append([P(str(i), "cellc"), P(escape(campo["label"]), "cell"),
                              P(_t(datos_b.get(campo["key"]), vacio) + _nota(notas, f"{bloque['key']}.{campo['key']}"), "cell")])
            h.append(tabla(filas, [9 * mm, 68 * mm, ANCHO - 77 * mm]))
        elif tipo == "personal":
            if not guardias:
                h.append(P("Sin guardias registrados.", "small"))
            else:
                columnas = CAMPOS_GUARDIA + [("cedula_vencimiento", "Venc. cédula"), ("antecedentes_emision", "Emisión antecedentes")]
                filas = [[cab("Guardia"), cab("Datos")]]
                for g in guardias:
                    pares = []
                    for key, label in columnas[1:]:
                        if key in ("nombres", "apellidos"):
                            continue
                        pares.append(f"<b>{escape(label)}:</b> {_t(getattr(g, key))}{_nota(notas, f'guardia.{g.id}.{key}')}")
                    filas.append([P(f"<b>{_t(g.nombre_completo)}</b><br/>{_t(g.rut)}" + (f"<br/>Turno: {_t(g.turno)}" if g.turno else ""),
                                    "cell"), P(" · ".join(pares), "cell")])
                h.append(tabla(filas, [48 * mm, ANCHO - 48 * mm]))
        elif tipo == "externa":
            externa = datos.get("externa") or {}
            filas = [[cab("Servicio")] + [cab(c["label"]) for c in bloque["columnas"]]]
            for s in bloque["servicios"]:
                fila = externa.get(s["key"]) or {}
                filas.append([P(f"<b>{escape(s['label'])}</b>{_nota(notas, 'externa.' + s['key'])}", "cell")]
                             + [_c(fila.get(c["key"])) for c in bloque["columnas"]])
            h.append(tabla(filas, [40 * mm, 45 * mm, ANCHO - 133 * mm, 20 * mm, 28 * mm]))
        elif tipo == "vulnerabilidades":
            vulns = [v for v in (datos.get("vulnerabilidades") or []) if v.get("vulnerabilidad")]
            if not vulns:
                h.append(P("Sin vulnerabilidades registradas.", "small"))
            else:
                filas = [[cab("N°"), cab("Vulnerabilidad"), cab("Medidas para neutralizar o mitigar")]]
                filas += [[P(str(i), "cellc"), _c(v.get("vulnerabilidad")), _c(v.get("medida"))]
                          for i, v in enumerate(vulns, start=1)]
                h.append(tabla(filas, [9 * mm, (ANCHO - 9 * mm) / 2, (ANCHO - 9 * mm) / 2]))

    # ---------------------------------------------------------------- archivos
    pdfs = list(directiva.protocolos.all())
    h += _titulo(8, "Protocolos y directorio de comunicaciones", "Archivos PDF cargados en el sistema (se descargan desde el admin)")
    if not pdfs:
        h.append(P("Sin archivos cargados.", "small"))
    else:
        filas = [[cab("Tipo"), cab("Archivo"), cab("Subido")]]
        for p in pdfs:
            subio = f"{p.subido_por.nombres} {p.subido_por.apellidos}".strip() if p.subido_por else ""
            filas.append([_c(p.get_tipo_display()), _c(p.nombre), _c(f"{_t(p.creado_en)}" + (f" · {subio}" if subio else ""))])
        h.append(tabla(filas, [52 * mm, ANCHO - 104 * mm, 52 * mm]))

    buffer = io.BytesIO()

    def pie(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(AZUL)
        canvas.rect(0, A4[1] - 3 * mm, A4[0], 3 * mm, fill=1, stroke=0)
        canvas.setFillColor(CELESTE)
        canvas.rect(A4[0] * 0.72, A4[1] - 3 * mm, A4[0] * 0.28, 3 * mm, fill=1, stroke=0)
        canvas.setFont("Helvetica", 6.8)
        canvas.setFillColor(TINTA3)
        canvas.drawString(15 * mm, 9 * mm, f"INOUT · Respaldo directiva {inst.nombre} · {ahora.strftime('%d-%m-%Y %H:%M')}"
                                           + (f" · {generado_por}" if generado_por else ""))
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Página {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=13 * mm,
                            bottomMargin=16 * mm, title=f"Directiva {inst.nombre}", author="INOUT")
    doc.build(h, onFirstPage=pie, onLaterPages=pie)
    return buffer.getvalue()

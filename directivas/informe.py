"""Informe gerencial de Directivas de Funcionamiento (PDF + cuerpo de correo HTML).

El PDF y el correo se arman desde un «dataset» plano (dict); `construir_dataset` lo saca de la base.
"""
import io
from datetime import date
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Circle, Drawing, Line, Rect, String, Wedge
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    CondPageBreak, Flowable, Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

# ------------------------------------------------------------------ paleta
AZUL = colors.HexColor("#1F4FD1")
AZUL_OSC = colors.HexColor("#0F2A78")
CELESTE = colors.HexColor("#3FA9F5")
TINTA = colors.HexColor("#0B1324")
TINTA2 = colors.HexColor("#4A5468")
TINTA3 = colors.HexColor("#8A93A6")
LINEA = colors.HexColor("#E3E7EF")
FONDO = colors.HexColor("#F4F6FA")
BLANCO = colors.white

ESTADOS = {
    # clave: (etiqueta, color, orden)
    "vencida": ("Vencida", "#DC3C3D", 0),
    "sin_iniciar": ("Sin iniciar", "#A7AEBB", 1),
    "en_curso": ("En levantamiento", "#FBB315", 2),
    "lista": ("Lista para enviar", "#84B9F3", 3),
    "enviada": ("Enviada a SPD", "#1F4FD1", 4),
    "papel": ("Vigente ley anterior", "#0AAC23", 5),
}
PRIORIDADES = {
    "critica": ("CRÍTICA", "#DC3C3D"),
    "alta": ("ALTA", "#F18A59"),
    "media": ("MEDIA", "#FBB315"),
    "baja": ("BAJA", "#0AAC23"),
}
RAMPA = ["#EEF2F7", "#CCE3FD", "#9DC8F7", "#6AABF1", "#338CED", "#2370CD", "#0F4A96"]


def hx(c):
    return colors.HexColor(c) if isinstance(c, str) else c


def color_avance(valor):
    if valor <= 0:
        return RAMPA[0]
    return RAMPA[min(6, 1 + int(valor / 100 * 5.999))]


def texto_sobre(fondo):
    return "#0B0B0B" if fondo in ("#FBB315", "#EEF2F7", "#CCE3FD", "#9DC8F7", "#84B9F3", "#A7AEBB", "#6AABF1") else "#FFFFFF"


def fmt_fecha(valor):
    return valor.strftime("%d-%m-%Y") if valor else "—"


# ------------------------------------------------------------------ análisis

def analizar(ds):
    """Agrega indicadores, prioridades y mensajes ejecutivos al dataset."""
    corte = ds["fecha_corte"]
    insts = ds["instalaciones"]
    for i in insts:
        ant = i.get("ley_anterior")
        i["papel_vigente"] = bool(ant and ant.get("vencimiento") and ant["vencimiento"] >= corte)
        i["papel_dias"] = (ant["vencimiento"] - corte).days if ant and ant.get("vencimiento") else None
        if i["estado"] == "enviada":
            i["estado_cartera"] = "enviada"
        elif i["papel_vigente"]:
            i["estado_cartera"] = "papel"
        elif ant or i.get("vencida"):
            i["estado_cartera"] = "vencida"
        else:
            i["estado_cartera"] = i["estado"]
        i["respaldo"] = i["estado"] == "enviada" or i["papel_vigente"]
        docs = i["guardias"]
        if i["estado_cartera"] == "enviada":
            prio = "baja"
        elif not i["respaldo"] and (i["avance"] < 50 or i["estado_cartera"] == "vencida"):
            prio = "critica"
        elif not i["respaldo"]:
            prio = "alta"
        elif i["papel_dias"] is not None and i["papel_dias"] <= 120 and i["avance"] < 100:
            prio = "alta"
        elif docs["vencidos"] or i["avance"] < 100:
            prio = "media"
        else:
            prio = "baja"
        i["prioridad"] = prio
        i["acciones"] = acciones_instalacion(i)

    orden_prio = list(PRIORIDADES)
    insts.sort(key=lambda i: (orden_prio.index(i["prioridad"]), i["avance"], i["nombre"]))

    total = len(insts)
    k = {
        "total": total,
        "respaldo": sum(1 for i in insts if i["respaldo"]),
        "expuestas": [i for i in insts if not i["respaldo"]],
        "papel": [i for i in insts if i.get("ley_anterior")],
        "enviadas": sum(1 for i in insts if i["estado"] == "enviada"),
        "listas": sum(1 for i in insts if i["estado"] == "lista"),
        "avance": round(sum(i["avance"] for i in insts) / total) if total else 0,
        "guardias": sum(i["guardias"]["total"] for i in insts),
        "guardias_ok": sum(i["guardias"]["completos"] for i in insts),
        "docs_vencidos": sum(i["guardias"]["vencidos"] for i in insts),
        "docs_criticos": sum(i["guardias"]["criticos"] for i in insts),
        "notas": sum(len(i["notas"]) + (1 if i["comentario"] else 0) for i in insts),
        "errores": sum(len(i["problemas"]) for i in insts),
    }
    k["cumplimiento"] = round(k["respaldo"] / total * 100) if total else 0
    conteo = {e: 0 for e in ESTADOS}
    for i in insts:
        conteo[i["estado_cartera"]] += 1
    k["conteo"] = conteo

    bloques = []
    for idx, b in enumerate(insts[0]["bloques"] if insts else []):
        valores = [i["bloques"][idx]["avance"] for i in insts]
        bloques.append({"numero": b["numero"], "titulo": b["titulo"], "responsable": b.get("responsable", ""),
                        "promedio": round(sum(valores) / len(valores)),
                        "completos": sum(1 for v in valores if v == 100)})
    k["bloques"] = bloques
    k["bloque_critico"] = min(bloques, key=lambda b: b["promedio"]) if bloques else None
    zonas = {}
    for i in insts:
        zonas.setdefault(i["zona"], {e: 0 for e in ESTADOS})[i["estado_cartera"]] += 1
    k["zonas"] = zonas
    ds["k"] = k
    ds["mensajes"] = mensajes_ejecutivos(ds)
    return ds


def _numeros(ns):
    ns = [str(n) for n in ns]
    return ns[0] if len(ns) == 1 else f"{', '.join(ns[:-1])} y {ns[-1]}"


def acciones_instalacion(i):
    acciones = []
    if all(b["avance"] == 0 and not b.get("faltan") for b in i["bloques"]):
        acciones.append((0, "Iniciar el levantamiento: los 7 bloques están pendientes", "Supervisor"))
    else:
        vacios = [b for b in i["bloques"] if b["avance"] == 0 and not b.get("faltan")]
        if vacios:
            resp = "Supervisor / RR.HH." if any(b["numero"] == 4 for b in vacios) else "Supervisor"
            acciones.append((vacios[0]["numero"], f"{'Bloque' if len(vacios) == 1 else 'Bloques'} "
                             f"{_numeros(b['numero'] for b in vacios)} sin iniciar", resp))
    for b in i["bloques"]:
        if b["avance"] == 0 and not b.get("faltan"):
            continue
        elif b["avance"] < 100:
            faltan = b.get("faltan") or []
            detalle = ", ".join(faltan[:3]) + (f" y {len(faltan) - 3} más" if len(faltan) > 3 else "")
            acciones.append((b["numero"], f"Bloque {b['numero']}: {detalle or str(b['total'] - b['completados']) + ' datos'}",
                             b.get("responsable", "")))
    g = i["guardias"]
    if g["vencidos"]:
        acciones.append((9, f"Renovar {g['vencidos']} documento(s) vencido(s) del personal", "RR.HH."))
    if i["estado"] == "lista":
        acciones.append((10, "Cargar en portal SPD y marcar como enviada", "Encargado directivas"))
    return acciones


def _lista(nombres, maximo=4):
    nombres = list(nombres)
    if len(nombres) <= maximo:
        return ", ".join(nombres[:-1]) + (" y " if len(nombres) > 1 else "") + nombres[-1] if nombres else ""
    return ", ".join(nombres[:maximo]) + f" y {len(nombres) - maximo} más"


def mensajes_ejecutivos(ds):
    k = ds["k"]
    insts = ds["instalaciones"]
    m = []
    exp = k["expuestas"]
    if exp:
        m.append(("critica", f"<b>{len(exp)} de {k['total']} instalaciones operan hoy sin directiva vigente ni presentada</b> "
                             f"({_lista(i['nombre'] for i in exp)}). Son la exposición directa ante una fiscalización."))
    papel = sorted([i for i in k["papel"] if i["papel_dias"] is not None], key=lambda i: i["papel_dias"])
    pronto = [i for i in papel if 0 <= i["papel_dias"] <= 120]
    if pronto:
        m.append(("alta", f"<b>{len(pronto)} directiva(s) en papel vencen en los próximos 120 días</b>: "
                          + "; ".join(f"{i['nombre']} en {i['papel_dias']} días (nueva al {i['avance']}%)" for i in pronto)
                          + ". La nueva debe estar presentada antes de esa fecha."))
    sin_chalecos = [i for i in k["papel"] if not i["ley_anterior"].get("chalecos")]
    if sin_chalecos:
        m.append(("media", f"<b>{len(sin_chalecos)} instalación(es) vigentes con la ley anterior no registran chalecos "
                           f"anticorte</b> ({_lista(i['nombre'] for i in sin_chalecos)})."))
    bc = k["bloque_critico"]
    if bc:
        m.append(("media", f"<b>El cuello de botella es el bloque {bc['numero']} «{bc['titulo']}»</b>, con {bc['promedio']}% "
                           f"de avance promedio y solo {bc['completos']} instalación(es) completa(s). Responsable: {bc['responsable'].rstrip('.')}."))
    listas = [i["nombre"] for i in insts if i["estado"] == "lista"]
    cerca = [i for i in insts if i["estado"] == "en_curso" and i["avance"] >= 90]
    if listas or cerca:
        texto = "<b>Avance inmediato disponible:</b> "
        if listas:
            texto += f"{len(listas)} directiva(s) 100% lista(s) sin cargar al portal SPD ({_lista(listas)})"
        if cerca:
            texto += ("; " if listas else "") + "a punto de terminar: " + ", ".join(
                f"{i['nombre']} ({i['avance']}%)" for i in cerca)
        m.append(("baja", texto + ". Son las primeras que pueden pasar a «presentada»."))
    if k["docs_vencidos"] or k["docs_criticos"]:
        m.append(("alta", f"<b>{k['docs_vencidos']} documento(s) del personal vencidos y {k['docs_criticos']} por vencer en 15 días</b> "
                          f"(OS10, cédula, antecedentes). Un guardia con OS10 vencido no puede figurar en la directiva."))
    return m


# ------------------------------------------------------------------ estilos

def estilos():
    base = dict(fontName="Helvetica", textColor=TINTA, leading=12, fontSize=9)
    return {
        "h1": ParagraphStyle("h1", **{**base, "fontName": "Helvetica-Bold", "fontSize": 17, "leading": 21}),
        "h2": ParagraphStyle("h2", **{**base, "fontName": "Helvetica-Bold", "fontSize": 13, "leading": 16,
                                     "textColor": AZUL_OSC, "spaceBefore": 4, "spaceAfter": 2}),
        "h3": ParagraphStyle("h3", **{**base, "fontName": "Helvetica-Bold", "fontSize": 10.5, "leading": 13}),
        "kicker": ParagraphStyle("k", **{**base, "fontName": "Helvetica-Bold", "fontSize": 7.5, "textColor": AZUL, "leading": 9}),
        "p": ParagraphStyle("p", **base),
        "small": ParagraphStyle("s", **{**base, "fontSize": 7.8, "leading": 10, "textColor": TINTA2}),
        "tiny": ParagraphStyle("t", **{**base, "fontSize": 6.8, "leading": 8.5, "textColor": TINTA3}),
        "cell": ParagraphStyle("c", **{**base, "fontSize": 7.8, "leading": 9.6}),
        "cellb": ParagraphStyle("cb", **{**base, "fontSize": 7.8, "leading": 9.6, "fontName": "Helvetica-Bold"}),
        "cellc": ParagraphStyle("cc", **{**base, "fontSize": 7.8, "leading": 9.6, "alignment": TA_CENTER}),
        "cellr": ParagraphStyle("cr", **{**base, "fontSize": 7.8, "leading": 9.6, "alignment": TA_RIGHT}),
        "lead": ParagraphStyle("l", **{**base, "fontSize": 9.6, "leading": 13.2, "textColor": TINTA2}),
    }


ST = estilos()
ANCHO = A4[0] - 30 * mm


def P(texto, estilo="p"):
    return Paragraph(texto, ST[estilo])


def pill(prio, ancho=14 * mm):
    etiqueta, color = PRIORIDADES[prio]
    d = Drawing(ancho, 4.4 * mm)
    d.add(Rect(0, 0, ancho, 4.4 * mm, rx=2.2 * mm, ry=2.2 * mm, fillColor=hx(color), strokeColor=None))
    d.add(String(ancho / 2, 1.35 * mm, etiqueta, fontName="Helvetica-Bold", fontSize=6.2,
                 fillColor=hx(texto_sobre(color)), textAnchor="middle"))
    return d


def chip_estado(estado, ancho=27 * mm):
    etiqueta, color, _ = ESTADOS[estado]
    d = Drawing(ancho, 4.4 * mm)
    d.add(Circle(1.6 * mm, 2.2 * mm, 1.3 * mm, fillColor=hx(color), strokeColor=None))
    d.add(String(3.8 * mm, 1.3 * mm, etiqueta, fontName="Helvetica", fontSize=7.2, fillColor=TINTA))
    return d


def barra(valor, ancho=24 * mm, alto=2.6 * mm, color=None, etiqueta=True):
    d = Drawing(ancho + (9 * mm if etiqueta else 0), alto + 1.2 * mm)
    d.add(Rect(0, 0.6 * mm, ancho, alto, rx=alto / 2, ry=alto / 2, fillColor=FONDO, strokeColor=LINEA, strokeWidth=0.4))
    if valor > 0:
        d.add(Rect(0, 0.6 * mm, max(alto, ancho * valor / 100), alto, rx=alto / 2, ry=alto / 2,
                   fillColor=hx(color or AZUL), strokeColor=None))
    if etiqueta:
        d.add(String(ancho + 1.5 * mm, 0.9 * mm, f"{valor}%", fontName="Helvetica-Bold", fontSize=7.4, fillColor=TINTA))
    return d


# ------------------------------------------------------------------ gráficos

def g_donut(conteo, total, cumplimiento, ancho=78 * mm, alto=58 * mm):
    d = Drawing(ancho, alto)
    cx, cy, r = 27 * mm, alto / 2, 24 * mm
    inicio = 90
    for clave, (etq, color, _) in sorted(ESTADOS.items(), key=lambda e: -e[1][2]):
        n = conteo.get(clave, 0)
        if not n:
            continue
        ang = 360 * n / total
        w = Wedge(cx, cy, r, inicio - ang, inicio, radius1=r * 0.62, fillColor=hx(color),
                  strokeColor=BLANCO, strokeWidth=1.6)
        d.add(w)
        inicio -= ang
    d.add(String(cx, cy + 1.5 * mm, f"{cumplimiento}%", fontName="Helvetica-Bold", fontSize=17, fillColor=TINTA, textAnchor="middle"))
    d.add(String(cx, cy - 3.6 * mm, "con respaldo", fontName="Helvetica", fontSize=6.8, fillColor=TINTA2, textAnchor="middle"))
    d.add(String(cx, cy - 6.6 * mm, "vigente", fontName="Helvetica", fontSize=6.8, fillColor=TINTA2, textAnchor="middle"))
    y = alto - 8 * mm
    for clave, (etq, color, _) in sorted(ESTADOS.items(), key=lambda e: -e[1][2]):
        n = conteo.get(clave, 0)
        etq = etq.replace("Vigente ley anterior", "Ley anterior").replace("Lista para enviar", "Lista p/ enviar")
        d.add(Rect(52 * mm, y, 3 * mm, 3 * mm, rx=0.8 * mm, ry=0.8 * mm, fillColor=hx(color), strokeColor=None))
        d.add(String(56.5 * mm, y + 0.6 * mm, etq, fontName="Helvetica", fontSize=7, fillColor=TINTA if n else TINTA3))
        d.add(String(ancho, y + 0.6 * mm, str(n), fontName="Helvetica-Bold", fontSize=7.5, fillColor=TINTA if n else TINTA3,
                     textAnchor="end"))
        y -= 7.4 * mm
    return d


def g_barras_instalacion(insts, ancho=ANCHO, fila=6.4 * mm):
    orden = sorted(insts, key=lambda i: -i["avance"])
    etq_w = 44 * mm
    plot_w = ancho - etq_w - 30 * mm
    alto = fila * len(orden) + 10 * mm
    d = Drawing(ancho, alto)
    base_y = 6 * mm
    for pct in (0, 25, 50, 75, 100):
        x = etq_w + plot_w * pct / 100
        d.add(Line(x, base_y - 1 * mm, x, alto - 2 * mm, strokeColor=LINEA if pct else colors.HexColor("#C2C2C2"),
                   strokeWidth=0.5, strokeDashArray=None if pct in (0, 100) else [1.5, 1.5]))
        d.add(String(x, 1.5 * mm, f"{pct}%", fontName="Helvetica", fontSize=6.5, fillColor=TINTA3, textAnchor="middle"))
    xm = etq_w + plot_w
    d.add(String(xm, alto - 1.5 * mm, "meta", fontName="Helvetica-Bold", fontSize=6.5, fillColor=AZUL, textAnchor="middle"))
    for n, i in enumerate(orden):
        y = alto - 5 * mm - (n + 1) * fila + fila * 0.25
        color = ESTADOS[i["estado_cartera"]][1]
        d.add(String(etq_w - 2 * mm, y + 1.2 * mm, i["nombre"][:30], fontName="Helvetica", fontSize=7.6, fillColor=TINTA,
                     textAnchor="end"))
        h = fila * 0.6
        w = max(1.2 * mm, plot_w * i["avance"] / 100) if i["avance"] else 0
        if w:
            d.add(Rect(etq_w, y, w, h, rx=1.2 * mm, ry=1.2 * mm, fillColor=hx(color), strokeColor=None))
        d.add(String(etq_w + w + 1.5 * mm, y + 1.1 * mm, f"{i['avance']}%", fontName="Helvetica-Bold", fontSize=7.2, fillColor=TINTA))
        d.add(String(ancho, y + 1.1 * mm, ESTADOS[i["estado_cartera"]][0], fontName="Helvetica", fontSize=6.6,
                     fillColor=TINTA2, textAnchor="end"))
    return d


def g_bloques(bloques, ancho=ANCHO * 0.5 - 3 * mm, fila=7.2 * mm):
    alto = fila * len(bloques) + 4 * mm
    d = Drawing(ancho, alto)
    etq_w = 38 * mm
    plot_w = ancho - etq_w - 10 * mm
    critico = min(b["promedio"] for b in bloques)
    for n, b in enumerate(bloques):
        y = alto - (n + 1) * fila
        d.add(String(0, y + 2.6 * mm, f"{b['numero']}. {b['titulo']}"[:26], fontName="Helvetica", fontSize=7.3, fillColor=TINTA))
        d.add(String(0, y + 0.1 * mm, b["responsable"], fontName="Helvetica", fontSize=5.8, fillColor=TINTA3))
        d.add(Rect(etq_w, y + 1 * mm, plot_w, 3.2 * mm, rx=1.6 * mm, ry=1.6 * mm, fillColor=FONDO, strokeColor=None))
        color = "#DC3C3D" if b["promedio"] == critico else "#2370CD"
        if b["promedio"]:
            d.add(Rect(etq_w, y + 1 * mm, max(3.2 * mm, plot_w * b["promedio"] / 100), 3.2 * mm, rx=1.6 * mm, ry=1.6 * mm,
                       fillColor=hx(color), strokeColor=None))
        d.add(String(ancho, y + 1.7 * mm, f"{b['promedio']}%", fontName="Helvetica-Bold", fontSize=7.5, fillColor=TINTA,
                     textAnchor="end"))
    return d


def g_zonas(zonas, ancho=ANCHO * 0.5 - 3 * mm, fila=9 * mm):
    alto = fila * len(zonas) + 4 * mm
    d = Drawing(ancho, alto)
    etq_w = 16 * mm
    maximo = max(sum(v.values()) for v in zonas.values()) or 1
    plot_w = ancho - etq_w - 8 * mm
    for n, (zona, conteo) in enumerate(sorted(zonas.items())):
        y = alto - (n + 1) * fila + 2 * mm
        d.add(String(0, y + 1.6 * mm, zona.capitalize() if zona != "tw" else "TW", fontName="Helvetica", fontSize=7.6, fillColor=TINTA))
        x = etq_w
        for clave, (etq, color, _) in sorted(ESTADOS.items(), key=lambda e: e[1][2]):
            v = conteo.get(clave, 0)
            if not v:
                continue
            w = plot_w * v / maximo
            d.add(Rect(x, y, w - 0.6 * mm, 5 * mm, rx=1 * mm, ry=1 * mm, fillColor=hx(color), strokeColor=None))
            d.add(String(x + (w - 0.6 * mm) / 2, y + 1.6 * mm, str(v), fontName="Helvetica-Bold", fontSize=7,
                         fillColor=hx(texto_sobre(color)), textAnchor="middle"))
            x += w
        d.add(String(ancho, y + 1.6 * mm, str(sum(conteo.values())), fontName="Helvetica-Bold", fontSize=7.5,
                     fillColor=TINTA2, textAnchor="end"))
    return d


def g_heatmap(insts, ancho=ANCHO):
    bloques = insts[0]["bloques"]
    etq_w = 44 * mm
    tot_w = 16 * mm
    celda_w = (ancho - etq_w - tot_w) / len(bloques)
    fila = 6.6 * mm
    cab = 12 * mm
    alto = cab + fila * len(insts) + 2 * mm
    d = Drawing(ancho, alto)
    for c, b in enumerate(bloques):
        x = etq_w + c * celda_w + celda_w / 2
        d.add(String(x, alto - 4.5 * mm, f"Bloque {b['numero']}", fontName="Helvetica-Bold", fontSize=6.8, fillColor=TINTA,
                     textAnchor="middle"))
        corto = {1: "General", 2: "Lugar", 3: "Servicio", 4: "Personal", 5: "Externa", 6: "Vulnerab.", 7: "Sistemas"}.get(b["numero"], b["titulo"][:10])
        d.add(String(x, alto - 8 * mm, corto, fontName="Helvetica", fontSize=6.2, fillColor=TINTA2, textAnchor="middle"))
    d.add(String(etq_w + len(bloques) * celda_w + tot_w / 2, alto - 4.5 * mm, "Total", fontName="Helvetica-Bold",
                 fontSize=6.8, fillColor=TINTA, textAnchor="middle"))
    for n, i in enumerate(insts):
        y = alto - cab - (n + 1) * fila
        d.add(String(etq_w - 2 * mm, y + 2.3 * mm, i["nombre"][:30], fontName="Helvetica", fontSize=7.4, fillColor=TINTA,
                     textAnchor="end"))
        for c, b in enumerate(i["bloques"]):
            x = etq_w + c * celda_w
            fondo = color_avance(b["avance"])
            d.add(Rect(x + 0.4 * mm, y + 0.4 * mm, celda_w - 0.8 * mm, fila - 0.8 * mm, rx=0.8 * mm, ry=0.8 * mm,
                       fillColor=hx(fondo), strokeColor=None))
            txt = "—" if b["avance"] == 0 and b["total"] == 0 else f"{b['avance']}%"
            d.add(String(x + celda_w / 2, y + 2.2 * mm, txt, fontName="Helvetica-Bold" if b["avance"] else "Helvetica",
                         fontSize=7, fillColor=hx(texto_sobre(fondo)) if b["avance"] else TINTA3, textAnchor="middle"))
        x = etq_w + len(bloques) * celda_w
        color = ESTADOS[i["estado_cartera"]][1]
        d.add(Rect(x + 1.5 * mm, y + 0.4 * mm, tot_w - 1.5 * mm, fila - 0.8 * mm, rx=0.8 * mm, ry=0.8 * mm,
                   fillColor=hx(color), strokeColor=None))
        d.add(String(x + 1.5 * mm + (tot_w - 1.5 * mm) / 2, y + 2.2 * mm, f"{i['avance']}%", fontName="Helvetica-Bold",
                     fontSize=7.4, fillColor=hx(texto_sobre(color)), textAnchor="middle"))
    return d


def g_leyenda_rampa(ancho=ANCHO):
    d = Drawing(ancho, 6 * mm)
    d.add(String(0, 1.6 * mm, "Avance del bloque:", fontName="Helvetica", fontSize=6.8, fillColor=TINTA2))
    etiquetas = ["0%", "1-19", "20-39", "40-59", "60-79", "80-99", "100%"]
    x = 24 * mm
    for color, etq in zip(RAMPA, etiquetas):
        d.add(Rect(x, 0.8 * mm, 9 * mm, 3.4 * mm, rx=0.6 * mm, ry=0.6 * mm, fillColor=hx(color), strokeColor=None))
        d.add(String(x + 4.5 * mm, 1.6 * mm, etq, fontName="Helvetica", fontSize=5.8, fillColor=hx(texto_sobre(color)),
                     textAnchor="middle"))
        x += 9.6 * mm
    d.add(String(x + 3 * mm, 1.6 * mm, "«—» bloque sin registros (personal o vulnerabilidades)   ·   columna Total: color del estado",
                 fontName="Helvetica", fontSize=6.4, fillColor=TINTA3))
    return d


def g_linea_tiempo(papel, corte, ancho=ANCHO, horizonte=365):
    fila = 8 * mm
    etq_w = 44 * mm
    plot_w = ancho - etq_w - 6 * mm
    alto = fila * len(papel) + 14 * mm
    d = Drawing(ancho, alto)
    base = 7 * mm

    def xpos(dias):
        return etq_w + plot_w * max(0, min(horizonte, dias)) / horizonte

    d.add(Rect(xpos(0), base, xpos(90) - xpos(0), alto - base - 2 * mm, fillColor=colors.HexColor("#FDECEC"), strokeColor=None))
    d.add(Rect(xpos(90), base, xpos(180) - xpos(90), alto - base - 2 * mm, fillColor=colors.HexColor("#FFF6E0"), strokeColor=None))
    d.add(String(xpos(45), alto - 5 * mm, "< 90 días", fontName="Helvetica-Bold", fontSize=6.4, fillColor=hx("#B42324"), textAnchor="middle"))
    d.add(String(xpos(135), alto - 5 * mm, "90-180 días", fontName="Helvetica-Bold", fontSize=6.4, fillColor=hx("#8A5A00"), textAnchor="middle"))
    for m in range(0, 13, 2):
        dias = int(m * 30.4)
        d.add(Line(xpos(dias), base, xpos(dias), base - 1 * mm, strokeColor=TINTA3, strokeWidth=0.5))
        d.add(String(xpos(dias), 1.8 * mm, "hoy" if m == 0 else f"+{m} m", fontName="Helvetica", fontSize=6.3, fillColor=TINTA3,
                     textAnchor="middle"))
    d.add(Line(etq_w, base, etq_w + plot_w, base, strokeColor=colors.HexColor("#C2C2C2"), strokeWidth=0.6))
    for n, i in enumerate(sorted(papel, key=lambda i: i["papel_dias"])):
        y = alto - 9 * mm - (n + 1) * fila + 2 * mm
        d.add(String(etq_w - 2 * mm, y + 0.6 * mm, i["nombre"][:30], fontName="Helvetica", fontSize=7.4, fillColor=TINTA, textAnchor="end"))
        dias = i["papel_dias"]
        x = xpos(dias)
        d.add(Line(etq_w, y + 1.6 * mm, x, y + 1.6 * mm, strokeColor=LINEA, strokeWidth=2))
        color = "#DC3C3D" if dias < 90 else "#FBB315" if dias < 180 else "#0AAC23"
        d.add(Circle(x, y + 1.6 * mm, 1.8 * mm, fillColor=hx(color), strokeColor=BLANCO, strokeWidth=1))
        texto = f"vence {fmt_fecha(i['ley_anterior']['vencimiento'])} · nueva al {i['avance']}%"
        if dias < 0:
            texto = f"VENCIDA hace {-dias} días · nueva al {i['avance']}%"
        ancla = "start" if x < etq_w + plot_w * 0.6 else "end"
        d.add(String(x + (3 * mm if ancla == "start" else -3 * mm), y + 0.9 * mm, texto, fontName="Helvetica", fontSize=6.6,
                     fillColor=TINTA2, textAnchor=ancla))
    return d


# ------------------------------------------------------------------ bloques de página

class Banda(Flowable):
    """Franja de título de sección."""

    def __init__(self, numero, titulo, sub=""):
        super().__init__()
        self.numero, self.titulo, self.sub = numero, titulo, sub
        self.height = 11 * mm

    def wrap(self, aw, ah):
        self.width = aw
        return aw, self.height

    def draw(self):
        c = self.canv
        c.setFillColor(AZUL)
        c.roundRect(0, 2 * mm, 7 * mm, 7 * mm, 1.4 * mm, fill=1, stroke=0)
        c.setFillColor(BLANCO)
        c.setFont("Helvetica-Bold", 9.5)
        c.drawCentredString(3.5 * mm, 4.6 * mm, str(self.numero))
        c.setFillColor(TINTA)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(10 * mm, 4.3 * mm, self.titulo)
        if self.sub:
            c.setFont("Helvetica", 7.8)
            c.setFillColor(TINTA3)
            c.drawRightString(self.width, 4.6 * mm, self.sub)
        c.setStrokeColor(LINEA)
        c.setLineWidth(0.6)
        c.line(0, 0.5 * mm, self.width, 0.5 * mm)


def tarjeta(contenido, fondo=BLANCO, borde=LINEA, pad=4 * mm, ancho=None):
    t = Table([[contenido]], colWidths=[ancho] if ancho else None)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), fondo), ("BOX", (0, 0), (-1, -1), 0.6, borde),
        ("ROUNDEDCORNERS", [2.5 * mm] * 4),
        ("LEFTPADDING", (0, 0), (-1, -1), pad), ("RIGHTPADDING", (0, 0), (-1, -1), pad),
        ("TOPPADDING", (0, 0), (-1, -1), pad * 0.8), ("BOTTOMPADDING", (0, 0), (-1, -1), pad * 0.8),
    ]))
    return t


def kpi(valor, etiqueta, nota="", color=TINTA, ancho=None):
    return tarjeta([
        Paragraph(f'<font color="{color.hexval().replace("0x", "#") if hasattr(color, "hexval") else color}">{valor}</font>',
                  ParagraphStyle("kv", fontName="Helvetica-Bold", fontSize=19, leading=22)),
        Paragraph(etiqueta, ParagraphStyle("ke", fontName="Helvetica-Bold", fontSize=7.4, leading=9, textColor=TINTA)),
        Paragraph(nota, ParagraphStyle("kn", fontName="Helvetica", fontSize=6.6, leading=8.2, textColor=TINTA3)),
    ], pad=3 * mm, ancho=ancho)


def tabla(filas, anchos, cabecera=True, zebra=True, extra=None):
    t = Table(filas, colWidths=anchos, repeatRows=1 if cabecera else 0)
    estilo = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.2 * mm), ("RIGHTPADDING", (0, 0), (-1, -1), 2.2 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 1.7 * mm), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.7 * mm),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINEA),
    ]
    if cabecera:
        estilo += [("BACKGROUND", (0, 0), (-1, 0), AZUL_OSC), ("TEXTCOLOR", (0, 0), (-1, 0), BLANCO),
                   ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, 0), 7.2)]
    if zebra:
        for r in range(1 if cabecera else 0, len(filas)):
            if r % 2 == 0:
                estilo.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#F8FAFD")))
    t.setStyle(TableStyle(estilo + (extra or [])))
    return t


def cab(texto):
    return Paragraph(texto, ParagraphStyle("th", fontName="Helvetica-Bold", fontSize=7, leading=8.5, textColor=BLANCO))


# ------------------------------------------------------------------ secciones

def portada(ds, logo):
    k = ds["k"]
    h = []
    sup = [[Image(logo, width=38 * mm, height=38 * mm * 428 / 1662) if logo else P("<b>INOUT</b>"),
            P(f'<para alignment="right"><font size="7.5" color="#8A93A6">INFORME DE GESTIÓN · CONFIDENCIAL</font><br/>'
              f'<font size="9" color="#0B1324"><b>Corte al {fmt_fecha(ds["fecha_corte"])}</b></font></para>')]]
    t = Table(sup, colWidths=[ANCHO * 0.5, ANCHO * 0.5])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    h += [t, Spacer(1, 5 * mm)]

    color_hero = "#DC3C3D" if k["cumplimiento"] < 50 else "#F18A59" if k["cumplimiento"] < 80 else "#0AAC23"
    hero = Table([[
        [P("DIRECTIVAS DE FUNCIONAMIENTO · LEY N° 21.659", "kicker"), Spacer(1, 1.5 * mm),
         Paragraph("Estado de cumplimiento de las instalaciones",
                   ParagraphStyle("ht", fontName="Helvetica-Bold", fontSize=19, leading=23, textColor=BLANCO)),
         Spacer(1, 2 * mm),
         Paragraph(f"{k['respaldo']} de {k['total']} instalaciones cuentan con una directiva vigente (en papel, con la "
                   f"ley anterior) o ya presentada a la SPD. Avance promedio de levantamiento: {k['avance']}%.",
                   ParagraphStyle("hs", fontName="Helvetica", fontSize=9.2, leading=12.5, textColor=colors.HexColor("#D6E2FF")))],
        [Paragraph(f'<font color="{color_hero}">{k["cumplimiento"]}%</font>',
                   ParagraphStyle("hn", fontName="Helvetica-Bold", fontSize=40, leading=42, alignment=TA_CENTER, textColor=BLANCO)),
         Paragraph("ÍNDICE DE COBERTURA<br/>NORMATIVA", ParagraphStyle("hl", fontName="Helvetica-Bold", fontSize=6.8,
                   leading=8.5, alignment=TA_CENTER, textColor=colors.HexColor("#D6E2FF")))],
    ]], colWidths=[ANCHO * 0.66, ANCHO * 0.34])
    hero.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), AZUL_OSC), ("ROUNDEDCORNERS", [3 * mm] * 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6 * mm), ("RIGHTPADDING", (0, 0), (-1, -1), 5 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 6 * mm), ("BOTTOMPADDING", (0, 0), (-1, -1), 6 * mm),
        ("LINEBEFORE", (1, 0), (1, 0), 0.6, colors.HexColor("#3355B8")),
    ]))
    h += [hero, Spacer(1, 4 * mm)]

    w = (ANCHO - 4 * 2.5 * mm) / 5
    expuestas = len(k["expuestas"])
    fila = [
        kpi(str(expuestas), "Sin respaldo vigente", "Operan sin directiva vigente ni presentada", "#DC3C3D", w),
        kpi(str(len(k["papel"])), "Vigentes ley anterior", "Directiva en papel aún vigente", "#0AAC23", w),
        kpi(f"{k['enviadas']}/{k['total']}", "Presentadas a SPD", f"{k['listas']} lista(s) para presentar", AZUL, w),
        kpi(f"{k['guardias_ok']}/{k['guardias']}", "Guardias completos", "Con los 9 datos que exige el portal", TINTA, w),
        kpi(str(k["docs_vencidos"]), "Docs. personal vencidos", f"{k['docs_criticos']} vencen en 15 días o menos",
            "#DC3C3D" if k["docs_vencidos"] else TINTA, w),
    ]
    t = Table([fila], colWidths=[w + 2.5 * mm] * 4 + [w])
    t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 2.5 * mm),
                           ("RIGHTPADDING", (-1, 0), (-1, 0), 0), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    h += [t, Spacer(1, 5 * mm)]

    h.append(P("LO QUE LA GERENCIA DEBE SABER", "kicker"))
    h.append(Spacer(1, 1.5 * mm))
    filas = []
    for prio, texto in ds["mensajes"]:
        filas.append([pill(prio), P(texto, "p")])
    t = Table(filas, colWidths=[17 * mm, ANCHO - 17 * mm])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("TOPPADDING", (0, 0), (-1, -1), 2 * mm), ("BOTTOMPADDING", (0, 0), (-1, -1), 2 * mm),
                           ("LINEBELOW", (0, 0), (-1, -2), 0.4, LINEA)]))
    h += [t]
    return h


def _trozos(lista, primero, resto):
    """Divide filas para que cada gráfico quepa en una página (un dibujo no se puede partir)."""
    trozos, i, n = [], 0, primero
    while i < len(lista) or not trozos:
        trozos.append(lista[i:i + n])
        i += n
        n = resto
    return trozos


def panorama(ds):
    k = ds["k"]
    h = [Banda(1, "Panorama de la cartera", f"{k['total']} instalaciones activas"), Spacer(1, 3 * mm)]
    col_w = ANCHO / 2 - 2 * mm
    izq = tarjeta([P("Estado de la cartera", "h3"), P("Cada instalación en su situación normativa actual", "small"),
                   Spacer(1, 2 * mm), g_donut(k["conteo"], k["total"], k["cumplimiento"], ancho=col_w - 10 * mm)], ancho=col_w)
    der = tarjeta([P("Avance por bloque de la directiva", "h3"),
                   P("Promedio de todas las instalaciones · en rojo el más atrasado", "small"), Spacer(1, 2 * mm),
                   g_bloques(k["bloques"], ancho=col_w - 10 * mm)], ancho=col_w)
    t = Table([[izq, der]], colWidths=[ANCHO / 2, ANCHO / 2])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("LEFTPADDING", (1, 0), (1, 0), 4 * mm)]))
    h += [t, Spacer(1, 4 * mm)]
    orden = [i for i in sorted(ds["instalaciones"], key=lambda i: -i["avance"]) if i["avance"] > 0]
    ceros = sorted((i for i in ds["instalaciones"] if i["avance"] == 0), key=lambda i: i["nombre"])
    for n, trozo in enumerate(_trozos(orden, 22, 34) if orden else []):
        cabecera = ([P("Avance del levantamiento por instalación", "h3"),
                     P("Porcentaje de la nueva directiva completado · color según su situación normativa", "small")]
                    if n == 0 else [P("Avance del levantamiento por instalación (continuación)", "h3")])
        pie = []
        if ceros and n == len(_trozos(orden, 22, 34)) - 1:
            pie = [Spacer(1, 2 * mm), P(f"<b>Sin avance (0%), {len(ceros)}:</b> " + escape(", ".join(i["nombre"] for i in ceros)), "small")]
        h.append(tarjeta(cabecera + [Spacer(1, 2 * mm), g_barras_instalacion(trozo, ancho=ANCHO - 12 * mm)] + pie))
        h.append(Spacer(1, 4 * mm))
    if not orden:
        h.append(tarjeta([P("Avance del levantamiento por instalación", "h3"),
                          P(f"Ninguna instalación tiene avance todavía ({len(ceros)} sin iniciar).", "small")]))
        h.append(Spacer(1, 4 * mm))
    h.append(tarjeta([P("Situación por zona", "h3"), P("Cantidad de instalaciones por estado", "small"), Spacer(1, 2 * mm),
                      g_zonas(k["zonas"], ancho=ANCHO - 12 * mm)]))
    return h


def mapa_calor(ds):
    h = [Banda(2, "Mapa de brechas: instalación × bloque", "Dónde está exactamente lo que falta"), Spacer(1, 2 * mm),
         P("Cada celda muestra el avance del bloque en la instalación. Las filas están ordenadas por prioridad: arriba lo "
           "que más urge. Una columna clara indica un problema transversal (de proceso o de un área responsable); una "
           "fila clara indica una instalación abandonada.", "lead"), Spacer(1, 3 * mm)]
    vacias = [i for i in ds["instalaciones"] if all(b["avance"] == 0 for b in i["bloques"])]
    con_datos = [i for i in ds["instalaciones"] if i not in vacias]
    if con_datos:
        for trozo in _trozos(con_datos, 30, 37):
            h += [g_heatmap(trozo), Spacer(1, 2 * mm)]
        h.append(g_leyenda_rampa())
    if vacias:
        h += [Spacer(1, 3 * mm), P(f"<b>Sin datos en ningún bloque ({len(vacias)}):</b> "
                                   + escape(", ".join(sorted(i["nombre"] for i in vacias))), "small")]
    return h


def ley_anterior(ds):
    papel = [i for i in ds["instalaciones"] if i.get("ley_anterior")]
    h = [Banda(3, "Directivas vigentes con la ley anterior (papel)", f"{len(papel)} instalaciones"), Spacer(1, 2 * mm),
         P("Estas instalaciones tienen respaldo mientras su directiva en papel siga vigente. El riesgo está en la fecha de "
           "vencimiento: la nueva directiva debe quedar presentada en el portal SPD antes de esa fecha.", "lead"),
         Spacer(1, 3 * mm)]
    if not papel:
        return h + [P("No hay instalaciones marcadas como vigentes con la ley anterior.", "small")]
    con_fecha = sorted([i for i in papel if i["papel_dias"] is not None], key=lambda i: i["papel_dias"])
    for n, trozo in enumerate(_trozos(con_fecha, 18, 26)):
        h.append(tarjeta([P("Línea de tiempo de vencimientos" + (" (continuación)" if n else ""), "h3"), Spacer(1, 1 * mm),
                          g_linea_tiempo(trozo, ds["fecha_corte"], ancho=ANCHO - 12 * mm)]))
        h.append(Spacer(1, 2 * mm))
    h.append(Spacer(1, 3 * mm))
    filas = [[cab("Instalación"), cab("Vence"), cab("Días"), cab("Chalecos anticorte"), cab("Nueva directiva"), cab("Prioridad")]]
    for i in sorted(papel, key=lambda i: i["papel_dias"] if i["papel_dias"] is not None else 99999):
        ant = i["ley_anterior"]
        dias = i["papel_dias"]
        color = "#DC3C3D" if dias is not None and dias < 90 else "#B97A00" if dias is not None and dias < 180 else "#0B1324"
        series = ant.get("series") or []
        if ant.get("chalecos"):
            chalecos = f"<b>Sí · {len(series)}</b><br/><font size='6.5' color='#4A5468'>N° serie: {escape(', '.join(series))}</font>"
        elif ant.get("chalecos") is False:
            chalecos = '<font color="#B42324"><b>No</b></font>'
        else:
            chalecos = '<font color="#8A93A6">Sin informar</font>'
        filas.append([P(f"<b>{escape(i['nombre'])}</b>", "cell"), P(fmt_fecha(ant.get("vencimiento")), "cellc"),
                      P(f'<font color="{color}"><b>{dias if dias is not None else "—"}</b></font>', "cellc"),
                      P(chalecos, "cell"),
                      barra(i["avance"], ancho=20 * mm, color=ESTADOS[i["estado"] if i["estado"] in ESTADOS else "en_curso"][1]),
                      pill(i["prioridad"])])
    h.append(tabla(filas, [44 * mm, 21 * mm, 12 * mm, ANCHO - 129 * mm, 32 * mm, 20 * mm]))
    return h


def personal(ds):
    alertas = [dict(a, instalacion=i["nombre"]) for i in ds["instalaciones"] for a in i.get("alertas", [])]
    k = ds["k"]
    h = [Banda(4, "Documentación del personal", f"{k['guardias']} guardias registrados"), Spacer(1, 2 * mm),
         P("Documentos de los guardias declarados en las directivas que están vencidos o vencen en los próximos 30 días. "
           "Un guardia con credencial OS10 vencida no puede figurar en una directiva presentada.", "lead"), Spacer(1, 3 * mm)]
    if not alertas:
        return h + [P("Sin documentos vencidos ni por vencer.", "small")]
    filas = [[cab("Guardia"), cab("Instalación"), cab("Documento"), cab("Vence"), cab("Situación")]]
    for a in sorted(alertas, key=lambda a: a["dias_restantes"]):
        dr = a["dias_restantes"]
        sit = (f'<font color="#DC3C3D"><b>Vencido hace {-dr} días</b></font>' if dr < 0
               else f'<font color="#B4561F"><b>Vence en {dr} días</b></font>' if dr <= 15 else f"Vence en {dr} días")
        filas.append([P(escape(a["persona"]), "cellb"), P(escape(a["instalacion"]), "cell"), P(escape(a["documento"]), "cell"),
                      P(fmt_fecha(a["fecha"]), "cellc"), P(sit, "cell")])
    h.append(tabla(filas, [42 * mm, 42 * mm, 40 * mm, 20 * mm, ANCHO - 144 * mm]))
    return h


def resumen_final(ds):
    h = [PageBreak(), Banda(5, "Resumen de pendientes por instalación", "Hoja de trabajo"), Spacer(1, 2 * mm),
         P("Lista accionable para la reunión de seguimiento: qué falta, quién lo resuelve, con qué urgencia y los comentarios "
           "registrados (en azul).", "lead"),
         Spacer(1, 3 * mm)]
    filas = [[cab("Prioridad"), cab("Instalación"), cab("Avance"), cab("Pendiente y comentarios"), cab("Responsables")]]
    # Las instalaciones sin iniciar y sin comentarios van agrupadas en una sola fila.
    sin_iniciar = [i for i in ds["instalaciones"] if i["estado_cartera"] == "sin_iniciar" and not i["comentario"]
                   and not i["notas"] and not i.get("notas_bloques") and not i["problemas"] and not i["guardias"]["vencidos"]]
    if len(sin_iniciar) > 1:
        filas.append([pill("critica"),
                      P(f"<b>{len(sin_iniciar)} instalaciones</b><br/><font size='6.5' color='#8A93A6'>Sin iniciar</font>", "cell"),
                      barra(0, ancho=13 * mm),
                      P("• Iniciar el levantamiento: los 7 bloques están pendientes<br/><font size='7' color='#4A5468'>"
                        + escape(", ".join(sorted(i["nombre"] for i in sin_iniciar))) + "</font>", "cell"),
                      P("Supervisor", "cell")])
    else:
        sin_iniciar = []
    for i in ds["instalaciones"]:
        if i in sin_iniciar:
            continue
        if i["acciones"]:
            pend = "<br/>".join(f"• {escape(a[1])}" for a in sorted(i["acciones"])[:6])
            if len(i["acciones"]) > 6:
                pend += f"<br/><font color='#8A93A6'>+ {len(i['acciones']) - 6} pendiente(s) más</font>"
        else:
            pend = '<font color="#0A7A1C">Sin pendientes</font>'
        comentarios = ([f"<b>General:</b> {escape(i['comentario'])}"] if i["comentario"] else []) + [
            f"<b>Bloque {escape(str(n))}:</b> {escape(t)}" for n, t in sorted(i.get("notas_bloques", {}).items())] + [
            f"<b>{escape(n['ubicacion'])}:</b> {escape(n['texto'])}" for n in i["notas"]]
        if i["problemas"]:
            comentarios.insert(0, "<font color='#B42324'><b>Rechazaría el portal:</b> " + escape("; ".join(
                f"{p['label']} ({p['mensaje']})" for p in i["problemas"])) + "</font>")
        if comentarios:
            pend += "<br/><font size='7' color='#1F4FD1'>" + "<br/>".join(comentarios[:5]) + "</font>"
        resp = sorted({r for a in i["acciones"] for r in a[2].replace(" / ", "/").split("/") if r})
        filas.append([pill(i["prioridad"]),
                      P(f"<b>{escape(i['nombre'])}</b><br/><font size='6.5' color='#8A93A6'>{ESTADOS[i['estado_cartera']][0]}</font>", "cell"),
                      barra(i["avance"], ancho=13 * mm, color=ESTADOS[i["estado_cartera"]][1]),
                      P(pend, "cell"), P(escape(", ".join(resp)) or "—", "cell")])
    h.append(tabla(filas, [18 * mm, 36 * mm, 24 * mm, ANCHO - 104 * mm, 26 * mm], extra=[("VALIGN", (0, 1), (-1, -1), "TOP")]))
    h += [Spacer(1, 5 * mm),
          P("Criterio de prioridad · <b>Crítica:</b> sin directiva vigente ni presentada y avance bajo 50%, o directiva vencida. "
            "<b>Alta:</b> sin respaldo vigente con avance de 50% o más, o directiva en papel que vence en 120 días o menos sin la "
            "nueva terminada. <b>Media:</b> con respaldo vigente pero con levantamiento incompleto o documentos del personal "
            "vencidos. <b>Baja:</b> presentada a SPD o sin pendientes.", "tiny")]
    return h


# ------------------------------------------------------------------ armado

def generar_pdf(ds, logo=None, marca_agua=None):
    if not ds["instalaciones"]:
        raise ValueError("No hay instalaciones activas para el informe.")
    analizar(ds)
    buffer = io.BytesIO()

    def pie(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(AZUL)
        canvas.rect(0, A4[1] - 3 * mm, A4[0], 3 * mm, fill=1, stroke=0)
        canvas.setFillColor(CELESTE)
        canvas.rect(A4[0] * 0.72, A4[1] - 3 * mm, A4[0] * 0.28, 3 * mm, fill=1, stroke=0)
        canvas.setFont("Helvetica", 6.8)
        canvas.setFillColor(TINTA3)
        canvas.drawString(15 * mm, 9 * mm, f"INOUT · Directivas de Funcionamiento · corte {fmt_fecha(ds['fecha_corte'])} · "
                                            f"generado por {ds.get('generado_por', 'INOUT')}")
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Página {doc.page}")
        if marca_agua:
            canvas.setFont("Helvetica-Bold", 60)
            canvas.setFillColor(colors.Color(0.85, 0.1, 0.1, alpha=0.06))
            canvas.translate(A4[0] / 2, A4[1] / 2)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, marca_agua)
        canvas.restoreState()

    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=13 * mm,
                            bottomMargin=16 * mm, title="Informe de Directivas de Funcionamiento", author="INOUT")
    historia = portada(ds, logo) + [PageBreak()] + panorama(ds) + [PageBreak()] + mapa_calor(ds) + [Spacer(1, 7 * mm)]
    historia += [CondPageBreak(90 * mm)] + ley_anterior(ds) + [Spacer(1, 7 * mm), CondPageBreak(60 * mm)] + personal(ds)
    historia += resumen_final(ds)
    doc.build(historia, onFirstPage=pie, onLaterPages=pie)
    return buffer.getvalue()


# ------------------------------------------------------------------ correo

def generar_html_correo(ds, url_admin=""):
    """Cuerpo del correo: tablas y colores en línea (compatible con Gmail/Outlook, sin SVG ni JS)."""
    if "k" not in ds:
        analizar(ds)
    k = ds["k"]
    color_hero = "#FF8A8A" if k["cumplimiento"] < 50 else "#FFC48A" if k["cumplimiento"] < 80 else "#7BE38A"
    font = "font-family:Arial,Helvetica,sans-serif;"

    segmentos = ""
    for clave, (etq, color, _) in sorted(ESTADOS.items(), key=lambda e: -e[1][2]):
        n = k["conteo"][clave]
        if n:
            segmentos += (f'<td width="{round(n / k["total"] * 100)}%" style="background:{color};height:18px;'
                          f'border-right:2px solid #fff;{font}font-size:11px;font-weight:bold;color:{texto_sobre(color)};'
                          f'text-align:center">{n}</td>')
    leyenda = " &nbsp; ".join(
        f'<span style="white-space:nowrap"><span style="display:inline-block;width:9px;height:9px;border-radius:2px;'
        f'background:{c}"></span> {e} ({k["conteo"][key]})</span>'
        for key, (e, c, _) in sorted(ESTADOS.items(), key=lambda e: -e[1][2]))

    def tile(valor, etq, color="#0B1324"):
        return (f'<td width="25%" style="padding:4px"><table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #E3E7EF;'
                f'border-radius:8px"><tr><td style="padding:12px;{font}"><div style="font-size:24px;font-weight:bold;color:{color}">'
                f'{valor}</div><div style="font-size:11px;color:#4A5468;margin-top:2px">{etq}</div></td></tr></table></td>')

    mensajes = "".join(
        f'<tr><td style="padding:8px 0;border-bottom:1px solid #EEF1F6;vertical-align:top;width:70px">'
        f'<span style="background:{PRIORIDADES[p][1]};color:{texto_sobre(PRIORIDADES[p][1])};{font}font-size:9px;font-weight:bold;'
        f'padding:3px 8px;border-radius:10px">{PRIORIDADES[p][0]}</span></td>'
        f'<td style="padding:8px 0;border-bottom:1px solid #EEF1F6;{font}font-size:13px;line-height:19px;color:#0B1324">{t}</td></tr>'
        for p, t in ds["mensajes"])

    filas = ""
    MAX_FILAS_CORREO = 20
    grupo = [i for i in ds["instalaciones"] if i["estado_cartera"] == "sin_iniciar" and not i["comentario"]]
    if len(grupo) > 1:
        nombres = ", ".join(sorted(i["nombre"] for i in grupo))
        filas += (f'<tr><td colspan="4" style="padding:9px 6px;border-bottom:1px solid #EEF1F6;{font}font-size:12px">'
                  f'<b>{len(grupo)} instalaciones sin iniciar</b> <span style="background:#DC3C3D;color:#fff;font-size:9px;'
                  f'font-weight:bold;padding:2px 7px;border-radius:10px">CRÍTICA</span><br>'
                  f'<span style="color:#8A93A6;font-size:11px">{escape(nombres)}</span></td></tr>')
    else:
        grupo = []
    resto = [i for i in ds["instalaciones"] if i not in grupo]
    for i in resto[:MAX_FILAS_CORREO]:
        etq, color, _ = ESTADOS[i["estado_cartera"]]
        pend = "; ".join(a[1] for a in sorted(i["acciones"])[:2]) or "Sin pendientes"
        filas += (
            f'<tr><td style="padding:7px 6px;border-bottom:1px solid #EEF1F6;{font}font-size:12px"><b>{escape(i["nombre"])}</b><br>'
            f'<span style="color:#8A93A6;font-size:11px">{escape(pend if len(pend) <= 110 else pend[:110].rsplit(" ", 1)[0] + "…")}</span></td>'
            f'<td style="padding:7px 6px;border-bottom:1px solid #EEF1F6;{font}font-size:11px;white-space:nowrap">'
            f'<span style="display:inline-block;width:8px;height:8px;border-radius:4px;background:{color}"></span> {etq}</td>'
            f'<td style="padding:7px 6px;border-bottom:1px solid #EEF1F6;width:110px"><table width="100%" cellpadding="0" cellspacing="0">'
            f'<tr><td style="background:#EEF2F7;border-radius:4px;height:8px"><div style="width:{max(i["avance"], 2)}%;'
            f'height:8px;border-radius:4px;background:{color}"></div></td><td width="34" style="{font}font-size:11px;'
            f'font-weight:bold;text-align:right">{i["avance"]}%</td></tr></table></td>'
            f'<td style="padding:7px 6px;border-bottom:1px solid #EEF1F6;text-align:center"><span style="background:'
            f'{PRIORIDADES[i["prioridad"]][1]};color:{texto_sobre(PRIORIDADES[i["prioridad"]][1])};{font}font-size:9px;'
            f'font-weight:bold;padding:3px 7px;border-radius:10px">{PRIORIDADES[i["prioridad"]][0]}</span></td></tr>')

    total_inst = len(resto)
    titulo_filas = f" · {MAX_FILAS_CORREO} MÁS URGENTES" if total_inst > MAX_FILAS_CORREO else ""
    resto_filas = (f'<div style="{font}font-size:12px;color:#4A5468;padding-top:8px">Y {total_inst - MAX_FILAS_CORREO} '
                   f'instalaciones más en el PDF adjunto.</div>' if total_inst > MAX_FILAS_CORREO else "")
    boton = (f'<a href="{url_admin}" style="display:inline-block;background:#1F4FD1;color:#fff;text-decoration:none;'
             f'{font}font-size:13px;font-weight:bold;padding:11px 20px;border-radius:8px">Abrir módulo de Directivas</a>'
             if url_admin else "")
    return f"""<!DOCTYPE html><html><body style="margin:0;padding:0;background:#EEF1F6">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#EEF1F6"><tr><td align="center" style="padding:24px 12px">
<table width="680" cellpadding="0" cellspacing="0" style="max-width:680px;background:#fff;border-radius:12px;overflow:hidden">
<tr><td style="background:#0F2A78;padding:28px 32px;{font}">
  <div style="font-size:11px;letter-spacing:1px;color:#8FB0FF;font-weight:bold">INFORME DE DIRECTIVAS · CORTE {fmt_fecha(ds['fecha_corte'])}</div>
  <table width="100%" cellpadding="0" cellspacing="0"><tr>
   <td style="{font}color:#fff;font-size:22px;font-weight:bold;line-height:28px;padding-top:8px">Estado de cumplimiento<br>de las instalaciones</td>
   <td align="right" style="{font}"><div style="font-size:46px;font-weight:bold;color:{color_hero};line-height:48px">{k['cumplimiento']}%</div>
   <div style="font-size:10px;color:#BFD0FF;font-weight:bold">COBERTURA NORMATIVA</div></td></tr></table>
  <div style="color:#D6E2FF;font-size:13px;line-height:19px;margin-top:10px">{k['respaldo']} de {k['total']} instalaciones con directiva
  vigente o presentada a la SPD · avance promedio del levantamiento {k['avance']}%.</div>
</td></tr>
<tr><td style="padding:20px 28px 4px 28px"><table width="100%" cellpadding="0" cellspacing="0"><tr>
{tile(len(k['expuestas']), 'Sin respaldo vigente', '#DC3C3D')}{tile(len(k['papel']), 'Vigentes ley anterior', '#0A8A1E')}
{tile(f"{k['enviadas']}/{k['total']}", 'Presentadas a SPD', '#1F4FD1')}{tile(k['docs_vencidos'], 'Docs. personal vencidos', '#DC3C3D' if k['docs_vencidos'] else '#0B1324')}
</tr></table></td></tr>
<tr><td style="padding:14px 32px 0 32px;{font}"><div style="font-size:11px;font-weight:bold;color:#1F4FD1;letter-spacing:.5px">ESTADO DE LA CARTERA</div>
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:8px;border-radius:5px;overflow:hidden"><tr>{segmentos}</tr></table>
<div style="font-size:11px;color:#4A5468;margin-top:7px;line-height:18px">{leyenda}</div></td></tr>
<tr><td style="padding:20px 32px 0 32px;{font}"><div style="font-size:11px;font-weight:bold;color:#1F4FD1;letter-spacing:.5px">LO QUE LA GERENCIA DEBE SABER</div>
<table width="100%" cellpadding="0" cellspacing="0">{mensajes}</table></td></tr>
<tr><td style="padding:20px 32px 0 32px;{font}"><div style="font-size:11px;font-weight:bold;color:#1F4FD1;letter-spacing:.5px">INSTALACIONES POR PRIORIDAD{titulo_filas}</div>
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:6px">{filas}</table>{resto_filas}</td></tr>
<tr><td style="padding:22px 32px 28px 32px;{font}font-size:12px;color:#4A5468;line-height:18px">
<b style="color:#0B1324">El informe completo va adjunto en PDF</b>: gráficos, mapa de brechas por bloque, directivas en papel,
documentos del personal, y resumen de pendientes y comentarios por instalación.<br><br>{boton}</td></tr>
<tr><td style="background:#F4F6FA;padding:14px 32px;{font}font-size:10px;color:#8A93A6">Enviado desde INOUT por {escape(ds.get('generado_por', ''))}.
Información interna, no reenviar fuera de la empresa.</td></tr>
</table></td></tr></table></body></html>"""


# ------------------------------------------------------------------ datos desde la base

LOGO = __import__("pathlib").Path(__file__).parent / "recursos" / "logo.png"
DIAS_ALERTA_PERSONAL = 30


def _corto(usuario):
    if not usuario:
        return ""
    inicial = (usuario.nombres or " ")[0]
    return f"{inicial}. {(usuario.apellidos or '').split(' ')[0]}".strip(". ").strip()


def _faltan(bloque, datos, guardias, avance):
    """Etiquetas de lo que falta en un bloque ya empezado (vacío si no se ha empezado: se informa «sin iniciar»)."""
    from .schema import _vacio, campo_aplica, guardia_completo

    if avance["completados"] == 0:
        return []
    tipo = bloque["tipo"]
    if tipo == "campos":
        datos_bloque = datos.get(bloque["key"]) or {}
        return [c["label"] for c in bloque["campos"]
                if c["obligatorio"] and campo_aplica(c, datos_bloque) and _vacio(datos_bloque.get(c["key"]))]
    if tipo == "personal":
        n = sum(1 for g in guardias if not guardia_completo(g))
        return [f"{n} guardia(s) con datos incompletos"] if n else []
    if tipo == "externa":
        datos_bloque = datos.get("externa") or {}
        return [s["label"] for s in bloque["servicios"]
                if any(_vacio((datos_bloque.get(s["key"]) or {}).get(c["key"])) for c in bloque["columnas"])]
    if tipo == "vulnerabilidades":
        n = sum(1 for f in (datos.get("vulnerabilidades") or [])
                if not _vacio(f.get("vulnerabilidad")) and _vacio(f.get("medida")))
        return [f"{n} vulnerabilidad(es) sin medida"] if n else []
    return []


def _ubicacion_nota(clave, guardias_por_id):
    from .schema import BLOQUES_POR_KEY, CAMPOS_GUARDIA

    partes = clave.split(".")
    if partes[0] == "guardia" and len(partes) >= 2:
        guardia = guardias_por_id.get(int(partes[1])) if partes[1].isdigit() else None
        campo = dict(CAMPOS_GUARDIA).get(partes[2], partes[2]) if len(partes) > 2 else ""
        nombre = guardia.nombre_completo if guardia else "guardia"
        return f"4 · {nombre}" + (f" · {campo}" if campo else "")
    bloque = BLOQUES_POR_KEY.get(partes[0])
    if not bloque:
        return clave
    etiqueta = ""
    if len(partes) > 1:
        campos = {c["key"]: c["label"] for c in bloque.get("campos", [])}
        servicios = {s["key"]: s["label"] for s in bloque.get("servicios", [])}
        etiqueta = campos.get(partes[1]) or servicios.get(partes[1]) or partes[1]
    return f"{bloque['numero']} · {etiqueta}" if etiqueta else f"Bloque {bloque['numero']}"


def construir_dataset(usuario=None):
    from django.db.models import Max

    from instalacion.models import Instalacion

    from .alertas import hoy, vencimientos
    from .models import Directiva
    from .schema import BLOQUES, calcular_progreso, guardia_completo, validar

    corte = hoy()
    directivas = {
        d.instalacion_id: d for d in Directiva.objects.select_related("supervisor")
        .prefetch_related("guardias", "protocolos").annotate(ultima=Max("actividad__creado_en"))
    }
    docs = {}
    for item in vencimientos(Directiva.objects.filter(instalacion__activa=True)):
        if item["guardia_id"]:
            docs.setdefault(item["directiva_id"], []).append(item)

    instalaciones = []
    for inst in Instalacion.objects.filter(activa=True).order_by("nombre"):
        d = directivas.get(inst.id)
        datos = (d.datos or {}) if d else {}
        guardias = list(d.guardias.all()) if d else []
        progreso = calcular_progreso(datos, guardias)
        bloques = []
        for bloque, avance in zip(BLOQUES, progreso["bloques"]):
            bloques.append({**avance, "responsable": bloque.get("responsable", ""),
                            "faltan": _faltan(bloque, datos, guardias, avance)})
        if not d or progreso["total"] == 0:
            estado = "sin_iniciar"
        elif d.enviada_en:
            estado = "enviada"
        else:
            estado = "lista" if progreso["total"] == 100 else "en_curso"
        docs_inst = docs.get(d.id, []) if d else []
        guardias_por_id = {g.id: g for g in guardias}
        notas, notas_bloques = [], {}
        numero_bloque = {b["key"]: b["numero"] for b in BLOQUES}
        for clave, texto in sorted(((d.notas or {}) if d else {}).items()):
            if clave.startswith("bloque."):
                notas_bloques[str(numero_bloque.get(clave.split(".", 1)[1], clave))] = texto
            else:
                notas.append({"ubicacion": _ubicacion_nota(clave, guardias_por_id), "texto": texto})
        general = datos.get("general") or {}
        instalaciones.append({
            "nombre": inst.nombre, "zona": inst.zona or "", "comuna": general.get("comuna") or inst.comuna or "",
            "supervisor": _corto(d.supervisor) if d else "", "estado": estado, "avance": progreso["total"],
            "vencida": bool(d and d.fecha_vencimiento and d.fecha_vencimiento < corte),
            "bloques": bloques, "comentario": (d.comentario if d else "") or "", "notas": notas,
            "notas_bloques": notas_bloques,
            "problemas": [{"label": p["label"], "mensaje": p["mensaje"]} for p in validar(datos, guardias)],
            "guardias": {
                "total": len(guardias), "completos": sum(1 for g in guardias if guardia_completo(g)),
                "vencidos": sum(1 for x in docs_inst if x["dias_restantes"] < 0),
                "criticos": sum(1 for x in docs_inst if 0 <= x["dias_restantes"] <= 15),
            },
            "alertas": [{"persona": x["persona"], "documento": x["documento_label"], "dias_restantes": x["dias_restantes"],
                         "fecha": x["fecha_vencimiento"]} for x in docs_inst if x["dias_restantes"] <= DIAS_ALERTA_PERSONAL],
            "ley_anterior": {"vencimiento": d.ley_anterior_vencimiento, "chalecos": d.chalecos_anticorte,
                             "series": list(d.chalecos_series or [])} if d and d.ley_anterior else None,
            "protocolos": len(d.protocolos.all()) if d else 0,
            "enviada_en": d.enviada_en.date() if d and d.enviada_en else None,
            "ultima_actividad": fmt_fecha(d.ultima.date()) if d and d.ultima else "—",
        })
    nombre = f"{getattr(usuario, 'nombres', '')} {getattr(usuario, 'apellidos', '')}".strip() if usuario else ""
    return {"fecha_corte": corte, "generado_por": nombre or getattr(usuario, "username", "") or "INOUT",
            "instalaciones": instalaciones}


def informe_pdf(usuario=None):
    ds = construir_dataset(usuario)
    return ds, generar_pdf(ds, logo=str(LOGO) if LOGO.exists() else None)

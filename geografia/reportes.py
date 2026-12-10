"""Anexo de servicios de emergencia para la Directiva de Funcionamiento y exportaciones.

El documento es una herramienta de apoyo: no garantiza la aprobación de la Directiva ante la SPD.
"""
import io
import json
import math
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont

from .constantes import NUMEROS_NACIONALES, PENDIENTE_VERIFICACION
from .geo import normalizar

LOGO = Path(__file__).parent / "recursos" / "logo.png"


def _fuente_png(tamano, negrita=False):
    """Vera (incluida en ReportLab) tiene tildes y ñ; la fuente por defecto de Pillow no."""
    import reportlab

    ruta = Path(reportlab.__file__).parent / "fonts" / ("VeraBd.ttf" if negrita else "Vera.ttf")
    try:
        return ImageFont.truetype(str(ruta), tamano)
    except OSError:
        return ImageFont.load_default(size=tamano)
COLORES = {
    "instalacion": (31, 79, 209), "carabineros": (22, 101, 52), "pdi": (30, 58, 138), "bomberos": (220, 38, 38),
    "salud": (219, 39, 119), "samu": (234, 88, 12), "seguridad_municipal": (124, 58, 237), "mutualidad": (13, 148, 136),
}
ETIQUETAS_CATEGORIA = {
    "carabineros": "Carabineros", "pdi": "PDI", "bomberos": "Bomberos", "salud": "Salud / urgencia",
    "samu": "SAMU", "seguridad_municipal": "Seguridad municipal", "mutualidad": "Mutualidad",
}
AVISO_LEGAL = (
    "Documento de apoyo generado por INOUT a partir de fuentes públicas oficiales. No reemplaza la validación "
    "con las instituciones ni garantiza la aprobación de la Directiva de Funcionamiento ante la Subsecretaría de "
    "Prevención del Delito. Las distancias y tiempos son estimaciones de desplazamiento y no tiempos garantizados "
    "de respuesta. Referencia normativa: Ley N° 21.659 sobre Seguridad Privada y artículo 92 del D.S. N° 209."
)


def servicios_incluidos(ficha_datos, seleccion=None):
    servicios = ficha_datos["servicios"]
    if seleccion is not None:
        ids = {int(i) for i in seleccion}
        return [s for s in servicios if s["id"] in ids]
    return [s for s in servicios if s.get("incluir")]


def _fuentes(ficha_datos, servicios):
    nombres = {s["fuente"] for s in servicios}
    if ficha_datos.get("cuadrante"):
        nombres.add(ficha_datos["cuadrante"]["fuente"])
    return sorted(nombres)


def _distancia(s):
    partes = [f"{s['distancia_km']:.1f} km lineal"] if s.get("distancia_km") is not None else []
    if s.get("ruta_km") is not None:
        partes.append(f"{s['ruta_km']:.1f} km por ruta · {s['ruta_min']:.0f} min aprox.")
    return " · ".join(partes) or "—"


# ---------------------------------------------------------------- plano (PNG)

def plano_png(ficha_datos, servicios, geometria_cuadrante=None, ancho=1200, alto=800):
    """Plano esquemático sin cartografía base: cuadrante, instalación y servicios seleccionados."""
    lat0, lon0 = ficha_datos["latitud"], ficha_datos["longitud"]
    puntos = [(lat0, lon0)] + [(s["latitud"], s["longitud"]) for s in servicios]
    anillos = []
    if geometria_cuadrante:
        coords = geometria_cuadrante["coordinates"]
        poligonos = coords if geometria_cuadrante["type"] == "MultiPolygon" else [coords]
        anillos = [p[0] for p in poligonos]
        puntos += [(y, x) for anillo in anillos for x, y in anillo]
    k = math.cos(math.radians(lat0))
    xs = [lon * k for _, lon in puntos]
    ys = [lat for lat, _ in puntos]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    margen = 70
    escala = min((ancho - 2 * margen) / max(maxx - minx, 1e-4), (alto - 2 * margen - 60) / max(maxy - miny, 1e-4))

    def xy(lat, lon):
        x = margen + (lon * k - minx) * escala + ((ancho - 2 * margen) - (maxx - minx) * escala) / 2
        y = alto - margen - 60 - (lat - miny) * escala - ((alto - 2 * margen - 60) - (maxy - miny) * escala) / 2
        return x, y

    imagen = Image.new("RGB", (ancho, alto), (246, 248, 252))
    dibujo = ImageDraw.Draw(imagen, "RGBA")
    fuente = _fuente_png(17, negrita=True)
    fuente_chica = _fuente_png(14)

    def etiqueta(x, y, texto, color, letra):
        # A la izquierda del punto si no cabe a la derecha.
        ancho_texto = dibujo.textlength(texto, font=letra)
        if x + 14 + ancho_texto > ancho - 10:
            dibujo.text((x - 14, y), texto, fill=color, font=letra, anchor="rm")
        else:
            dibujo.text((x + 14, y), texto, fill=color, font=letra, anchor="lm")
    for anillo in anillos:
        dibujo.polygon([xy(y, x) for x, y in anillo], fill=(31, 79, 209, 40), outline=(31, 79, 209, 255), width=3)
    if ficha_datos.get("cuadrante") and anillos:
        # Rótulo en la parte superior del polígono para no tapar la instalación.
        anillo = max(anillos, key=len)
        alto_lat = max(y for _, y in anillo)
        cx = sum(x for x, _ in anillo) / len(anillo)
        px, py = xy(alto_lat, cx)
        dibujo.text((px, py + 22), f"Cuadrante {ficha_datos['cuadrante']['numero']}", fill=(31, 79, 209), font=fuente, anchor="mm")
    for s in servicios:
        x, y = xy(s["latitud"], s["longitud"])
        color = COLORES.get(s["categoria"], (80, 80, 80))
        dibujo.line([xy(lat0, lon0), (x, y)], fill=color + (90,), width=2)
        dibujo.ellipse([x - 9, y - 9, x + 9, y + 9], fill=color, outline=(255, 255, 255), width=2)
        etiqueta(x, y, s["nombre"][:40], (30, 30, 30), fuente_chica)
    x, y = xy(lat0, lon0)
    dibujo.regular_polygon((x, y, 14), 4, rotation=45, fill=COLORES["instalacion"], outline=(255, 255, 255))
    nombre = ficha_datos["instalacion"]["nombre"][:40]
    caja = dibujo.textbbox((x, y + 28), nombre, font=fuente, anchor="mm")
    dibujo.rounded_rectangle([caja[0] - 6, caja[1] - 4, caja[2] + 6, caja[3] + 4], radius=6, fill=(255, 255, 255, 235))
    dibujo.text((x, y + 28), nombre, fill=COLORES["instalacion"], font=fuente, anchor="mm")
    # Barra de escala de 1 km (o 500 m si el plano es pequeño) y norte.
    km_px = escala / 111.32
    largo_km = 1 if km_px * 1 < ancho / 3 else 0.5
    dibujo.line([(margen, alto - 40), (margen + km_px * largo_km, alto - 40)], fill=(30, 30, 30), width=4)
    dibujo.text((margen, alto - 32), f"{largo_km:g} km", fill=(30, 30, 30), font=fuente_chica)
    dibujo.polygon([(ancho - 50, 30), (ancho - 60, 60), (ancho - 40, 60)], fill=(30, 30, 30))
    dibujo.text((ancho - 50, 72), "N", fill=(30, 30, 30), font=fuente, anchor="mm")
    # Leyenda
    categorias = sorted({s["categoria"] for s in servicios})
    lx = ancho - 260
    ly = alto - 40 - 24 * (len(categorias) + 1)
    dibujo.rectangle([lx - 12, ly - 12, ancho - 20, alto - 20], fill=(255, 255, 255, 230), outline=(210, 215, 225))
    dibujo.regular_polygon((lx + 6, ly + 8, 8), 4, rotation=45, fill=COLORES["instalacion"])
    dibujo.text((lx + 22, ly), "Instalación", fill=(30, 30, 30), font=fuente_chica)
    for i, categoria in enumerate(categorias, start=1):
        dibujo.ellipse([lx, ly + 24 * i + 2, lx + 12, ly + 24 * i + 14], fill=COLORES.get(categoria, (80, 80, 80)))
        dibujo.text((lx + 22, ly + 24 * i), ETIQUETAS_CATEGORIA.get(categoria, categoria), fill=(30, 30, 30), font=fuente_chica)
    dibujo.text((margen, 20), "Plano esquemático de ubicación (sin cartografía base)", fill=(90, 90, 90), font=fuente_chica)
    salida = io.BytesIO()
    imagen.save(salida, format="PNG")
    return salida.getvalue()


# ---------------------------------------------------------------- PDF

def anexo_pdf(ficha_datos, servicios, geometria_cuadrante=None, emitido_por=""):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    salida = io.BytesIO()
    doc = SimpleDocTemplate(salida, pagesize=A4, leftMargin=1.6 * cm, rightMargin=1.6 * cm, topMargin=1.4 * cm, bottomMargin=1.4 * cm,
                            title=f"Anexo servicios de emergencia - {ficha_datos['instalacion']['nombre']}", author="INOUT")
    estilos = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=estilos["Heading1"], fontSize=15, textColor=colors.HexColor("#0f1b3d"), spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=estilos["Heading2"], fontSize=11.5, textColor=colors.HexColor("#1f4fd1"), spaceBefore=10, spaceAfter=4)
    normal = ParagraphStyle("n", parent=estilos["BodyText"], fontSize=8.8, leading=11.5)
    chico = ParagraphStyle("c", parent=normal, fontSize=7.4, leading=9.5, textColor=colors.HexColor("#555f73"))
    estilo_tabla = TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eefd")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#1a3ea6")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d5d9e0")), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ])
    P = lambda t, e=normal: Paragraph(escape(str(t if t not in (None, "") else "—")), e)  # noqa: E731

    historia = []
    if LOGO.exists():
        historia.append(RLImage(str(LOGO), width=4.2 * cm, height=1.2 * cm, kind="proportional", hAlign="LEFT"))
    historia += [Spacer(1, 6), Paragraph("Anexo · Servicios de emergencia y jurisdicción policial", h1),
                 P(f"Directiva de Funcionamiento · Instalación {ficha_datos['instalacion']['nombre']}")]

    historia.append(Paragraph("1. Identificación de la instalación", h2))
    cuadrante = ficha_datos.get("cuadrante") or {}
    filas = [
        ["Instalación", ficha_datos["instalacion"]["nombre"]],
        ["Dirección", ficha_datos.get("direccion")],
        ["Comuna / Región", f"{ficha_datos.get('comuna') or '—'} / {ficha_datos.get('region') or '—'}"],
        ["Coordenadas (WGS84)", f"{ficha_datos['latitud']:.6f}, {ficha_datos['longitud']:.6f}"
         + (" · verificadas" if ficha_datos.get("coordenadas_verificadas") else " · sin verificar en terreno")],
        ["Cuadrante", f"N° {cuadrante['numero']}" + (f" · {cuadrante['descripcion']}" if cuadrante.get("descripcion")
                                                      and normalizar(cuadrante["descripcion"]) != normalizar(f"Cuadrante {cuadrante['numero']}") else "")
         + (f" · {cuadrante['tipo']}" if cuadrante.get("tipo") else "") if cuadrante
         else ("Sin cobertura de cuadrantes en la fuente" if ficha_datos.get("sin_cobertura_cuadrante") else "Pendiente de validación")],
        ["Unidad jurisdiccional", (ficha_datos.get("unidad_jurisdiccional") or {}).get("nombre") or cuadrante.get("unidad") or PENDIENTE_VERIFICACION],
        ["Prefectura", cuadrante.get("prefectura")],
        ["Teléfono del cuadrante", cuadrante.get("telefono") or PENDIENTE_VERIFICACION],
        ["Cuartel más cercano", (ficha_datos.get("unidad_cercana") or {}).get("nombre")],
    ]
    tabla = Table([[P(a, chico), P(b)] for a, b in filas], colWidths=[4.6 * cm, 12.6 * cm])
    tabla.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d5d9e0")),
                               ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f6f7f9"))]))
    historia.append(tabla)
    if ficha_datos.get("unidad_jurisdiccional") and ficha_datos.get("unidad_cercana") \
            and ficha_datos["unidad_jurisdiccional"]["id"] != ficha_datos["unidad_cercana"]["id"]:
        historia.append(P("La unidad jurisdiccional y el cuartel físicamente más cercano son unidades distintas.", chico))

    historia.append(Paragraph("2. Plano de ubicación", h2))
    historia.append(RLImage(io.BytesIO(plano_png(ficha_datos, servicios, geometria_cuadrante)), width=17.2 * cm, height=11.4 * cm))

    historia.append(Paragraph("3. Servicios de emergencia seleccionados", h2))
    filas = [["Institución", "Dirección", "Teléfono", "Emergencia", "Distancia / tiempo", "Fuente"]]
    for s in servicios:
        filas.append([P(f"{s['nombre']} ({ETIQUETAS_CATEGORIA.get(s['categoria'], s['categoria'])})"), P(s["direccion"]),
                      P(s["telefono"]), P(s.get("telefono_emergencia")), P(_distancia(s)), P(s["fuente"], chico)])
    tabla = Table(filas, colWidths=[4.2 * cm, 3.8 * cm, 2.3 * cm, 1.6 * cm, 2.9 * cm, 2.4 * cm], repeatRows=1)
    tabla.setStyle(estilo_tabla)
    historia.append(tabla)

    historia.append(Paragraph("4. Números nacionales", h2))
    filas = [["Número", "Institución", "Uso"]] + [[n["numero"], n["institucion"], "Emergencias" if n["tipo"] == "emergencia" else "Informaciones (no emergencias)"] for n in NUMEROS_NACIONALES]
    tabla = Table(filas, colWidths=[2.2 * cm, 7 * cm, 8 * cm])
    tabla.setStyle(estilo_tabla)
    historia.append(tabla)

    historia.append(Paragraph("5. Fuentes, validación y observaciones", h2))
    historia.append(P("Fuentes: " + "; ".join(_fuentes(ficha_datos, servicios))))
    if cuadrante:
        historia.append(P(f"Delimitación del cuadrante: año informado {cuadrante.get('anio') or 's/i'}"
                          + (f", vigencia {cuadrante['vigencia']}" if cuadrante.get("vigencia") else "")
                          + ". La fecha de publicación de la capa no acredita la vigencia actual de las delimitaciones.", chico))
    historia.append(P(f"Generado: {_fecha(ficha_datos.get('generado_en'))} · Validado: {_fecha(ficha_datos.get('validado_en')) or 'pendiente'}"
                      f"{' por ' + ficha_datos['validado_por'] if ficha_datos.get('validado_por') else ''}"))
    if ficha_datos.get("observaciones"):
        historia.append(P(f"Observaciones: {ficha_datos['observaciones']}"))
    historia += [Spacer(1, 8), P(f"Emitido el {timezone.localtime().strftime('%d-%m-%Y %H:%M')}{' por ' + emitido_por if emitido_por else ''}.", chico),
                 Spacer(1, 4), P(AVISO_LEGAL, chico)]
    doc.build(historia)
    return salida.getvalue()


def _fecha(valor):
    if not valor:
        return ""
    if isinstance(valor, str):
        valor = datetime.fromisoformat(valor)
    return timezone.localtime(valor).strftime("%d-%m-%Y %H:%M")


# ---------------------------------------------------------------- Excel, Word, GeoJSON, KML

def directorio_excel(ficha_datos, servicios):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    libro = Workbook()
    hoja = libro.active
    hoja.title = "Directorio de emergencias"
    hoja.append([f"Directorio de emergencias · {ficha_datos['instalacion']['nombre']}"])
    hoja["A1"].font = Font(bold=True, size=13)
    hoja.append([f"{ficha_datos.get('direccion') or ''} · {ficha_datos.get('comuna') or ''}"])
    hoja.append([])
    encabezado = ["Categoría", "Nombre", "Institución", "Dirección", "Comuna", "Teléfono", "Número de emergencia",
                  "Distancia lineal (km)", "Ruta (km)", "Tiempo estimado (min)", "Latitud", "Longitud", "Fuente", "Estado"]
    hoja.append(encabezado)
    for celda in hoja[4]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1F4FD1")
    for s in servicios:
        hoja.append([ETIQUETAS_CATEGORIA.get(s["categoria"], s["categoria"]), s["nombre"], s["institucion"], s["direccion"],
                     s["comuna"], s["telefono"], s.get("telefono_emergencia"), s.get("distancia_km"), s.get("ruta_km"),
                     s.get("ruta_min"), s["latitud"], s["longitud"], s["fuente"], s["estado_verificacion"]])
    hoja.append([])
    hoja.append(["Números nacionales"])
    for n in NUMEROS_NACIONALES:
        hoja.append([n["numero"], n["institucion"], "Emergencias" if n["tipo"] == "emergencia" else "Informaciones"])
    for col, ancho in zip("ABCDEFGHIJKLMN", [16, 40, 30, 34, 18, 22, 12, 12, 10, 12, 12, 12, 34, 14]):
        hoja.column_dimensions[col].width = ancho
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()


def anexo_word(ficha_datos, servicios, geometria_cuadrante=None):
    from docx import Document
    from docx.shared import Cm, Pt

    documento = Document()
    estilo = documento.styles["Normal"]
    estilo.font.name = "Calibri"
    estilo.font.size = Pt(10)
    if LOGO.exists():
        documento.add_picture(str(LOGO), width=Cm(4.2))
    documento.add_heading("Anexo · Servicios de emergencia y jurisdicción policial", level=1)
    documento.add_paragraph(f"Instalación: {ficha_datos['instalacion']['nombre']}")
    cuadrante = ficha_datos.get("cuadrante") or {}
    for etiqueta, valor in [
        ("Dirección", ficha_datos.get("direccion")), ("Comuna", ficha_datos.get("comuna")), ("Región", ficha_datos.get("region")),
        ("Coordenadas", f"{ficha_datos['latitud']:.6f}, {ficha_datos['longitud']:.6f}"),
        ("Cuadrante", cuadrante.get("numero") or "Pendiente de validación"),
        ("Unidad jurisdiccional", (ficha_datos.get("unidad_jurisdiccional") or {}).get("nombre") or cuadrante.get("unidad") or PENDIENTE_VERIFICACION),
        ("Teléfono del cuadrante", cuadrante.get("telefono") or PENDIENTE_VERIFICACION),
    ]:
        documento.add_paragraph(f"{etiqueta}: {valor or '—'}")
    documento.add_picture(io.BytesIO(plano_png(ficha_datos, servicios, geometria_cuadrante)), width=Cm(16))
    documento.add_heading("Servicios de emergencia", level=2)
    tabla = documento.add_table(rows=1, cols=5)
    tabla.style = "Light Grid Accent 1"
    for celda, texto in zip(tabla.rows[0].cells, ["Institución", "Dirección", "Teléfono", "Emergencia", "Distancia"]):
        celda.text = texto
    for s in servicios:
        fila = tabla.add_row().cells
        for celda, texto in zip(fila, [s["nombre"], s["direccion"], s["telefono"], s.get("telefono_emergencia") or "", _distancia(s)]):
            celda.text = str(texto or "—")
    documento.add_heading("Números nacionales", level=2)
    for n in NUMEROS_NACIONALES:
        documento.add_paragraph(f"{n['numero']} · {n['institucion']}" + (" (informaciones, no emergencias)" if n["tipo"] != "emergencia" else ""))
    documento.add_paragraph("Fuentes: " + "; ".join(_fuentes(ficha_datos, servicios)))
    documento.add_paragraph(AVISO_LEGAL).runs[0].font.size = Pt(8)
    salida = io.BytesIO()
    documento.save(salida)
    return salida.getvalue()


def exportar_geojson(ficha_datos, servicios, geometria_cuadrante=None):
    features = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [ficha_datos["longitud"], ficha_datos["latitud"]]},
                 "properties": {"tipo": "instalacion", "nombre": ficha_datos["instalacion"]["nombre"], "direccion": ficha_datos.get("direccion")}}]
    if geometria_cuadrante:
        features.append({"type": "Feature", "geometry": geometria_cuadrante,
                         "properties": {"tipo": "cuadrante", **{k: v for k, v in (ficha_datos.get("cuadrante") or {}).items() if k != "id"}}})
    for s in servicios:
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [s["longitud"], s["latitud"]]},
                         "properties": {"tipo": "servicio", **{k: v for k, v in s.items() if k not in {"latitud", "longitud"}}}})
    return json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False, default=str).encode()


def exportar_kml(ficha_datos, servicios, geometria_cuadrante=None):
    def placemark(nombre, descripcion, geometria_kml):
        return f"<Placemark><name>{escape(nombre)}</name><description>{escape(descripcion or '')}</description>{geometria_kml}</Placemark>"

    def punto_kml(lat, lon):
        return f"<Point><coordinates>{lon},{lat}</coordinates></Point>"

    partes = [placemark(ficha_datos["instalacion"]["nombre"], ficha_datos.get("direccion"), punto_kml(ficha_datos["latitud"], ficha_datos["longitud"]))]
    if geometria_cuadrante:
        coords = geometria_cuadrante["coordinates"]
        poligonos = coords if geometria_cuadrante["type"] == "MultiPolygon" else [coords]
        cuerpo = "".join(
            "<Polygon><outerBoundaryIs><LinearRing><coordinates>"
            + " ".join(f"{x},{y}" for x, y in p[0]) + "</coordinates></LinearRing></outerBoundaryIs></Polygon>" for p in poligonos)
        partes.append(placemark(f"Cuadrante {(ficha_datos.get('cuadrante') or {}).get('numero', '')}", (ficha_datos.get("cuadrante") or {}).get("unidad"),
                                f"<MultiGeometry>{cuerpo}</MultiGeometry>"))
    for s in servicios:
        partes.append(placemark(s["nombre"], f"{s['direccion']} · Tel: {s['telefono']}", punto_kml(s["latitud"], s["longitud"])))
    kml = ('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
           f"<name>{escape(ficha_datos['instalacion']['nombre'])}</name>{''.join(partes)}</Document></kml>")
    return kml.encode()


FORMATOS = {
    "pdf": ("application/pdf", "pdf"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
    "png": ("image/png", "png"),
    "geojson": ("application/geo+json", "geojson"),
    "kml": ("application/vnd.google-earth.kml+xml", "kml"),
}


def generar(formato, ficha_datos, servicios, geometria_cuadrante=None, emitido_por=""):
    if ficha_datos.get("latitud") is None:
        raise ValueError("La instalación aún no tiene coordenadas: analízala primero.")
    if formato == "pdf":
        return anexo_pdf(ficha_datos, servicios, geometria_cuadrante, emitido_por)
    if formato == "xlsx":
        return directorio_excel(ficha_datos, servicios)
    if formato == "docx":
        return anexo_word(ficha_datos, servicios, geometria_cuadrante)
    if formato == "png":
        return plano_png(ficha_datos, servicios, geometria_cuadrante)
    if formato == "geojson":
        return exportar_geojson(ficha_datos, servicios, geometria_cuadrante)
    if formato == "kml":
        return exportar_kml(ficha_datos, servicios, geometria_cuadrante)
    raise ValueError(f"Formato no soportado: {formato}")

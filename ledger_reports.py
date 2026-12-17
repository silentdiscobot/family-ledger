"""Printable Chinese reports with the same columns and totals in both formats."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import os

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.pdfgen import canvas

from ledger_files import COLUMNS, KINDS, fields, printable


NAVY = "163D59"
TEAL = "087E78"
MUTED = "476779"
STRIPE = "EEF6FA"
WIDTHS = (12, 6, 14, 10, 12, 12, 9, 25)


def report_rows(records):
    for tx in records:
        row = fields(tx)
        row.update(type=KINDS[tx["type"]], amount=f'{tx["amount"]:,.2f}')
        yield [printable(row[key]) or "—" for key in COLUMNS]


def summary(records):
    totals = dict.fromkeys(KINDS, 0)
    for tx in records:
        totals[tx["type"]] += round(tx["amount"] * 100)
    return (f'共 {len(records)} 笔    收入 {totals["income"]/100:,.2f} 元    '
            f'支出 {totals["expense"]/100:,.2f} 元    '
            f'结余 {(totals["income"]-totals["expense"])/100:,.2f} 元    '
            f'转账 {totals["transfer"]/100:,.2f} 元')


@lru_cache(maxsize=1)
def pdf_font():
    for path in (os.getenv("LEDGER_PDF_FONT"), "C:/Windows/Fonts/msyh.ttc",
                 "C:/Windows/Fonts/simhei.ttf", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
                 "/usr/share/fonts/truetype/arphic/uming.ttc", "/System/Library/Fonts/STHeiti Light.ttc"):
        if path and Path(path).is_file():
            try:
                pdfmetrics.registerFont(TTFont("LedgerChinese", path))
                return "LedgerChinese"
            except TTFError:
                continue
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    return "STSong-Light"


def wrap(text, width, font, size):
    """Wrap Chinese and unbroken identifiers using the actual PDF glyph widths."""
    lines = []
    for paragraph in text.expandtabs(2).splitlines() or [""]:
        line = ""
        used = 0
        for char in paragraph:
            advance = pdfmetrics.stringWidth(char, font, size)
            if line and used + advance > width:
                lines.append(line)
                line, used = "", 0
            line += char
            used += advance
        lines.append(line)
    return lines


def export_pdf(records, title):
    title = printable(title)
    out = BytesIO()
    font = pdf_font()
    width, height = landscape(A4)
    pdf = canvas.Canvas(out, pagesize=(width, height), initialFontName=font)
    pdf.setTitle(title)
    margin = 32
    inner = width - margin * 2
    widths = [inner * n / 100 for n in WIDTHS]
    totals = summary(records)

    def draw(text, x, y, size=9, color=NAVY, right=False):
        pdf.setFillColor("#" + color)
        pdf.setFont(font, size)
        (pdf.drawRightString if right else pdf.drawString)(x, y, text)

    def new_page():
        y = height - 42
        for line in wrap(title, inner, font, 17):
            draw(line, margin, y, 17)
            y -= 23
        draw(totals, margin, y, 10, TEAL)
        draw(f"第 {pdf.getPageNumber()} 页", width - margin, 22, 9, MUTED, True)
        pdf.setFillColor("#" + NAVY)
        pdf.rect(margin, y - 40, inner, 26, stroke=0, fill=1)
        x = margin
        for key, w in zip(COLUMNS, widths):
            draw(COLUMNS[key], x + (w - 6 if key == "amount" else 6), y - 31, 9, "FFFFFF", key == "amount")
            x += w
        return y - 40

    y = new_page()
    for number, row in enumerate(report_rows(records)):
        cells = [wrap(text, w - 12, font, 9) for text, w in zip(row, widths)]
        size = max(map(len, cells))
        start = 0
        while start < size:
            room = int((y - 48) // 14)
            if room < 1 or (start == 0 and size > room and size <= 28):
                pdf.showPage()
                y = new_page()
                room = int((y - 48) // 14)
            count = min(room, size - start)
            depth = count * 14 + 10
            if number % 2 == 0:
                pdf.setFillColor("#" + STRIPE)
                pdf.rect(margin, y - depth, inner, depth, stroke=0, fill=1)
            x = margin
            for index, (lines, w) in enumerate(zip(cells, widths)):
                for offset, line in enumerate(lines[start:start+count]):
                    draw(line, x + (w - 6 if index == 2 else 6), y - 15 - offset * 14, right=index == 2)
                x += w
            y -= depth
            start += count
    pdf.save()
    return out.getvalue()


def export_word(records, title):
    title = printable(title)
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Mm(297), Mm(210)
    section.left_margin = section.right_margin = Mm(13)
    section.top_margin = section.bottom_margin = Mm(16)
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    style.font.size = Pt(10)
    style.font.color.rgb = RGBColor.from_string(NAVY)
    style.paragraph_format.space_before = style.paragraph_format.space_after = Pt(4)
    doc.core_properties.title = title
    heading = doc.add_paragraph().add_run(title)
    heading.bold, heading.font.size = True, Pt(18)
    doc.add_paragraph().add_run(summary(records)).font.color.rgb = RGBColor.from_string(TEAL)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("第 ")
    page = OxmlElement("w:fldSimple")
    page.set(qn("w:instr"), "PAGE")
    footer._p.append(page)
    footer.add_run(" 页")
    table = doc.add_table(rows=0, cols=len(WIDTHS))
    table.autofit = False
    for column, width in zip(table.columns, WIDTHS):
        column.width = Mm(271 * width / 100)

    def add_row(values, number):
        row = table.add_row()
        if not number:
            row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for i, (cell, value) in enumerate(zip(row.cells, values)):
            if not number or number % 2:
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), NAVY if not number else STRIPE)
                cell._tc.get_or_add_tcPr().append(shade)
            p = cell.paragraphs[0]
            if i == 2:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = p.add_run(value)
            if not number:
                run.bold = True
                run.font.color.rgb = RGBColor.from_string("FFFFFF")

    add_row(COLUMNS.values(), 0)
    for number, values in enumerate(report_rows(records), 1):
        add_row(values, number)
    out = BytesIO()
    doc.save(out)
    return out.getvalue()

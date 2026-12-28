"""看診資料 PDF（A4）。文字和表格沿用 timeline.py，確保和網頁一致。

用 reportlab 純 Python 產生，部署環境不用另外安裝系統套件。字型是 Noto Sans TC（OFL 授權，
見 fonts/OFL.txt），只留常用字區，PDF 內只嵌入用到的字。
"""
import io
import threading
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import CondPageBreak, Flowable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import timeline as tl

FONT = "NotoSansTC"
FONT_FILE = Path(__file__).parent / "fonts" / "NotoSansTC-Regular.ttf"
MARGIN = 13 * mm
WIDTH = A4[0] - 2 * MARGIN
FILLS = {"given": ("#cfeeda", "#0f4a24"), "late": ("#ffe0b8", "#6b3300"), "missed": ("#f6d3d9", "#7a1226"),
         "none": ("#f6d3d9", "#7a1226"), "skipped": ("#e3e0f0", "#3f2f73"), "": ("#f1f3f5", "#444444")}
_lock = threading.Lock()


def _font():
    with _lock:
        if FONT not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(FONT, str(FONT_FILE)))


def _style(size, **options):
    return ParagraphStyle("s", fontName=FONT, fontSize=size, leading=size * 1.45, wordWrap="CJK", **options)


def _p(text, style):
    return Paragraph(tl._e(text), style)


class Chart(Flowable):
    """和網頁同一張圖：心率、服藥登記、不舒服（▼）、無法給藥（■）。"""

    def __init__(self, report, height=52 * mm):
        super().__init__()
        self.report, self.width, self.height = report, WIDTH, height

    def draw(self):
        c, report = self.canv, self.report
        start, span = report["start"], (report["end"] - report["start"]).total_seconds()
        low, high = tl.chart_scale(report)
        left, top, bottom = 20, self.height - 14, 14

        def x(at):
            return left + (at - start).total_seconds() / span * (self.width - left)

        def y(value):
            return bottom + (value - low) / (high - low) * (top - bottom)

        c.setFont(FONT, 8)
        c.setLineWidth(.5)
        for tick in range(int(low), int(high) + 1, 20):
            c.setStrokeColor(colors.HexColor("#dfe3e8"))
            c.line(left, y(tick), self.width, y(tick))
            c.setFillColor(colors.HexColor("#444444"))
            c.drawRightString(left - 4, y(tick) - 3, str(tick))
        for day in tl.chart_days(report, 3 if tl.long_report(report) else 1):
            c.setStrokeColor(colors.HexColor("#b9bec5"))
            c.setDash(1.5, 2)
            c.line(x(day), bottom, x(day), top)
            c.setDash()
            if x(day) + 22 < self.width:
                c.drawString(x(day) + 2, 3, f"{day.month}/{day.day}")
        c.setStrokeColor(colors.HexColor("#9dbde9"))
        for event in report["events"]:
            c.line(x(event["at"]), bottom, x(event["at"]), top)
        c.setStrokeColor(colors.HexColor("#c0392b"))
        c.setLineWidth(.8)
        for segment in tl.chart_lines(report):
            if len(segment) == 1:
                c.circle(x(segment[0][0]), y(segment[0][1]), .7, stroke=1, fill=0)
                continue
            path = c.beginPath()
            path.moveTo(x(segment[0][0]), y(segment[0][1]))
            for at, value in segment[1:]:
                path.lineTo(x(at), y(value))
            c.drawPath(path)
        if not report["heart"]:
            c.drawCentredString((left + self.width) / 2, (top + bottom) / 2, "這段期間沒有心率資料")
        c.setFillColor(colors.HexColor("#5b4694"))
        for item in report["refusals"]:
            c.rect(x(item["at"]) - 3.5, top + 4, 7, 7, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#d35400"))
        for item in report["symptoms"]:
            path = c.beginPath()
            path.moveTo(x(item["at"]) - 4, top + 12)
            path.lineTo(x(item["at"]) + 4, top + 12)
            path.lineTo(x(item["at"]), top + 3)
            path.close()
            c.drawPath(path, stroke=0, fill=1)


class Numbered(Canvas):
    """頁尾要寫總頁數，所以全部排完才寫頁碼。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = []

    def showPage(self):
        self.saved.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        for number, state in enumerate(self.saved, 1):
            self.__dict__.update(state)
            self.setFont(FONT, 8)
            self.setFillColor(colors.HexColor("#444444"))
            self.drawString(MARGIN, 7 * mm, self._doc_label)
            self.drawRightString(A4[0] - MARGIN, 7 * mm, f"第 {number}／{len(self.saved)} 頁")
            super().showPage()
        super().save()


def render_pdf(report, generated_at):
    _font()
    body, small, head = _style(9.5), _style(8.5), _style(12.5, spaceBefore=8, spaceAfter=3, keepWithNext=1)
    grid_color = colors.HexColor("#c4c9cf")

    def table(item, widths, style=body):
        title, columns, rows, empty = item
        if not rows:
            return [_p(title, head), _p(empty, body)]
        total = sum(widths)
        cells = [[_p(text, style) for text in row] for row in (columns, *rows)]
        return [_p(title, head), Table(cells, [WIDTH * w / total for w in widths], repeatRows=1, style=TableStyle([
            ("GRID", (0, 0), (-1, -1), .5, grid_color), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f2f4")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))]

    part = tl.tables(report)
    legend = Paragraph("&nbsp;&nbsp;&nbsp;&nbsp;".join(f'<font color="{color}">{text}</font>' for color, text in tl.CHART_LEGEND), body)
    note = Table([[_p(tl.NOTE, small)]], [WIDTH], style=TableStyle([
        ("BOX", (0, 0), (-1, -1), .7, colors.HexColor("#d9c27a")), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fff9e6"))]))
    story = [_p(f"服藥與身體數據時間線：{report['name']}", _style(16)), _p(tl.heading(report), body), Spacer(1, 4), note]
    story += table(part["medicines"], (30, 16, 50, 20))
    story += [_p(f"心率與事件（{'每小時' if tl.long_report(report) else '每 5 分鐘'}平均）", head), legend, Chart(report)]
    story += [_p(f"服藥登記：{report['registered']}／{report['expected']} 次", head)]
    days, rows = report["grid"]["days"], report["grid"]["rows"]
    if rows:
        first, short = 30, len(days) > 10
        marks = [[""] + [str(day.day) if short else f"{day.month}/{day.day}" for day in days]]
        marks += [[row["name"]] + [tl.MARKS[mark][0] for mark in row["cells"]] for row in rows]
        style = [("FONT", (0, 0), (-1, -1), FONT, 8 if short else 9), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("INNERGRID", (1, 1), (-1, -1), 1, colors.white),
                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                 ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        for r, row in enumerate(rows, 1):
            for n, mark in enumerate(row["cells"], 1):
                fill, ink = FILLS[mark]
                style += [("BACKGROUND", (n, r), (n, r), colors.HexColor(fill)), ("TEXTCOLOR", (n, r), (n, r), colors.HexColor(ink))]
        story += [Paragraph(tl._e(tl.GRID_NOTE).replace("　", "&nbsp;&nbsp;&nbsp;"), small), Spacer(1, 2),
                  Table(marks, [first] + [(WIDTH - first) / len(days)] * len(days), style=TableStyle(style))]
    else:
        story.append(_p("這段期間沒有服藥排程或登記紀錄。", body))
    story += table(part["symptoms"], (20, 22, 50, 24)) + table(part["refusals"], (20, 22, 50, 24))
    story += table(part["vitals"], (24, 16, 60)) + [CondPageBreak(60 * mm)]
    story += table(part["windows"], (19, 30, 15, 26, 16, 24, 22, 20), small)

    out = io.BytesIO()
    label = f"{report['name']}　產生於 {tl._t(generated_at, '%Y/%m/%d %H:%M')}"
    # 左右各減 6pt，抵掉 Frame 內建的內距。
    document = SimpleDocTemplate(out, pagesize=A4, leftMargin=MARGIN - 6, rightMargin=MARGIN - 6,
                                 topMargin=11 * mm, bottomMargin=13 * mm,
                                 title=f"看診資料：{report['name']}", author="安心藥管家")
    document.build(story, canvasmaker=lambda *a, **k: _labelled(Numbered(*a, **k), label))
    return out.getvalue()


def _labelled(canvas, label):
    canvas._doc_label = label
    return canvas

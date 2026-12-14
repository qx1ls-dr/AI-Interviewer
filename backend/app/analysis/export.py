"""Обе выгрузки получают только уже прошедшую порог видимости сводку."""

from functools import cache
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate

from app.analysis.summary import SurveySummary

LABELS = {
    "strengths": "Сильные стороны",
    "problems": "Проблемы",
    "suggestions": "Предложения",
    "quotes": "Проверенные цитаты",
}
MOODS = {
    "positive": "Положительная",
    "neutral": "Нейтральная",
    "negative": "Отрицательная",
    "mixed": "Смешанная",
}


def _metadata(report: SurveySummary) -> list[str]:
    return [
        f"Завершено интервью — {report.completed_interviews}. Порог — {report.threshold}.",
        f"Дата анализа — {report.analyzed_at:%d.%m.%Y}" if report.analyzed_at else "",
        f"Версия кодбука — {report.codebook_version}. Версия промпта — {report.prompt_version}.",
        f"Модель — {report.model_version}" if report.llm_used else "Демонстрация без вызова ИИ",
    ]


def xlsx_report(report: SurveySummary) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Результаты"

    def row(values: list, header: bool = False) -> None:
        index = sheet.max_row + 1 if sheet["A1"].value is not None else 1
        for column, value in enumerate(values, 1):
            cell = sheet.cell(index, column)
            if isinstance(value, str):
                # Значение из текста участника никогда не исполняется как формула.
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"
            else:
                cell.value = value
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            if header:
                cell.fill = PatternFill("solid", fgColor="164A5A")
                cell.font = Font(bold=True, color="FFFFFF")

    for line in [report.title, *_metadata(report)]:
        row([line])
        sheet.merge_cells(
            start_row=sheet.max_row, end_row=sheet.max_row, start_column=1, end_column=7
        )
    row(["Тема", "Участники", "Доля", *MOODS.values(), *LABELS.values()], header=True)
    sheet.freeze_panes = "B7"
    for topic in report.topics:
        row(
            [
                topic.name,
                topic.respondent_count,
                topic.share,
                *(topic.sentiment[key] for key in MOODS),
                *("\n".join(getattr(topic, key)) for key in LABELS),
            ]
        )
        sheet.cell(sheet.max_row, 3).number_format = "0.0%"
        sheet.row_dimensions[sheet.max_row].height = 160
    for index, width in enumerate([32, 14, 12, 21, 18, 19, 16, 45, 45, 45, 55], 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    output = BytesIO()
    book.save(output)
    return output.getvalue()


@cache
def _cyrillic_font() -> str:
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for path in paths:
        if Path(path).is_file():
            pdfmetrics.registerFont(TTFont("ReportSans", path))
            return "ReportSans"
    raise FileNotFoundError("Для отчёта нужен шрифт с поддержкой кириллицы")


def pdf_report(report: SurveySummary) -> bytes:
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, title="Результаты опроса")
    font = _cyrillic_font()
    heading = ParagraphStyle(
        "heading",
        fontName=font,
        fontSize=16,
        leading=21,
        spaceBefore=14,
        spaceAfter=8,
        textColor=colors.HexColor("#164A5A"),
        keepWithNext=True,
    )
    body = ParagraphStyle("body", fontName=font, fontSize=10, leading=15, spaceAfter=4)
    content = [Paragraph(escape(report.title), heading)]
    for line in _metadata(report):
        content.append(Paragraph(escape(line), body))
    if not report.topics:
        content.append(Paragraph("Нет тем для публикации.", body))
    for topic in report.topics:
        content.append(Paragraph(escape(topic.name), heading))
        content.append(Paragraph(f"Участники — {topic.respondent_count} ({topic.share:.1%})", body))
        moods = ", ".join(f"{label} — {topic.sentiment[key]}" for key, label in MOODS.items())
        content.append(Paragraph("Тональность. " + moods, body))
        for key, label in LABELS.items():
            items = getattr(topic, key)
            if items:
                content.append(Paragraph(label, body))
                content.extend(Paragraph("• " + escape(text), body) for text in items)
    doc.build(content)
    return output.getvalue()

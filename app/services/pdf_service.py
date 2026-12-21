"""Professional PDF report generation with reportlab (DejaVu fonts)."""

import io
import logging
import re
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

logger = logging.getLogger(__name__)

FONT_DIR = "/usr/share/fonts/truetype/dejavu/"
REGULAR, BOLD, MONO, MONO_BOLD = "Helvetica", "Helvetica-Bold", "Courier", "Courier-Bold"
_fonts_ready = False

GREEN = colors.HexColor("#1f5f45")
GREEN_DARK = colors.HexColor("#164534")
GREEN_SOFT = colors.HexColor("#e8f2ec")
INK = colors.HexColor("#14261d")
TEXT = colors.HexColor("#34433b")
MUTED = colors.HexColor("#6b7a71")
LINE = colors.HexColor("#e4ded2")
SOFT = colors.HexColor("#fbf9f4")
TERRA = colors.HexColor("#b4532a")
AMBER = colors.HexColor("#b7791f")
DANGER = colors.HexColor("#b42318")

VERIFICATION_COLORS = {
    "verified": (GREEN_SOFT, GREEN_DARK),
    "reported": (colors.HexColor("#fdf3dc"), AMBER),
    "estimate": (colors.HexColor("#eef2fb"), colors.HexColor("#31456f")),
    "conflict": (colors.HexColor("#fef0ee"), DANGER),
}


def _register_fonts():
    global REGULAR, BOLD, MONO, MONO_BOLD, _fonts_ready
    if _fonts_ready:
        return
    try:
        pdfmetrics.registerFont(TTFont("DejaVuSans", FONT_DIR + "DejaVuSans.ttf"))
        pdfmetrics.registerFont(TTFont("DejaVuSans-Bold", FONT_DIR + "DejaVuSans-Bold.ttf"))
        pdfmetrics.registerFont(TTFont("DejaVuSansMono", FONT_DIR + "DejaVuSansMono.ttf"))
        pdfmetrics.registerFont(TTFont("DejaVuSansMono-Bold", FONT_DIR + "DejaVuSansMono-Bold.ttf"))
        from reportlab.pdfbase.pdfmetrics import registerFontFamily
        registerFontFamily(
            "DejaVuSans",
            normal="DejaVuSans", bold="DejaVuSans-Bold",
            italic="DejaVuSans", boldItalic="DejaVuSans-Bold",
        )
        REGULAR, BOLD = "DejaVuSans", "DejaVuSans-Bold"
        MONO, MONO_BOLD = "DejaVuSansMono", "DejaVuSansMono-Bold"
    except Exception as error:  # pragma: no cover - font fallback
        logger.warning("DejaVu fonts unavailable, using Helvetica: %s", error)
    _fonts_ready = True


def _styles():
    _register_fonts()
    base = ParagraphStyle("base", fontName=REGULAR, fontSize=9.6, leading=14.2,
                          textColor=TEXT, spaceAfter=4, splitLongWords=1)
    return {
        "base": base,
        "body": ParagraphStyle("body", parent=base, spaceAfter=6),
        "h1": ParagraphStyle("h1", parent=base, fontName=BOLD, fontSize=16, leading=21,
                             textColor=INK, spaceBefore=12, spaceAfter=7),
        "h2": ParagraphStyle("h2", parent=base, fontName=BOLD, fontSize=13, leading=18,
                             textColor=GREEN_DARK, spaceBefore=11, spaceAfter=5),
        "h3": ParagraphStyle("h3", parent=base, fontName=BOLD, fontSize=11, leading=15.5,
                             textColor=INK, spaceBefore=8, spaceAfter=4),
        "h4": ParagraphStyle("h4", parent=base, fontName=BOLD, fontSize=10, leading=14.5,
                             textColor=GREEN_DARK, spaceBefore=6, spaceAfter=3),
        "bullet": ParagraphStyle("bullet", parent=base, leftIndent=12, bulletIndent=2,
                                 spaceAfter=2.5),
        "bullet2": ParagraphStyle("bullet2", parent=base, leftIndent=24, bulletIndent=14,
                                  spaceAfter=2, fontSize=9.2, leading=13.5),
        "number": ParagraphStyle("number", parent=base, leftIndent=16, bulletIndent=0,
                                 spaceAfter=2.5),
        "quote": ParagraphStyle("quote", parent=base, leftIndent=10, textColor=MUTED,
                                borderPadding=4, backColor=SOFT, spaceBefore=3, spaceAfter=5),
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=11.4, textColor=MUTED),
        "cell": ParagraphStyle("cell", parent=base, fontSize=8, leading=11.2, spaceAfter=0),
        "cell_head": ParagraphStyle("cell_head", parent=base, fontName=BOLD, fontSize=8,
                                    leading=11.2, textColor=colors.white, spaceAfter=0),
        "cover_kicker": ParagraphStyle("cover_kicker", parent=base, fontName=MONO_BOLD,
                                       fontSize=8.5, leading=12, textColor=TERRA,
                                       spaceAfter=6),
        "cover_title": ParagraphStyle("cover_title", parent=base, fontName=BOLD, fontSize=25,
                                      leading=31, textColor=INK, spaceAfter=8),
        "cover_meta": ParagraphStyle("cover_meta", parent=base, fontSize=9.5, leading=14.5,
                                     textColor=MUTED, spaceAfter=3),
    }


_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _inline(text):
    """Escape text and convert lightweight markdown inline styles to reportlab XML."""

    text = escape(str(text or ""))
    # links [label](url)
    text = _LINK_RE.sub(
        lambda m: f'<font color="#1f5f45"><u>{m.group(1)}</u></font> ({m.group(2)})',
        text,
    )
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)
    text = re.sub(r"`([^`]+)`", rf'<font name="{MONO}">\1</font>', text)
    text = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"<i>\1</i>", text)
    return text


def markdown_to_flowables(markdown_text, styles):
    """Convert markdown-lite text into reportlab flowables."""

    story = []
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    paragraph_buffer = []
    table_rows = []

    def flush_paragraph():
        nonlocal paragraph_buffer
        if paragraph_buffer:
            story.append(Paragraph(_inline(" ".join(paragraph_buffer)), styles["body"]))
            paragraph_buffer = []

    def flush_table():
        nonlocal table_rows
        if not table_rows:
            return
        rows = []
        for idx, row in enumerate(table_rows):
            if idx == 1 and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in row if c.strip()):
                continue
            style = styles["cell_head"] if idx == 0 else styles["cell"]
            rows.append([Paragraph(_inline(cell.strip()), style) for cell in row])
        if rows:
            col_count = max(len(r) for r in rows)
            for row in rows:
                while len(row) < col_count:
                    row.append("")
            available = A4[0] - 34 * mm
            table = Table(rows, colWidths=[available / col_count] * col_count, repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), GREEN),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SOFT]),
                ("GRID", (0, 0), (-1, -1), 0.4, LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]))
            story.append(table)
            story.append(Spacer(1, 6))
        table_rows = []

    for raw_line in lines:
        line = raw_line.rstrip()
        stripped = line.strip()

        # Markdown table rows
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            flush_paragraph()
            table_rows.append([cell.strip() for cell in stripped.strip("|").split("|")])
            continue
        if table_rows:
            flush_table()

        if not stripped:
            flush_paragraph()
            continue

        if re.fullmatch(r"-{3,}|\*{3,}|_{3,}", stripped):
            flush_paragraph()
            story.append(Spacer(1, 3))
            story.append(HRFlowable(width="100%", thickness=0.7, color=LINE, spaceAfter=6))
            continue

        heading = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            text = re.sub(r"\s+#+\s*$", "", heading.group(2)).strip()
            style_key = {1: "h1", 2: "h2", 3: "h3", 4: "h4"}[level]
            if level <= 2 and story and level == 2:
                story.append(Spacer(1, 2))
            story.append(Paragraph(_inline(text), styles[style_key]))
            continue

        bullet = re.match(r"^(\s*)[-*+•]\s+(.*)$", line)
        if bullet:
            flush_paragraph()
            indent = len(bullet.group(1).replace("\t", "  "))
            style_key = "bullet2" if indent >= 2 else "bullet"
            story.append(Paragraph(_inline(bullet.group(2)), styles[style_key],
                                   bulletText="•" if style_key == "bullet" else "–"))
            continue

        numbered = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
        if numbered:
            flush_paragraph()
            style_key = "bullet2" if len(numbered.group(1)) >= 2 else "number"
            story.append(Paragraph(_inline(numbered.group(3)), styles[style_key],
                                   bulletText=f"{numbered.group(2)}."))
            continue

        quote = re.match(r"^>\s?(.*)$", stripped)
        if quote:
            flush_paragraph()
            story.append(Paragraph(_inline(quote.group(1)), styles["quote"]))
            continue

        paragraph_buffer.append(stripped)

    flush_paragraph()
    flush_table()
    return story


def _severity_label(value):
    return {"high": "High", "medium": "Medium", "low": "Low"}.get(
        (value or "").lower(), (value or "Info").capitalize()
    )


def _evidence_table(evidence, styles):
    rows = [[
        Paragraph("Field", styles["cell_head"]),
        Paragraph("Value", styles["cell_head"]),
        Paragraph("Status", styles["cell_head"]),
        Paragraph("Source", styles["cell_head"]),
    ]]
    for item in evidence[:45]:
        status = (item.get("verification") or "reported").lower()
        bg, fg = VERIFICATION_COLORS.get(status, (SOFT, TEXT))
        status_text = f'<font color="{fg.hexval()}"><b>{escape(status.upper())}</b></font>'
        source = item.get("source_url") or ""
        source_html = f'<font color="#1f5f45"><u>{escape(source)}</u></font>' if source else "—"
        rows.append([
            Paragraph(_inline(item.get("field") or ""), styles["cell"]),
            Paragraph(_inline(item.get("value") or ""), styles["cell"]),
            Paragraph(status_text, styles["cell"]),
            Paragraph(source_html, styles["cell"]),
        ])
    if len(rows) == 1:
        return [Paragraph("No structured evidence was recorded.", styles["small"])]
    available = A4[0] - 34 * mm
    table = Table(rows, colWidths=[available * 0.2, available * 0.42, available * 0.13, available * 0.25],
                  repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), GREEN),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SOFT]),
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]))
    return [table]


def _cover(business_name, report_id, created_at, intelligence, styles):
    generated = created_at or datetime.now(timezone.utc).isoformat()
    try:
        date_label = datetime.fromisoformat(generated.replace("Z", "+00:00")).strftime("%d %b %Y, %H:%M UTC")
    except Exception:
        date_label = str(generated)

    story = [
        Spacer(1, 16),
        Paragraph("BUSINESS INTELLIGENCE REPORT", styles["cover_kicker"]),
        Paragraph(_inline(business_name or "Business Research Report"), styles["cover_title"]),
    ]
    meta_bits = []
    if report_id:
        meta_bits.append(f"Report #{report_id}")
    meta_bits.append(f"Generated {date_label}")
    story.append(Paragraph(" · ".join(meta_bits), styles["cover_meta"]))

    completeness = (intelligence or {}).get("completeness") or {}
    stats = (intelligence or {}).get("statistics") or {}
    execution = (intelligence or {}).get("execution") or {}
    score = completeness.get("score")
    summary_bits = []
    if score is not None:
        summary_bits.append(f"Completeness {score}/100")
    if stats.get("branches") is not None:
        summary_bits.append(f"{stats.get('branches')} branch(es)")
    if stats.get("sources") is not None:
        summary_bits.append(f"{stats.get('sources')} sources")
    if stats.get("competitors") is not None:
        summary_bits.append(f"{stats.get('competitors')} competitors analysed")
    if execution.get("report_source"):
        summary_bits.append(f"Report: {execution.get('report_source')}")
    if summary_bits:
        story.append(Spacer(1, 4))
        story.append(Paragraph(" · ".join(escape(str(x)) for x in summary_bits), styles["cover_meta"]))

    story.append(Spacer(1, 6))
    story.append(HRFlowable(width="100%", thickness=1.2, color=GREEN, spaceAfter=12))
    verified = stats.get("verified_facts")
    reported = stats.get("reported_facts")
    estimates = stats.get("estimates")
    if any(value is not None for value in (verified, reported, estimates)):
        story.append(Paragraph(
            f"<b>Evidence legend:</b> VERIFIED = confirmed on a primary public source (official "
            f"website / Google Business listing) · REPORTED = third-party public source · "
            f"ESTIMATE = AI-derived or inferred conclusion. "
            f"Verified facts: {verified if verified is not None else 0} · "
            f"Reported: {reported if reported is not None else 0} · "
            f"Estimates: {estimates if estimates is not None else 0}.",
            styles["small"],
        ))
    story.append(Spacer(1, 8))
    return story


def generate_report_pdf(record):
    """Build a PDF for a saved report record (dict with id, business_name, report, results, intelligence)."""

    _register_fonts()
    styles = _styles()
    business_name = record.get("business_name") or "Business"
    report_text = (record.get("report") or "").strip()
    results = record.get("results") or {}
    intelligence = record.get("intelligence") or {}
    if not intelligence and isinstance(results, dict):
        intelligence = results.get("intelligence") or {}

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=17 * mm, rightMargin=17 * mm, topMargin=17 * mm, bottomMargin=18 * mm,
        title=f"Business Intelligence Report — {business_name}",
        author="Google Business Intelligence Agent",
    )

    story = _cover(business_name, record.get("id"), record.get("created_at"), intelligence, styles)

    if not report_text:
        report_text = "No AI summary text was stored for this report. See the structured evidence below."

    story += markdown_to_flowables(report_text, styles)

    evidence = results.get("evidence") or []
    conflict_block = intelligence.get("conflicts") or results.get("conflicts") or []
    gaps = intelligence.get("gaps") or results.get("gaps") or []
    sources = results.get("sources") or intelligence.get("sources") or []
    recommendations = intelligence.get("recommendations") or results.get("recommendations") or []

    if evidence:
        story.append(Spacer(1, 8))
        story.append(Paragraph("Appendix A — Evidence &amp; Verification", styles["h2"]))
        story += _evidence_table(evidence, styles)

    if conflict_block:
        story.append(Paragraph("Appendix B — Conflicts, Duplicates &amp; Data Gaps", styles["h2"]))
        if conflict_block:
            story.append(Paragraph("Conflicts &amp; inconsistencies", styles["h3"]))
            for item in conflict_block[:12]:
                story.append(Paragraph(
                    f"<b>[{escape(_severity_label(item.get('severity')))}]</b> "
                    f"{_inline(item.get('description') or '')}",
                    styles["bullet"], bulletText="•",
                ))
        duplicates = intelligence.get("duplicates") or results.get("duplicates") or []
        if duplicates:
            story.append(Paragraph("Duplicate / repeated information", styles["h3"]))
            for item in duplicates[:8]:
                story.append(Paragraph(_inline(item.get("detail") or item.get("value") or ""),
                                       styles["bullet"], bulletText="•"))
        if gaps:
            story.append(Paragraph("Unresolved data gaps", styles["h3"]))
            for item in gaps[:14]:
                story.append(Paragraph(
                    f"<b>[{escape(_severity_label(item.get('severity')))}]</b> "
                    f"{_inline(item.get('description') or '')}",
                    styles["bullet"], bulletText="•",
                ))

    if recommendations:
        story.append(Paragraph("Appendix C — Actionable Recommendations", styles["h2"]))
        for index, rec in enumerate(recommendations[:10], start=1):
            story.append(Paragraph(
                f"<b>{escape(str(rec.get('area') or 'Action'))} — "
                f"{escape(str(rec.get('priority') or 'medium').capitalize())}:</b> "
                f"{_inline(rec.get('action') or '')}",
                styles["number"], bulletText=f"{index}.",
            ))

    if sources:
        story.append(Paragraph("Appendix D — Sources", styles["h2"]))
        for source in sources[:40]:
            sid = source.get("id") or ""
            title = source.get("title") or source.get("domain") or "Source"
            url = source.get("url") or ""
            story.append(Paragraph(
                f"<b>{escape(str(sid))}</b> [{escape(str(source.get('type') or 'source'))}] "
                f"{_inline(title)} — <font color='#1f5f45'><u>{escape(url)}</u></font>",
                styles["bullet"], bulletText="•",
            ))

    def _footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.5)
        canvas.line(17 * mm, A4[1] - 12 * mm, A4[0] - 17 * mm, A4[1] - 12 * mm)
        canvas.setFont(MONO, 7.2)
        canvas.setFillColor(MUTED)
        canvas.drawString(17 * mm, A4[1] - 10.5 * mm,
                          "BUSINESS INTELLIGENCE REPORT")
        short_name = (business_name[:52] + "…") if len(business_name) > 52 else business_name
        canvas.drawRightString(A4[0] - 17 * mm, A4[1] - 10.5 * mm, short_name)
        canvas.line(17 * mm, 12 * mm, A4[0] - 17 * mm, 12 * mm)
        canvas.setFont(MONO, 7.2)
        canvas.drawString(17 * mm, 8.5 * mm,
                          "Generated from public sources · verify critical details before use")
        canvas.drawRightString(A4[0] - 17 * mm, 8.5 * mm, f"Page {doc_obj.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()

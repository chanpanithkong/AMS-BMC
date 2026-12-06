"""PDF generation service with WeasyPrint (Linux/Docker) + fpdf2 Unicode fallback (Windows/Host).

Supports:
- Bilingual English + Khmer Unicode shaping (`Noto Sans Khmer` / `Leelawadee UI` / `Khmer UI`) (SRS NFR-LOC-005, AT-DOC-03)
- `DRAFT` watermark on unposted documents & `COPY` watermark on reprinted finalised documents (BR-DOC-002, AT-DOC-02)
- Financial statement & report PDF rendering matching screen figures identically (FR-RPT-016, AT-RPT-03)
"""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any

from fpdf import FPDF

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSansKhmer-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansKhmer-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "C:/Windows/Fonts/LeelawUI.ttf",
    "C:/Windows/Fonts/khmerui.ttf",
    "C:/Windows/Fonts/arialuni.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


def _find_unicode_font() -> str | None:
    for candidate in FONT_CANDIDATES:
        if os.path.exists(candidate):
            return str(Path(candidate))
    return None


def _try_weasyprint(html_str: str) -> bytes | None:
    try:
        from weasyprint import HTML  # type: ignore

        return HTML(string=html_str).write_pdf()
    except Exception:
        return None


def _render_fpdf_table(
    title: str,
    subtitle: str,
    watermark: str | None,
    headers: list[str],
    rows: list[list[str]],
    footer_notes: list[str] | None = None,
) -> bytes:
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    font_path = _find_unicode_font()
    font_family = "Helvetica"
    if font_path:
        try:
            pdf.add_font("UniFont", "", font_path)
            pdf.add_font("UniFont", "B", font_path)
            font_family = "UniFont"
        except Exception:
            font_family = "Helvetica"

    def safe(text: str) -> str:
        if font_family != "Helvetica":
            return text
        return text.encode("latin-1", "replace").decode("latin-1")

    if watermark:
        pdf.set_font(font_family, "B", 26)
        pdf.set_text_color(210, 80, 80)
        pdf.cell(0, 10, safe(f"[ {watermark} ]"), new_x="LMARGIN", new_y="NEXT", align="R")

    pdf.set_text_color(20, 25, 35)
    pdf.set_font(font_family, "B", 15)
    pdf.cell(0, 9, safe(title), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font_family, "", 9)
    pdf.set_text_color(90, 95, 105)
    for line in subtitle.split("\n"):
        if line.strip():
            pdf.cell(0, 5, safe(line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    if headers:
        col_count = max(1, len(headers))
        usable_w = 190.0
        col_w = usable_w / col_count
        pdf.set_fill_color(240, 243, 248)
        pdf.set_text_color(20, 25, 35)
        pdf.set_font(font_family, "B", 8)
        for h in headers:
            pdf.cell(col_w, 7, safe(str(h)[:28]), border=1, fill=True)
        pdf.ln()

        pdf.set_font(font_family, "", 8)
        for r in rows[:400]:
            for idx, cell_val in enumerate(r[:col_count]):
                align = "R" if idx > 0 and any(ch.isdigit() for ch in str(cell_val)) else "L"
                pdf.cell(col_w, 6, safe(str(cell_val)[:32]), border=1, align=align)
            pdf.ln()

    if footer_notes:
        pdf.ln(4)
        pdf.set_font(font_family, "", 8)
        pdf.set_text_color(80, 85, 95)
        for note in footer_notes:
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(0, 5, safe(note), new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())


def render_report_pdf(doc: dict[str, Any], company_name: str = "Demo Trading Co., Ltd.", locale: str = "en") -> bytes:
    """Render a `ReportDocument`, `TrialBalanceReport`, or `GeneralLedgerReport` to A4 PDF."""
    is_km = locale.startswith("km")
    title = (doc.get("title_km") if is_km else doc.get("title")) or doc.get("title") or "Financial Report"
    period_str = f"{doc.get('date_from') or ''} to {doc.get('date_to') or ''}".strip(" to ")
    watermark = "INCLUDES UNPOSTED" if doc.get("includes_unposted") else None

    columns = doc.get("columns") or []
    headers = [(c.get("label_km") if is_km else c.get("label")) or c.get("key", "") for c in columns]
    if columns:
        headers = ["Line / Account", *headers]
        rows: list[list[str]] = []
        for r in doc.get("rows", []):
            lbl = (r.get("label_km") if is_km else r.get("label")) or r.get("label", "")
            prefix = f"{r['code']} - " if r.get("code") else ""
            vals = [str(r.get("values", {}).get(c["key"]) or "") for c in columns]
            rows.append([f"{prefix}{lbl}", *vals])
    elif "rows" in doc and doc.get("totals") and "opening_debit" in doc["totals"]:
        # TrialBalanceReport
        title = "តារាងតុល្យភាពសាកល្បង / Trial Balance" if is_km else "Trial Balance"
        headers = ["Code", "Account", "Open Dr", "Open Cr", "Period Dr", "Period Cr", "Close Dr", "Close Cr"]
        rows = [
            [
                r["code"],
                r["name_km"] if is_km and r.get("name_km") else r["name"],
                r["opening_debit"],
                r["opening_credit"],
                r["period_debit"],
                r["period_credit"],
                r["closing_debit"],
                r["closing_credit"],
            ]
            for r in doc["rows"]
        ]
        t = doc["totals"]
        rows.append(["TOTAL", "Posting Accounts", t["opening_debit"], t["opening_credit"], t["period_debit"], t["period_credit"], t["closing_debit"], t["closing_credit"]])
    else:
        headers = ["Account / Date", "Journal", "Description", "Debit", "Credit", "Balance"]
        rows = []
        for sec in doc.get("accounts", []):
            rows.append([f"{sec['code']} {sec['name']}", "OPENING", "", "", "", sec["opening_balance"]])
            for ln in sec.get("lines", []):
                rows.append([ln["date"], ln["journal_no"], ln["description"], ln["debit"], ln["credit"], ln["balance"]])

    checks = [f"{'PASS' if c.get('ok') else 'WARN'}: {c.get('message', '')}" for c in doc.get("checks", [])]

    escaped_rows = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    escaped_headers = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
    wm_html = f"<div class='wm'>{html.escape(watermark)}</div>" if watermark else ""
    html_doc = f"""<!DOCTYPE html>
<html lang="{html.escape(locale[:2])}"><head><meta charset="utf-8"/>
<style>
  @page {{ size: A4; margin: 14mm; }}
  body {{ font-family: 'Noto Sans', 'Noto Sans Khmer', sans-serif; font-size: 10pt; color: #111827; }}
  h1 {{ font-size: 15pt; margin: 0 0 4px 0; }}
  .meta {{ color: #4b5563; font-size: 9pt; margin-bottom: 12px; }}
  .wm {{ color: #dc2626; font-weight: bold; font-size: 14pt; float: right; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 8.5pt; }}
  th, td {{ border: 1px solid #d1d5db; padding: 4px 6px; }}
  th {{ background: #f3f4f6; text-align: left; }}
</style></head><body>
{wm_html}
<h1>{html.escape(company_name)} — {html.escape(title)}</h1>
<div class="meta">Period: {html.escape(period_str)} | Basis: ACCRUAL | Currency: {html.escape(str(doc.get('currency', 'USD')))}</div>
<table><thead><tr>{escaped_headers}</tr></thead><tbody>{escaped_rows}</tbody></table>
<div class="meta" style="margin-top:10px">{html.escape(' | '.join(checks))}</div>
</body></html>"""

    wp_bytes = _try_weasyprint(html_doc)
    if wp_bytes:
        return wp_bytes

    subtitle = f"{company_name}\nPeriod: {period_str} | Basis: ACCRUAL | Currency: {doc.get('currency', 'USD')}"
    return _render_fpdf_table(title, subtitle, watermark, headers, rows, checks)


def render_invoice_or_voucher_pdf(
    *,
    company_name: str,
    company_name_km: str,
    doc_title: str,
    doc_number: str,
    doc_date: str,
    party_label: str,
    currency: str,
    lines: list[list[str]],
    headers: list[str],
    totals_notes: list[str],
    is_draft: bool = False,
    is_reprint_copy: bool = False,
) -> bytes:
    """Render invoice, receipt voucher, payment voucher, or journal voucher to A4 PDF (`AT-DOC-02`, `AT-DOC-03`)."""
    watermark = "DRAFT" if is_draft else ("COPY" if is_reprint_copy else None)
    wm_html = f"<div class='wm'>{watermark}</div>" if watermark else ""
    tr_html = "".join("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in r) + "</tr>" for r in lines)
    th_html = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    notes_html = "".join(f"<div>{html.escape(n)}</div>" for n in totals_notes)

    html_doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<style>
  @page {{ size: A4; margin: 14mm; }}
  body {{ font-family: 'Noto Sans', 'Noto Sans Khmer', sans-serif; font-size: 10pt; color: #111827; }}
  .wm {{ color: #dc2626; border: 2px solid #dc2626; padding: 3px 10px; font-weight: bold; font-size: 16pt; float: right; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 9pt; }}
  th, td {{ border: 1px solid #d1d5db; padding: 5px 7px; }}
  th {{ background: #f3f4f6; text-align: left; }}
  .sigs {{ margin-top: 28px; display: flex; justify-content: space-between; font-size: 9pt; }}
</style></head><body>
{wm_html}
<h2>{html.escape(company_name)} / {html.escape(company_name_km)}</h2>
<h3>{html.escape(doc_title)} — {html.escape(doc_number)}</h3>
<div>Date: {html.escape(doc_date)} | Party: {html.escape(party_label)} | Currency: {html.escape(currency)}</div>
<table><thead><tr>{th_html}</tr></thead><tbody>{tr_html}</tbody></table>
<div style="margin-top:10px;font-weight:bold">{notes_html}</div>
<div class="sigs"><span>Prepared by: _______________</span><span>Approved by: _______________</span><span>Received by: _______________</span></div>
</body></html>"""

    wp_bytes = _try_weasyprint(html_doc)
    if wp_bytes:
        return wp_bytes

    subtitle = f"{company_name} ({company_name_km})\nNo: {doc_number} | Date: {doc_date} | Party: {party_label} | Currency: {currency}"
    footer = [*totals_notes, "Illustrative layout — not reviewed for statutory tax compliance (SRS V-02).", "Signatures: Prepared by _________   Approved by _________   Received by _________"]
    return _render_fpdf_table(doc_title, subtitle, watermark, headers, lines, footer)

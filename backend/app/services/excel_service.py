"""Native Excel (`.xlsx` via openpyxl with typed Decimal cells) and UTF-8 BOM CSV export service (`NFR-CMP-003`, `AT-RPT-03`)."""

from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill


def _extract_table(doc: dict[str, Any], locale: str = "en") -> tuple[str, list[str], list[list[Any]]]:
    is_km = locale.startswith("km")
    title = (doc.get("title_km") if is_km else doc.get("title")) or doc.get("title") or "Report"
    columns = doc.get("columns") or []
    if columns:
        headers = ["Code", "Line", *[(c.get("label_km") if is_km else c.get("label")) or c["key"] for c in columns]]
        rows: list[list[Any]] = []
        for r in doc.get("rows", []):
            lbl = (r.get("label_km") if is_km else r.get("label")) or r.get("label", "")
            vals = [r.get("values", {}).get(c["key"]) for c in columns]
            rows.append([r.get("code") or "", lbl, *vals])
        return title, headers, rows

    if "rows" in doc and doc.get("totals") and "opening_debit" in doc["totals"]:
        headers = ["Code", "Account", "Opening Debit", "Opening Credit", "Period Debit", "Period Credit", "Closing Debit", "Closing Credit"]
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
        return "Trial Balance", headers, rows

    headers = ["Account", "Date", "Journal", "Reference", "Description", "Debit", "Credit", "Running Balance"]
    rows = []
    for sec in doc.get("accounts", []):
        acct_lbl = f"{sec['code']} {sec['name_km'] if is_km and sec.get('name_km') else sec['name']}"
        rows.append([acct_lbl, "", "OPENING", "", "Opening balance", "", "", sec["opening_balance"]])
        for ln in sec.get("lines", []):
            rows.append([acct_lbl, ln["date"], ln["journal_no"], ln["reference"], ln["description"], ln["debit"], ln["credit"], ln["balance"]])
        rows.append([acct_lbl, "", "CLOSING", "", "Closing balance", sec["total_debit"], sec["total_credit"], sec["closing_balance"]])
    return "General Ledger", headers, rows


def _typed_cell(val: Any) -> Any:
    if val is None or val == "":
        return ""
    if isinstance(val, (int, Decimal)):
        return val
    s = str(val).strip()
    if s and s.lstrip("-").replace(".", "", 1).isdigit():
        # Preserve leading-zero account codes as strings if no decimal point and length == 4
        if "." not in s and len(s) == 4 and s.isdigit():
            return s
        try:
            return Decimal(s)
        except InvalidOperation:
            return s
    return s


def render_report_xlsx(doc: dict[str, Any], company_name: str = "Demo Trading Co., Ltd.", locale: str = "en") -> bytes:
    title, headers, rows = _extract_table(doc, locale)
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31].replace("/", "-")

    ws.append([f"{company_name} — {title}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([f"From: {doc.get('date_from') or 'Start'}", f"To: {doc.get('date_to') or ''}", f"Currency: {doc.get('currency', 'USD')}", "Basis: ACCRUAL"])
    ws.append([])
    ws.append(headers)

    header_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=4, column=col_idx)
        cell.font = Font(bold=True)
        cell.fill = header_fill

    for r_idx, row in enumerate(rows, start=5):
        typed = [_typed_cell(v) if i >= 2 else (v or "") for i, v in enumerate(row)]
        ws.append(typed)
        for c_idx, v in enumerate(typed, start=1):
            if isinstance(v, Decimal):
                c = ws.cell(row=r_idx, column=c_idx)
                c.number_format = "#,##0.00"
                c.alignment = Alignment(horizontal="right")

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 3, 12), 46)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def render_report_csv(doc: dict[str, Any], locale: str = "en") -> bytes:
    _, headers, rows = _extract_table(doc, locale)
    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Khmer Excel compatibility (NFR-CMP-003)
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(["" if v is None else str(v) for v in row])
    return buf.getvalue().encode("utf-8")

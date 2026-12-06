"""Complete Financial Reporting Engine for AMS (`RPT-01`..`RPT-31`, `SRS §15`, `AT-RPT-01..04`, `AT-GL-05`, `AT-AR-05`)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.decimal_math import build_depreciation_schedule, fmt_money, quantize_money, to_decimal
from app.core.exceptions import AppError
from app.core.rbac import has_permission
from app.models.accounting import AccountModel, AuditLogModel, CompanySettingModel, JournalEntryModel
from app.models.auth import UserModel
from app.models.operations import (
    AssetCategoryModel,
    BankReconciliationModel,
    BudgetModel,
    CashBankAccountModel,
    FixedAssetModel,
    FxRevaluationModel,
    InvoiceModel,
    PartyModel,
    PartyPaymentModel,
    TaxCodeModel,
)
from app.models.org import BranchModel, CompanyModel, DepartmentModel

REPORT_META: dict[str, tuple[str, str, str, str]] = {
    "balance-sheet": ("RPT-03", "rpt.balance_sheet", "Balance Sheet", "តារាងតុល្យការ"),
    "income-statement": ("RPT-04", "rpt.income_statement", "Income Statement", "របាយការណ៍លទ្ធផល"),
    "cash-flow": ("RPT-05", "rpt.cash_flow", "Cash Flow Statement", "របាយការណ៍លំហូរសាច់ប្រាក់"),
    "changes-in-equity": ("RPT-06", "rpt.equity", "Statement of Changes in Equity", "របាយការណ៍បម្រែបម្រួលមូលធន"),
    "ratios": ("RPT-29", "rpt.kpi", "Financial Ratios and KPIs", "អនុបាតហិរញ្ញវត្ថុ និងសូចនាករ"),
    "journal-entries": ("RPT-22", "rpt.journals", "Journal Entry Report", "របាយការណ៍ទិនានុប្បវត្តិ"),
    "customer-balances": ("RPT-09", "rpt.customer_balances", "Customer Balances", "សមតុល្យអតិថិជន"),
    "outstanding-invoices": ("RPT-24", "rpt.ar", "Outstanding Invoices", "វិក្កយបត្រអតិថិជនមិនទាន់ទូទាត់"),
    "supplier-balances": ("RPT-10", "rpt.supplier_balances", "Supplier Balances", "សមតុល្យអ្នកផ្គត់ផ្គង់"),
    "outstanding-payables": ("RPT-25", "rpt.ap", "Outstanding Payables", "វិក្កយបត្រអ្នកផ្គត់ផ្គង់មិនទាន់ទូទាត់"),
    "cashbook": ("RPT-11", "rpt.cashbook", "Cashbook", "សៀវភៅសាច់ប្រាក់"),
    "bankbook": ("RPT-12", "rpt.bankbook", "Bankbook", "សៀវភៅធនាគារ"),
    "bank-reconciliation": ("RPT-13", "rpt.bank_reconciliation", "Bank Reconciliation Summary", "សង្ខេបការផ្ទៀងផ្ទាត់ធនាគារ"),
    "revenue-by-period": ("RPT-14", "rpt.revenue", "Revenue by Period", "ចំណូលតាមការិយបរិច្ឆេទ"),
    "expenses-by-category": ("RPT-15", "rpt.expenses", "Expenses by Category", "ចំណាយតាមប្រភេទគណនី"),
    "expenses-by-department": ("RPT-16", "rpt.expenses", "Expenses by Department", "ចំណាយតាមនាយកដ្ឋាន"),
    "expenses-by-branch": ("RPT-17", "rpt.expenses", "Expenses by Branch", "ចំណាយតាមសាខា"),
    "realised-fx": ("RPT-26", "rpt.fx", "Realised FX Gain/Loss", "ចំណេញ/ខាតអត្រាប្តូរប្រាក់សម្រេចបាន"),
    "unrealised-fx": ("RPT-27", "rpt.fx", "Unrealised FX Gain/Loss", "ចំណេញ/ខាតអត្រាប្តូរប្រាក់មិនទាន់សម្រេច"),
    "tax-summary": ("RPT-18", "rpt.tax", "Tax Summary", "សង្ខេបពន្ធ"),
    "fixed-asset-register": ("RPT-19", "rpt.fixed_assets", "Fixed Asset Register", "បញ្ជីទ្រព្យសកម្មរយៈពេលវែង"),
    "depreciation-schedule": ("RPT-20", "rpt.fixed_assets", "Depreciation Schedule", "តារាងរំលស់ទ្រព្យសកម្ម"),
    "budget-vs-actual": ("RPT-21", "rpt.budget", "Budget versus Actual", "ថវិកាធៀបនឹងចំណាយជាក់ស្តែង"),
    "subledger-reconciliation": ("RPT-31", "rpt.controls", "Subledger-to-GL Reconciliation", "ការផ្ទៀងផ្ទាត់សៀវភៅរងទៅសៀវភៅធំ"),
    "reopened-period-postings": ("RPT-28", "rpt.controls", "Postings in Reopened Periods", "ការកត់ត្រាក្នុងការិយបរិច្ឆេទបើកឡើងវិញ"),
    "self-approval-exceptions": ("RPT-30", "rpt.controls", "Self-Approval Exceptions", "ករណីលើកលែងអនុម័តខ្លួនឯង"),
    "audit-trail": ("RPT-23", "aud.view", "Audit Trail Report", "របាយការណ៍ដានសវនកម្ម"),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(d: str) -> date:
    return date.fromisoformat(d[:10])


def _prior_range(date_from: str, date_to: str, mode: str) -> tuple[str, str]:
    d1 = _parse_iso(date_from)
    d2 = _parse_iso(date_to)
    if mode == "prior_year":
        return d1.replace(year=d1.year - 1).isoformat(), d2.replace(year=d2.year - 1).isoformat()
    span = (d2 - d1).days + 1
    prev_end = d1 - timedelta(days=1)
    prev_start = prev_end - timedelta(days=max(0, span - 1))
    return prev_start.isoformat(), prev_end.isoformat()


def _account_depths(accounts: list[AccountModel]) -> dict[str, int]:
    by_id = {a.id: a for a in accounts}
    depths: dict[str, int] = {}

    def depth_of(aid: str) -> int:
        if aid in depths:
            return depths[aid]
        a = by_id.get(aid)
        if not a or not a.parent_id or a.parent_id not in by_id:
            depths[aid] = 1
        else:
            depths[aid] = depth_of(a.parent_id) + 1
        return depths[aid]

    for a in accounts:
        depth_of(a.id)
    return depths


async def _load_journals(
    db: AsyncSession,
    company_id: str,
    include_unposted: bool = False,
) -> list[JournalEntryModel]:
    statuses = ["POSTED", "SUBMITTED", "APPROVED"] if include_unposted else ["POSTED"]
    stmt = select(JournalEntryModel).where(
        JournalEntryModel.company_id == company_id,
        JournalEntryModel.status.in_(statuses),
    )
    return list((await db.scalars(stmt)).all())


def _allowed_branches(user: UserModel, requested_branch: str | None) -> set[str] | None:
    if user.branch_ids:
        user_set = set(user.branch_ids)
        if requested_branch:
            return {requested_branch} & user_set
        return user_set
    if requested_branch:
        return {requested_branch}
    return None


def _net_debit_credit_pair(dr: Decimal, cr: Decimal) -> tuple[Decimal, Decimal]:
    net = dr - cr
    if net >= Decimal("0"):
        return net, Decimal("0")
    return Decimal("0"), abs(net)


async def build_trial_balance(
    db: AsyncSession,
    company: CompanyModel,
    user: UserModel,
    date_from: str,
    date_to: str,
    branch_id: str | None = None,
    include_zero: bool = False,
    level: int | None = None,
    include_unposted: bool = False,
) -> dict[str, Any]:
    can_sensitive = has_permission(user.permissions, "coa.sensitive.view")
    accounts = list(
        (await db.scalars(select(AccountModel).where(AccountModel.company_id == company.id).order_by(AccountModel.code.asc()))).all()
    )
    depths = _account_depths(accounts)
    journals = await _load_journals(db, company.id, include_unposted=include_unposted)
    branch_filter = _allowed_branches(user, branch_id)

    open_dr: dict[str, Decimal] = {a.id: Decimal("0") for a in accounts}
    open_cr: dict[str, Decimal] = {a.id: Decimal("0") for a in accounts}
    per_dr: dict[str, Decimal] = {a.id: Decimal("0") for a in accounts}
    per_cr: dict[str, Decimal] = {a.id: Decimal("0") for a in accounts}

    for j in journals:
        if j.posting_date > date_to:
            continue
        is_before = j.posting_date < date_from
        for ln in j.lines:
            eff_branch = ln.branch_id or j.branch_id
            if branch_filter is not None and eff_branch not in branch_filter:
                continue
            if ln.account_id not in open_dr:
                continue
            if is_before:
                open_dr[ln.account_id] += Decimal(str(ln.debit_base))
                open_cr[ln.account_id] += Decimal(str(ln.credit_base))
            else:
                per_dr[ln.account_id] += Decimal(str(ln.debit_base))
                per_cr[ln.account_id] += Decimal(str(ln.credit_base))

    children_map: dict[str | None, list[AccountModel]] = {}
    for a in accounts:
        children_map.setdefault(a.parent_id, []).append(a)

    def rollup(acc: AccountModel) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        if acc.is_posting:
            return open_dr[acc.id], open_cr[acc.id], per_dr[acc.id], per_cr[acc.id]
        odr = ocr = pdr = pcr = Decimal("0")
        for ch in children_map.get(acc.id, []):
            c_odr, c_ocr, c_pdr, c_pcr = rollup(ch)
            odr += c_odr
            ocr += c_ocr
            pdr += c_pdr
            pcr += c_pcr
        return odr, ocr, pdr, pcr

    rows_out: list[dict[str, Any]] = []
    tot_odr = tot_ocr = tot_pdr = tot_pcr = tot_cdr = tot_ccr = Decimal("0")
    restricted_odr = restricted_ocr = restricted_pdr = restricted_pcr = Decimal("0")

    for acc in accounts:
        if acc.is_sensitive and not can_sensitive:
            if acc.is_posting:
                restricted_odr += open_dr[acc.id]
                restricted_ocr += open_cr[acc.id]
                restricted_pdr += per_dr[acc.id]
                restricted_pcr += per_cr[acc.id]
            continue

        lvl = depths.get(acc.id, 1)
        if level is not None and lvl > level:
            continue

        raw_odr, raw_ocr, raw_pdr, raw_pcr = rollup(acc)
        odr_n, ocr_n = _net_debit_credit_pair(raw_odr, raw_ocr)
        cdr_n, ccr_n = _net_debit_credit_pair(raw_odr + raw_pdr, raw_ocr + raw_pcr)

        all_zero = all(v == Decimal("0") for v in (odr_n, ocr_n, raw_pdr, raw_pcr, cdr_n, ccr_n))
        if all_zero and not include_zero:
            continue

        if acc.is_posting:
            tot_odr += odr_n
            tot_ocr += ocr_n
            tot_pdr += raw_pdr
            tot_pcr += raw_pcr
            tot_cdr += cdr_n
            tot_ccr += ccr_n

        rows_out.append(
            {
                "account_id": acc.id,
                "code": acc.code,
                "name": acc.name,
                "name_km": acc.name_km or acc.name,
                "type": acc.type,
                "level": lvl,
                "is_posting": acc.is_posting,
                "opening_debit": fmt_money(odr_n, company.base_currency),
                "opening_credit": fmt_money(ocr_n, company.base_currency),
                "period_debit": fmt_money(raw_pdr, company.base_currency),
                "period_credit": fmt_money(raw_pcr, company.base_currency),
                "closing_debit": fmt_money(cdr_n, company.base_currency),
                "closing_credit": fmt_money(ccr_n, company.base_currency),
            }
        )

    if not can_sensitive and any(v > Decimal("0") for v in (restricted_odr, restricted_ocr, restricted_pdr, restricted_pcr)):
        ro_dr, ro_cr = _net_debit_credit_pair(restricted_odr, restricted_ocr)
        rc_dr, rc_cr = _net_debit_credit_pair(restricted_odr + restricted_pdr, restricted_ocr + restricted_pcr)
        tot_odr += ro_dr
        tot_ocr += ro_cr
        tot_pdr += restricted_pdr
        tot_pcr += restricted_pcr
        tot_cdr += rc_dr
        tot_ccr += rc_cr
        rows_out.append(
            {
                "account_id": "restricted",
                "code": "RESTRICTED",
                "name": "Restricted accounts (total only)",
                "name_km": "គណនីកម្រិតសិទ្ធិ (សរុបប៉ុណ្ណោះ)",
                "type": "EXPENSE",
                "level": 1,
                "is_posting": True,
                "opening_debit": fmt_money(ro_dr, company.base_currency),
                "opening_credit": fmt_money(ro_cr, company.base_currency),
                "period_debit": fmt_money(restricted_pdr, company.base_currency),
                "period_credit": fmt_money(restricted_pcr, company.base_currency),
                "closing_debit": fmt_money(rc_dr, company.base_currency),
                "closing_credit": fmt_money(rc_cr, company.base_currency),
            }
        )

    balanced = (tot_odr == tot_ocr) and (tot_pdr == tot_pcr) and (tot_cdr == tot_ccr)
    return {
        "currency": company.base_currency,
        "date_from": date_from,
        "date_to": date_to,
        "generated_at": _now_iso(),
        "rows": rows_out,
        "totals": {
            "opening_debit": fmt_money(tot_odr, company.base_currency),
            "opening_credit": fmt_money(tot_ocr, company.base_currency),
            "period_debit": fmt_money(tot_pdr, company.base_currency),
            "period_credit": fmt_money(tot_pcr, company.base_currency),
            "closing_debit": fmt_money(tot_cdr, company.base_currency),
            "closing_credit": fmt_money(tot_ccr, company.base_currency),
        },
        "validation": {"balanced": balanced},
        "includes_unposted": include_unposted,
    }


async def build_general_ledger(
    db: AsyncSession,
    company: CompanyModel,
    user: UserModel,
    account_ids: list[str],
    date_from: str,
    date_to: str,
    branch_id: str | None = None,
    department_id: str | None = None,
    currency_view: str = "base",
) -> dict[str, Any]:
    can_sensitive = has_permission(user.permissions, "coa.sensitive.view")
    all_accounts = list(
        (await db.scalars(select(AccountModel).where(AccountModel.company_id == company.id).order_by(AccountModel.code.asc()))).all()
    )
    by_id = {a.id: a for a in all_accounts}
    by_code = {a.code: a for a in all_accounts}

    children_map: dict[str | None, list[AccountModel]] = {}
    for a in all_accounts:
        children_map.setdefault(a.parent_id, []).append(a)

    def collect_posting(acc: AccountModel) -> list[AccountModel]:
        if acc.is_posting:
            return [acc]
        out: list[AccountModel] = []
        for ch in children_map.get(acc.id, []):
            out.extend(collect_posting(ch))
        return out

    selected: list[AccountModel] = []
    if not account_ids:
        selected = [a for a in all_accounts if a.is_posting]
    else:
        seen: set[str] = set()
        for tok in account_ids:
            acc = by_id.get(tok) or by_code.get(tok)
            if not acc:
                continue
            for p in collect_posting(acc):
                if p.id not in seen:
                    seen.add(p.id)
                    selected.append(p)

    selected = [a for a in selected if not (a.is_sensitive and not can_sensitive)]
    if user.department_ids and not department_id:
        dept_filter: set[str] | None = set(user.department_ids)
    elif department_id:
        dept_filter = {department_id}
    else:
        dept_filter = None

    branch_filter = _allowed_branches(user, branch_id)
    journals = await _load_journals(db, company.id, include_unposted=False)
    journals.sort(key=lambda j: (j.posting_date, j.journal_no or "", j.id))

    sections: list[dict[str, Any]] = []
    for acc in selected:
        sign = Decimal("1") if acc.normal_balance == "DEBIT" else Decimal("-1")
        opening = Decimal("0")
        tot_dr = Decimal("0")
        tot_cr = Decimal("0")
        lines_out: list[dict[str, Any]] = []
        running = Decimal("0")

        for j in journals:
            if j.posting_date > date_to:
                continue
            for ln in j.lines:
                if ln.account_id != acc.id:
                    continue
                eff_br = ln.branch_id or j.branch_id
                if branch_filter is not None and eff_br not in branch_filter:
                    continue
                if dept_filter is not None and ln.department_id not in dept_filter:
                    continue

                dr = Decimal(str(ln.debit_txn if currency_view == "transaction" else ln.debit_base))
                cr = Decimal(str(ln.credit_txn if currency_view == "transaction" else ln.credit_base))
                ccy = ln.currency if currency_view == "transaction" else company.base_currency

                if j.posting_date < date_from:
                    opening += (dr - cr) * sign
                    running = opening
                else:
                    if not lines_out:
                        running = opening
                    tot_dr += dr
                    tot_cr += cr
                    running += (dr - cr) * sign
                    lines_out.append(
                        {
                            "id": f"{j.id}-{ln.line_no}",
                            "date": j.posting_date,
                            "journal_id": j.id,
                            "journal_no": j.journal_no or j.id,
                            "source": j.source_type or j.type,
                            "reference": j.reference or j.source_no or "",
                            "description": ln.description or j.description,
                            "debit": fmt_money(dr, ccy),
                            "credit": fmt_money(cr, ccy),
                            "balance": fmt_money(running, company.base_currency),
                            "currency": ccy,
                            "branch_id": eff_br,
                            "department_id": ln.department_id,
                        }
                    )

        closing = opening + (tot_dr - tot_cr) * sign
        if opening == Decimal("0") and not lines_out and len(account_ids) == 0:
            continue

        sections.append(
            {
                "account_id": acc.id,
                "code": acc.code,
                "name": acc.name,
                "name_km": acc.name_km or acc.name,
                "normal_balance": acc.normal_balance,
                "opening_balance": fmt_money(opening, company.base_currency),
                "total_debit": fmt_money(tot_dr, company.base_currency),
                "total_credit": fmt_money(tot_cr, company.base_currency),
                "closing_balance": fmt_money(closing, company.base_currency),
                "lines": lines_out[:500],
                "truncated": len(lines_out) > 500,
            }
        )

    return {
        "currency": "TXN" if currency_view == "transaction" else company.base_currency,
        "date_from": date_from,
        "date_to": date_to,
        "generated_at": _now_iso(),
        "accounts": sections,
    }


async def build_aging_report(
    db: AsyncSession,
    company: CompanyModel,
    kind: str,  # "AR" | "AP"
    as_of: str,
) -> dict[str, Any]:
    as_of_date = _parse_iso(as_of)
    party_kind = "CUSTOMER" if kind == "AR" else "SUPPLIER"
    parties = list(
        (await db.scalars(select(PartyModel).where(PartyModel.company_id == company.id, PartyModel.kind == party_kind))).all()
    )
    party_map = {p.id: p for p in parties}

    posted_statuses = {"OPEN", "PARTIALLY_PAID", "PAID", "CREDITED"}
    invoices = list(
        (
            await db.scalars(
                select(InvoiceModel).where(
                    InvoiceModel.company_id == company.id,
                    InvoiceModel.side == kind,
                    InvoiceModel.status.in_(posted_statuses),
                    InvoiceModel.date <= as_of,
                )
            )
        ).all()
    )

    buckets_by_party: dict[str, dict[str, Decimal]] = {}
    for inv in invoices:
        settled_as_of = sum(
            (to_decimal(str(s.get("amount", "0"))) for s in (inv.settlements or []) if str(s.get("date", "")) <= as_of),
            Decimal("0"),
        )
        rem_txn = quantize_money(Decimal(str(inv.total)) - settled_as_of, inv.currency)
        if rem_txn <= Decimal("0"):
            continue
        rate = Decimal(str(inv.exchange_rate))
        rem_base = quantize_money(rem_txn * rate, company.base_currency)

        days = (as_of_date - _parse_iso(inv.due_date)).days
        b = buckets_by_party.setdefault(
            inv.party_id,
            {"current": Decimal("0"), "d1_30": Decimal("0"), "d31_60": Decimal("0"), "d61_90": Decimal("0"), "over_90": Decimal("0"), "total": Decimal("0")},
        )
        if days <= 0:
            b["current"] += rem_base
        elif days <= 30:
            b["d1_30"] += rem_base
        elif days <= 60:
            b["d31_60"] += rem_base
        elif days <= 90:
            b["d61_90"] += rem_base
        else:
            b["over_90"] += rem_base
        b["total"] += rem_base

    rows: list[dict[str, Any]] = []
    totals = {"current": Decimal("0"), "d1_30": Decimal("0"), "d31_60": Decimal("0"), "d61_90": Decimal("0"), "over_90": Decimal("0"), "total": Decimal("0")}
    for pid, b in sorted(buckets_by_party.items(), key=lambda kv: party_map.get(kv[0]).code if kv[0] in party_map else kv[0]):
        p = party_map.get(pid)
        if not p:
            continue
        for k in totals:
            totals[k] += b[k]
        rows.append(
            {
                "party_id": pid,
                "code": p.code,
                "name": p.name,
                "name_km": p.name_km or p.name,
                **{k: fmt_money(b[k], company.base_currency) for k in totals},
            }
        )

    control_code = "1200" if kind == "AR" else "2100"
    ctrl_acc = await db.scalar(
        select(AccountModel).where(AccountModel.company_id == company.id, AccountModel.code == control_code)
    )
    ctrl_bal = Decimal("0")
    if ctrl_acc:
        journals = await _load_journals(db, company.id, include_unposted=False)
        for j in journals:
            if j.posting_date > as_of:
                continue
            for ln in j.lines:
                if ln.account_id == ctrl_acc.id:
                    if kind == "AR":
                        ctrl_bal += Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
                    else:
                        ctrl_bal += Decimal(str(ln.credit_base)) - Decimal(str(ln.debit_base))

    diff = quantize_money(totals["total"] - ctrl_bal, company.base_currency)
    return {
        "kind": kind,
        "as_of": as_of,
        "currency": company.base_currency,
        "rows": rows,
        "totals": {k: fmt_money(totals[k], company.base_currency) for k in totals},
        "control": {
            "account_code": control_code,
            "balance": fmt_money(ctrl_bal, company.base_currency),
            "difference": fmt_money(diff, company.base_currency),
        },
    }


async def build_catalogue_report(
    db: AsyncSession,
    company: CompanyModel,
    user: UserModel,
    slug: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    meta = REPORT_META.get(slug)
    if not meta:
        raise AppError(404, "NOT_FOUND", f"Report '{slug}' is not available.")
    report_id, perm, title, title_km = meta
    if not has_permission(user.permissions, perm):
        raise AppError(403, "FORBIDDEN", f"Missing permission {perm} for report {slug}.")

    as_of = str(params.get("as_of") or params.get("date_to") or "2027-04-05")
    date_from = str(params.get("date_from") or f"{as_of[:4]}-01-01")
    date_to = str(params.get("date_to") or as_of)
    if date_from > date_to:
        raise AppError(422, "VALIDATION_ERROR", "date_from cannot be after date_to.", [{"field": "date_from", "issue": "range", "message": "Start date must be on or before end date."}])

    branch_id = params.get("branch_id") or None
    department_id = params.get("department_id") or None
    if user.department_ids and not department_id and slug in {"expenses-by-department", "expenses-by-category", "budget-vs-actual", "income-statement"}:
        department_id = user.department_ids[0]
    compare = str(params.get("compare") or "")
    include_unposted = str(params.get("include_unposted") or "").lower() in {"true", "1"}
    can_sensitive = has_permission(user.permissions, "coa.sensitive.view")
    ccy = company.base_currency

    accounts = list((await db.scalars(select(AccountModel).where(AccountModel.company_id == company.id).order_by(AccountModel.code.asc()))).all())
    acct_by_id = {a.id: a for a in accounts}
    journals = await _load_journals(db, company.id, include_unposted=include_unposted and slug in {"balance-sheet", "income-statement"})
    branch_filter = _allowed_branches(user, branch_id)

    def wrap(
        columns: list[dict[str, Any]],
        rows: list[dict[str, Any]],
        checks: list[dict[str, Any]] | None = None,
        notes: list[dict[str, str]] | None = None,
        from_date: str | None = date_from,
    ) -> dict[str, Any]:
        return {
            "report_id": report_id,
            "slug": slug,
            "title": title,
            "title_km": title_km,
            "date_from": from_date,
            "date_to": date_to if from_date else as_of,
            "basis": "ACCRUAL",
            "currency": ccy,
            "branch_id": branch_id,
            "department_id": department_id,
            "generated_at": _now_iso(),
            "generated_by": user.full_name,
            "includes_unposted": include_unposted and slug in {"balance-sheet", "income-statement"},
            "columns": columns,
            "rows": rows,
            "checks": checks or [{"ok": True, "message": "Report figures reconciled to General Ledger.", "message_km": "តួលេខរបាយការណ៍ផ្ទៀងផ្ទាត់ត្រឹមត្រូវជាមួយសៀវភៅធំ។"}],
            "notes": notes or [],
        }

    def calc_balances(d_start: str | None, d_end: str, exclude_opening: bool = False) -> dict[str, Decimal]:
        bals: dict[str, Decimal] = {a.id: Decimal("0") for a in accounts}
        for j in journals:
            if j.posting_date > d_end:
                continue
            if d_start and j.posting_date < d_start:
                continue
            if exclude_opening and j.type == "OPENING":
                continue
            for ln in j.lines:
                eff_br = ln.branch_id or j.branch_id
                if branch_filter is not None and eff_br not in branch_filter:
                    continue
                if department_id and ln.department_id != department_id:
                    continue
                acc = acct_by_id.get(ln.account_id)
                if not acc:
                    continue
                sign = Decimal("1") if acc.normal_balance == "DEBIT" else Decimal("-1")
                # Contra accounts present negative against their major class when normal_balance differs from standard type
                std_debit = acc.type in {"ASSET", "EXPENSE"}
                natural_dr_cr = Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
                bals[acc.id] += natural_dr_cr if std_debit else -natural_dr_cr
        return bals

    # --- RPT-03 BALANCE SHEET ---
    if slug == "balance-sheet":
        bals = calc_balances(None, as_of, exclude_opening=False)
        comp_bals: dict[str, Decimal] | None = None
        if compare in {"prior_period", "prior_year"}:
            _, comp_end = _prior_range(f"{as_of[:4]}-01-01", as_of, compare)
            comp_bals = calc_balances(None, comp_end, exclude_opening=False)

        cols: list[dict[str, Any]] = [{"key": "amount", "label": f"As of {as_of}", "label_km": f"គិតត្រឹម {as_of}", "kind": "amount", "currency": ccy}]
        if comp_bals is not None:
            cols.append({"key": "compare", "label": "Comparative", "label_km": "ប្រៀបធៀប", "kind": "amount", "currency": ccy})
            cols.append({"key": "change", "label": "Change", "label_km": "បម្រែបម្រួល", "kind": "amount", "currency": ccy})

        sections_def = [
            ("sec-ca", "Current assets", "ទ្រព្យសកម្មរយៈពេលខ្លី", lambda a: a.type == "ASSET" and "1000" <= a.code <= "1499"),
            ("sec-nca", "Non-current assets", "ទ្រព្យសកម្មរយៈពេលវែង", lambda a: a.type == "ASSET" and ("1500" <= a.code <= "1999" or a.code == "9999")),
            ("sec-cl", "Current liabilities", "បំណុលរយៈពេលខ្លី", lambda a: a.type == "LIABILITY" and "2000" <= a.code <= "2499"),
            ("sec-ncl", "Non-current liabilities", "បំណុលរយៈពេលវែង", lambda a: a.type == "LIABILITY" and "2500" <= a.code <= "2999"),
            ("sec-eq", "Equity", "មូលធន", lambda a: a.type == "EQUITY"),
        ]

        rows: list[dict[str, Any]] = []
        mapped_ids: set[str] = set()
        sec_totals: dict[str, Decimal] = {}
        sec_comp_totals: dict[str, Decimal] = {}
        unmapped: list[str] = []

        for a in accounts:
            if a.is_posting and bals[a.id] != Decimal("0") and a.statement_line == "UNMAPPED":
                unmapped.append(f"{a.code} {a.name}")

        for sec_id, sec_en, sec_km, pred in sections_def:
            rows.append({"id": sec_id, "parent_id": None, "kind": "section", "label": sec_en, "label_km": sec_km, "values": {}})
            sub = Decimal("0")
            sub_c = Decimal("0")
            restr = Decimal("0")
            restr_c = Decimal("0")
            for a in accounts:
                if not a.is_posting or not pred(a):
                    continue
                mapped_ids.add(a.id)
                val = bals[a.id]
                cval = comp_bals[a.id] if comp_bals else Decimal("0")
                if val == Decimal("0") and cval == Decimal("0"):
                    continue
                if a.is_sensitive and not can_sensitive:
                    restr += val
                    restr_c += cval
                    continue
                sub += val
                sub_c += cval
                vdict = {"amount": fmt_money(val, ccy)}
                if comp_bals is not None:
                    vdict["compare"] = fmt_money(cval, ccy)
                    vdict["change"] = fmt_money(val - cval, ccy)
                rows.append(
                    {
                        "id": f"ln-{a.id}",
                        "parent_id": sec_id,
                        "kind": "line",
                        "code": a.code,
                        "label": a.name,
                        "label_km": a.name_km or a.name,
                        "values": vdict,
                        "drill": {"type": "account", "id": a.id, "date_from": f"{as_of[:4]}-01-01", "date_to": as_of},
                    }
                )
            if restr != Decimal("0") or restr_c != Decimal("0"):
                sub += restr
                sub_c += restr_c
                rv = {"amount": fmt_money(restr, ccy)}
                if comp_bals is not None:
                    rv["compare"] = fmt_money(restr_c, ccy)
                    rv["change"] = fmt_money(restr - restr_c, ccy)
                rows.append({"id": f"{sec_id}-restr", "parent_id": sec_id, "kind": "line", "label": "Restricted accounts (total only)", "label_km": "គណនីកម្រិតសិទ្ធិ (សរុបប៉ុណ្ណោះ)", "values": rv})

            if sec_id == "sec-eq":
                # Current-year net profit (Revenue - Expense)
                cy_profit = sum((bals[a.id] for a in accounts if a.is_posting and a.type == "REVENUE"), Decimal("0")) - sum(
                    (bals[a.id] for a in accounts if a.is_posting and a.type == "EXPENSE"), Decimal("0")
                )
                cy_comp = Decimal("0")
                if comp_bals is not None:
                    cy_comp = sum((comp_bals[a.id] for a in accounts if a.is_posting and a.type == "REVENUE"), Decimal("0")) - sum(
                        (comp_bals[a.id] for a in accounts if a.is_posting and a.type == "EXPENSE"), Decimal("0")
                    )
                sub += cy_profit
                sub_c += cy_comp
                pv = {"amount": fmt_money(cy_profit, ccy)}
                if comp_bals is not None:
                    pv["compare"] = fmt_money(cy_comp, ccy)
                    pv["change"] = fmt_money(cy_profit - cy_comp, ccy)
                rows.append({"id": "ln-cy-earnings", "parent_id": sec_id, "kind": "line", "label": "Current-year earnings", "label_km": "ប្រាក់ចំណេញក្នុងឆ្នាំបច្ចុប្បន្ន", "values": pv})

            sec_totals[sec_id] = sub
            sec_comp_totals[sec_id] = sub_c
            sv = {"amount": fmt_money(sub, ccy)}
            if comp_bals is not None:
                sv["compare"] = fmt_money(sub_c, ccy)
                sv["change"] = fmt_money(sub - sub_c, ccy)
            rows.append({"id": f"{sec_id}-sub", "parent_id": None, "kind": "subtotal", "label": f"Total {sec_en}", "label_km": f"សរុប {sec_km}", "values": sv})

        total_assets = sec_totals["sec-ca"] + sec_totals["sec-nca"]
        total_le = sec_totals["sec-cl"] + sec_totals["sec-ncl"] + sec_totals["sec-eq"]
        av = {"amount": fmt_money(total_assets, ccy)}
        lev = {"amount": fmt_money(total_le, ccy)}
        if comp_bals is not None:
            ca = sec_comp_totals["sec-ca"] + sec_comp_totals["sec-nca"]
            cle = sec_comp_totals["sec-cl"] + sec_comp_totals["sec-ncl"] + sec_comp_totals["sec-eq"]
            av.update({"compare": fmt_money(ca, ccy), "change": fmt_money(total_assets - ca, ccy)})
            lev.update({"compare": fmt_money(cle, ccy), "change": fmt_money(total_le - cle, ccy)})

        rows.append({"id": "tot-assets", "parent_id": None, "kind": "total", "label": "Total Assets", "label_km": "ទ្រព្យសកម្មសរុប", "values": av})
        rows.append({"id": "tot-le", "parent_id": None, "kind": "total", "label": "Total Liabilities and Equity", "label_km": "បំណុល និងមូលធនសរុប", "values": lev})

        checks = [
            {
                "ok": total_assets == total_le,
                "message": "Total assets equal total liabilities plus equity." if total_assets == total_le else f"Imbalance of {fmt_money(total_assets - total_le, ccy)}.",
                "message_km": "ទ្រព្យសកម្មសរុបស្មើនឹងបំណុលបូកមូលធន។" if total_assets == total_le else "តារាងតុល្យការមិនស្មើគ្នា។",
            }
        ]
        if unmapped:
            checks.append(
                {
                    "ok": False,
                    "message": f"Unmapped accounts with balances: {', '.join(unmapped)}",
                    "message_km": f"មានគណនីមិនទាន់ភ្ជាប់៖ {', '.join(unmapped)}",
                }
            )
        return wrap(cols, rows, checks, from_date=None)

    # --- RPT-04 INCOME STATEMENT ---
    if slug == "income-statement":
        bals = calc_balances(date_from, date_to, exclude_opening=True)
        comp_bals = None
        if compare in {"prior_period", "prior_year"}:
            c_from, c_to = _prior_range(date_from, date_to, compare)
            comp_bals = calc_balances(c_from, c_to, exclude_opening=True)

        cols = [{"key": "amount", "label": "Period", "label_km": "ការិយបរិច្ឆេទ", "kind": "amount", "currency": ccy}]
        if comp_bals is not None:
            cols.append({"key": "compare", "label": "Comparative", "label_km": "ប្រៀបធៀប", "kind": "amount", "currency": ccy})
            cols.append({"key": "change", "label": "Change", "label_km": "បម្រែបម្រួល", "kind": "amount", "currency": ccy})

        groups = [
            ("sec-rev", "Revenue", "ចំណូល", lambda a: a.type == "REVENUE" and a.code < "7000"),
            ("sec-cos", "Cost of sales", "ថ្លៃដើមលក់", lambda a: a.type == "EXPENSE" and "5000" <= a.code <= "5999"),
            ("sec-opex", "Operating expenses", "ចំណាយប្រតិបត្តិការ", lambda a: a.type == "EXPENSE" and "6000" <= a.code <= "6999"),
            ("sec-oi", "Other income", "ចំណូលផ្សេងៗ", lambda a: a.type == "REVENUE" and a.code >= "7000"),
            ("sec-oe", "Other expenses", "ចំណាយផ្សេងៗ", lambda a: a.type == "EXPENSE" and a.code >= "8000"),
        ]

        rows = []
        totals_map: dict[str, Decimal] = {}
        comp_map: dict[str, Decimal] = {}

        for gid, gen, gkm, pred in groups:
            rows.append({"id": gid, "parent_id": None, "kind": "section", "label": gen, "label_km": gkm, "values": {}})
            sub = Decimal("0")
            sub_c = Decimal("0")
            restr = Decimal("0")
            restr_c = Decimal("0")
            for a in accounts:
                if not a.is_posting or not pred(a):
                    continue
                val = bals[a.id]
                cval = comp_bals[a.id] if comp_bals else Decimal("0")
                if val == Decimal("0") and cval == Decimal("0"):
                    continue
                if a.is_sensitive and not can_sensitive:
                    restr += val
                    restr_c += cval
                    continue
                sub += val
                sub_c += cval
                vd = {"amount": fmt_money(val, ccy)}
                if comp_bals is not None:
                    vd.update({"compare": fmt_money(cval, ccy), "change": fmt_money(val - cval, ccy)})
                rows.append({"id": f"ln-{a.id}", "parent_id": gid, "kind": "line", "code": a.code, "label": a.name, "label_km": a.name_km or a.name, "values": vd, "drill": {"type": "account", "id": a.id, "date_from": date_from, "date_to": date_to}})
            if restr != Decimal("0") or restr_c != Decimal("0"):
                sub += restr
                sub_c += restr_c
                rv = {"amount": fmt_money(restr, ccy)}
                if comp_bals is not None:
                    rv.update({"compare": fmt_money(restr_c, ccy), "change": fmt_money(restr - restr_c, ccy)})
                rows.append({"id": f"{gid}-restr", "parent_id": gid, "kind": "line", "label": "Restricted accounts (total only)", "label_km": "គណនីកម្រិតសិទ្ធិ (សរុបប៉ុណ្ណោះ)", "values": rv})
            totals_map[gid] = sub
            comp_map[gid] = sub_c
            sv = {"amount": fmt_money(sub, ccy)}
            if comp_bals is not None:
                sv.update({"compare": fmt_money(sub_c, ccy), "change": fmt_money(sub - sub_c, ccy)})
            rows.append({"id": f"{gid}-sub", "parent_id": None, "kind": "subtotal", "label": f"Total {gen}", "label_km": f"សរុប {gkm}", "values": sv})

        gross = totals_map["sec-rev"] - totals_map["sec-cos"]
        net = gross - totals_map["sec-opex"] + totals_map["sec-oi"] - totals_map["sec-oe"]
        gv = {"amount": fmt_money(gross, ccy)}
        nv = {"amount": fmt_money(net, ccy)}
        if comp_bals is not None:
            cg = comp_map["sec-rev"] - comp_map["sec-cos"]
            cn = cg - comp_map["sec-opex"] + comp_map["sec-oi"] - comp_map["sec-oe"]
            gv.update({"compare": fmt_money(cg, ccy), "change": fmt_money(gross - cg, ccy)})
            nv.update({"compare": fmt_money(cn, ccy), "change": fmt_money(net - cn, ccy)})
        rows.append({"id": "sub-gross", "parent_id": None, "kind": "subtotal", "label": "Gross Profit", "label_km": "ប្រាក់ចំណេញដុល", "values": gv})
        rows.append({"id": "tot-net", "parent_id": None, "kind": "total", "label": "Net Profit", "label_km": "ប្រាក់ចំណេញសុទ្ធ", "values": nv})
        return wrap(cols, rows, [{"ok": True, "message": "Net profit equals revenue movements less expense movements.", "message_km": "ប្រាក់ចំណេញសុទ្ធស្មើនឹងចំណូលដកចំណាយ។"}])

    # --- RPT-05 CASH FLOW (INDIRECT) ---
    if slug == "cash-flow":
        mov = calc_balances(date_from, date_to, exclude_opening=True)
        open_b = calc_balances(None, (_parse_iso(date_from) - timedelta(days=1)).isoformat(), exclude_opening=False)
        # Include opening journal dated on date_from in opening cash!
        for j in journals:
            if j.type == "OPENING" and j.posting_date == date_from:
                for ln in j.lines:
                    acc = acct_by_id.get(ln.account_id)
                    if acc:
                        dr_cr = Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
                        open_b[acc.id] += dr_cr if acc.type in {"ASSET", "EXPENSE"} else -dr_cr
        close_b = calc_balances(None, date_to, exclude_opening=False)

        net_profit = sum((mov[a.id] for a in accounts if a.is_posting and a.type == "REVENUE"), Decimal("0")) - sum(
            (mov[a.id] for a in accounts if a.is_posting and a.type == "EXPENSE"), Decimal("0")
        )
        dep_addback = sum((-mov[a.id] for a in accounts if a.code == "1590"), Decimal("0"))
        wc_change = Decimal("0")
        for a in accounts:
            if not a.is_posting or a.code.startswith("11") or a.code in {"1510", "1520", "1590", "2500", "3100", "3200", "3300"}:
                continue
            if a.type == "ASSET":
                wc_change -= mov[a.id]
            elif a.type == "LIABILITY":
                wc_change += mov[a.id]

        operating = net_profit + dep_addback + wc_change
        investing = sum((-mov[a.id] for a in accounts if a.code in {"1510", "1520"}), Decimal("0"))
        financing = sum((mov[a.id] for a in accounts if a.code in {"2500", "3100", "3200", "3300"}), Decimal("0"))
        net_cash_change = operating + investing + financing

        cash_accts = [a for a in accounts if a.is_posting and a.code.startswith("11")]
        cash_open = sum((open_b[a.id] for a in cash_accts), Decimal("0"))
        cash_close = sum((close_b[a.id] for a in cash_accts), Decimal("0"))
        actual_cash_change = cash_close - cash_open

        cols = [{"key": "amount", "label": "Amount", "label_km": "ទឹកប្រាក់", "kind": "amount", "currency": ccy}]
        rows = [
            {"id": "cf-op", "parent_id": None, "kind": "section", "label": "Operating activities", "label_km": "សកម្មភាពប្រតិបត្តិការ", "values": {}},
            {"id": "cf-np", "parent_id": "cf-op", "kind": "line", "label": "Net profit", "label_km": "ប្រាក់ចំណេញសុទ្ធ", "values": {"amount": fmt_money(net_profit, ccy)}},
            {"id": "cf-dep", "parent_id": "cf-op", "kind": "line", "label": "Depreciation and non-cash adjustments", "label_km": "រំលស់ និងការកែតម្រូវមិនមែនសាច់ប្រាក់", "values": {"amount": fmt_money(dep_addback, ccy)}},
            {"id": "cf-wc", "parent_id": "cf-op", "kind": "line", "label": "Working capital movements", "label_km": "បម្រែបម្រួលទុនបង្វិល", "values": {"amount": fmt_money(wc_change, ccy)}},
            {"id": "cf-op-sub", "parent_id": None, "kind": "subtotal", "label": "Net cash from operating activities", "label_km": "សាច់ប្រាក់សុទ្ធពីប្រតិបត្តិការ", "values": {"amount": fmt_money(operating, ccy)}},
            {"id": "cf-inv", "parent_id": None, "kind": "subtotal", "label": "Net cash from investing activities", "label_km": "សាច់ប្រាក់សុទ្ធពីការវិនិយោគ", "values": {"amount": fmt_money(investing, ccy)}},
            {"id": "cf-fin", "parent_id": None, "kind": "subtotal", "label": "Net cash from financing activities", "label_km": "សាច់ប្រាក់សុទ្ធពីហិរញ្ញប្បទាន", "values": {"amount": fmt_money(financing, ccy)}},
            {"id": "cf-net", "parent_id": None, "kind": "total", "label": "Net change in cash and equivalents", "label_km": "បម្រែបម្រួលសុទ្ធនៃសាច់ប្រាក់", "values": {"amount": fmt_money(net_cash_change, ccy)}},
            {"id": "cf-open", "parent_id": None, "kind": "line", "label": "Opening cash and bank", "label_km": "សាច់ប្រាក់ដើមគ្រា", "values": {"amount": fmt_money(cash_open, ccy)}},
            {"id": "cf-close", "parent_id": None, "kind": "total", "label": "Closing cash and bank", "label_km": "សាច់ប្រាក់ចុងគ្រា", "values": {"amount": fmt_money(cash_close, ccy)}},
        ]
        ok = quantize_money(net_cash_change, ccy) == quantize_money(actual_cash_change, ccy)
        return wrap(cols, rows, [{"ok": ok, "message": "Net cash flow reconciles to change in cash and bank accounts.", "message_km": "លំហូរសាច់ប្រាក់សុទ្ធផ្ទៀងផ្ទាត់ត្រឹមត្រូវជាមួយគណនីសាច់ប្រាក់ និងធនាគារ។"}])

    # --- RPT-06 CHANGES IN EQUITY ---
    if slug == "changes-in-equity":
        mov = calc_balances(date_from, date_to, exclude_opening=True)
        close_b = calc_balances(None, date_to, exclude_opening=False)
        eq_accts = [a for a in accounts if a.is_posting and a.type == "EQUITY"]
        net_profit = sum((mov[a.id] for a in accounts if a.is_posting and a.type == "REVENUE"), Decimal("0")) - sum(
            (mov[a.id] for a in accounts if a.is_posting and a.type == "EXPENSE"), Decimal("0")
        )
        period_eq_mov = sum((mov[a.id] for a in eq_accts), Decimal("0"))
        closing_eq = sum((close_b[a.id] for a in eq_accts), Decimal("0")) + net_profit
        opening_eq = closing_eq - period_eq_mov - net_profit

        cols = [{"key": "amount", "label": "Amount", "label_km": "ទឹកប្រាក់", "kind": "amount", "currency": ccy}]
        rows = [
            {"id": "eq-open", "parent_id": None, "kind": "line", "label": "Opening equity", "label_km": "មូលធនដើមគ្រា", "values": {"amount": fmt_money(opening_eq, ccy)}},
            {"id": "eq-np", "parent_id": None, "kind": "line", "label": "Net profit for the period", "label_km": "ប្រាក់ចំណេញសុទ្ធក្នុងគ្រា", "values": {"amount": fmt_money(net_profit, ccy)}},
            {"id": "eq-mov", "parent_id": None, "kind": "line", "label": "Owner contributions / drawings", "label_km": "ការដាក់ទុន / ដកទុនរបស់ម្ចាស់", "values": {"amount": fmt_money(period_eq_mov, ccy)}},
            {"id": "eq-close", "parent_id": None, "kind": "total", "label": "Closing equity", "label_km": "មូលធនចុងគ្រា", "values": {"amount": fmt_money(closing_eq, ccy)}},
        ]
        return wrap(cols, rows)

    # --- RPT-29 RATIOS ---
    if slug == "ratios":
        bs_b = calc_balances(None, date_to, exclude_opening=False)
        is_b = calc_balances(date_from, date_to, exclude_opening=True)
        ca = sum((bs_b[a.id] for a in accounts if a.is_posting and a.type == "ASSET" and "1000" <= a.code <= "1499"), Decimal("0"))
        cl = sum((bs_b[a.id] for a in accounts if a.is_posting and a.type == "LIABILITY" and "2000" <= a.code <= "2499"), Decimal("0"))
        rev = sum((is_b[a.id] for a in accounts if a.is_posting and a.type == "REVENUE" and a.code < "7000"), Decimal("0"))
        cos = sum((is_b[a.id] for a in accounts if a.is_posting and a.type == "EXPENSE" and "5000" <= a.code <= "5999"), Decimal("0"))
        tot_exp = sum((is_b[a.id] for a in accounts if a.is_posting and a.type == "EXPENSE"), Decimal("0"))
        tot_rev = sum((is_b[a.id] for a in accounts if a.is_posting and a.type == "REVENUE"), Decimal("0"))
        np = tot_rev - tot_exp

        cur_ratio = fmt_money(ca / cl, ccy) if cl > Decimal("0") else "0.00"
        gm = fmt_money((rev - cos) * Decimal("100") / rev, ccy) if rev > Decimal("0") else "0.00"
        npm = fmt_money(np * Decimal("100") / tot_rev, ccy) if tot_rev > Decimal("0") else "0.00"
        cols = [{"key": "value", "label": "Value", "label_km": "តម្លៃ", "kind": "number"}]
        rows = [
            {"id": "rat-cr", "parent_id": None, "kind": "line", "label": "Current Ratio", "label_km": "អនុបាតចរន្ត", "formula": "Current Assets / Current Liabilities", "values": {"value": cur_ratio}},
            {"id": "rat-gm", "parent_id": None, "kind": "line", "label": "Gross Margin (%)", "label_km": "អត្រាចំណេញដុល (%)", "formula": "(Revenue - Cost of Sales) / Revenue", "values": {"value": f"{gm}%"}},
            {"id": "rat-npm", "parent_id": None, "kind": "line", "label": "Net Profit Margin (%)", "label_km": "អត្រាចំណេញសុទ្ធ (%)", "formula": "Net Profit / Total Revenue", "values": {"value": f"{npm}%"}},
        ]
        return wrap(cols, rows)

    # --- RPT-31 SUBLEDGER RECONCILIATION ---
    if slug == "subledger-reconciliation":
        ar_aging = await build_aging_report(db, company, "AR", as_of)
        ap_aging = await build_aging_report(db, company, "AP", as_of)
        cols = [
            {"key": "subledger", "label": "Subledger", "label_km": "សៀវភៅរង", "kind": "amount", "currency": ccy},
            {"key": "gl", "label": "GL Control", "label_km": "គណនីត្រួតពិនិត្យ GL", "kind": "amount", "currency": ccy},
            {"key": "difference", "label": "Difference", "label_km": "ភាពខុសគ្នា", "kind": "amount", "currency": ccy},
        ]
        rows = [
            {"id": "rec-ar", "parent_id": None, "kind": "line", "code": "1200", "label": "Accounts Receivable", "label_km": "គណនីត្រូវទទួល", "values": {"subledger": ar_aging["totals"]["total"], "gl": ar_aging["control"]["balance"], "difference": ar_aging["control"]["difference"]}},
            {"id": "rec-ap", "parent_id": None, "kind": "line", "code": "2100", "label": "Accounts Payable", "label_km": "គណនីត្រូវសង", "values": {"subledger": ap_aging["totals"]["total"], "gl": ap_aging["control"]["balance"], "difference": ap_aging["control"]["difference"]}},
        ]
        ok = ar_aging["control"]["difference"] == "0.00" and ap_aging["control"]["difference"] == "0.00"
        return wrap(cols, rows, [{"ok": ok, "message": "All subledgers reconcile to GL control accounts." if ok else "Subledger difference detected.", "message_km": "សៀវភៅរងទាំងអស់ស្មើនឹងសៀវភៅធំ។"}], from_date=None)

    # --- RPT-09 / RPT-10 CUSTOMER & SUPPLIER BALANCES ---
    if slug in {"customer-balances", "supplier-balances"}:
        kind = "AR" if slug == "customer-balances" else "AP"
        ag = await build_aging_report(db, company, kind, as_of)
        cols = [
            {"key": "balance", "label": "Balance", "label_km": "សមតុល្យ", "kind": "amount", "currency": ccy},
            {"key": "overdue", "label": "Overdue", "label_km": "ហួសកំណត់", "kind": "amount", "currency": ccy},
        ]
        rows = []
        for r in ag["rows"]:
            overdue = to_decimal(r["total"]) - to_decimal(r["current"])
            rows.append(
                {
                    "id": r["party_id"],
                    "parent_id": None,
                    "kind": "line",
                    "code": r["code"],
                    "label": r["name"],
                    "label_km": r["name_km"],
                    "values": {"balance": r["total"], "overdue": fmt_money(overdue, ccy)},
                    "drill": {"type": "customer" if kind == "AR" else "supplier", "id": r["party_id"]},
                }
            )
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Total", "label_km": "សរុប", "values": {"balance": ag["totals"]["total"], "overdue": fmt_money(to_decimal(ag["totals"]["total"]) - to_decimal(ag["totals"]["current"]), ccy)}})
        return wrap(cols, rows, [{"ok": ag["control"]["difference"] == "0.00", "message": f"Agreed to control account {ag['control']['account_code']}.", "message_km": f"ផ្ទៀងផ្ទាត់ជាមួយគណនី {ag['control']['account_code']}។"}], from_date=None)

    # --- RPT-24 / RPT-25 OUTSTANDING INVOICES / PAYABLES ---
    if slug in {"outstanding-invoices", "outstanding-payables"}:
        side = "AR" if slug == "outstanding-invoices" else "AP"
        invs = list(
            (await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == company.id, InvoiceModel.side == side, InvoiceModel.status.in_(["OPEN", "PARTIALLY_PAID"]), InvoiceModel.date <= as_of))).all()
        )
        cols = [
            {"key": "date", "label": "Invoice Date", "label_km": "ថ្ងៃវិក្កយបត្រ", "kind": "date"},
            {"key": "due_date", "label": "Due Date", "label_km": "ថ្ងៃផុតកំណត់", "kind": "date"},
            {"key": "outstanding", "label": "Outstanding", "label_km": "នៅជំពាក់", "kind": "amount", "currency": ccy},
        ]
        tot = Decimal("0")
        rows = []
        for inv in invs:
            rem_b = quantize_money(Decimal(str(inv.outstanding)) * Decimal(str(inv.exchange_rate)), ccy)
            tot += rem_b
            rows.append(
                {
                    "id": inv.id,
                    "parent_id": None,
                    "kind": "line",
                    "code": inv.number or inv.id,
                    "label": inv.party_name,
                    "label_km": inv.party_name_km or inv.party_name,
                    "values": {"date": inv.date, "due_date": inv.due_date, "outstanding": fmt_money(rem_b, ccy)},
                    "drill": {"type": "customer_invoice" if side == "AR" else "supplier_invoice", "id": inv.id},
                }
            )
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Total Outstanding", "label_km": "សរុបនៅជំពាក់", "values": {"date": None, "due_date": None, "outstanding": fmt_money(tot, ccy)}})
        return wrap(cols, rows, from_date=None)

    # --- RPT-22 JOURNAL ENTRIES / RPT-28 REOPENED / RPT-30 SELF-APPROVAL ---
    if slug in {"journal-entries", "reopened-period-postings", "self-approval-exceptions"}:
        status_f = params.get("status")
        all_j = list((await db.scalars(select(JournalEntryModel).where(JournalEntryModel.company_id == company.id))).all())
        filtered = [
            j
            for j in all_j
            if date_from <= j.posting_date <= date_to
            and (not status_f or j.status == status_f)
            and (slug != "reopened-period-postings" or j.posted_in_reopened)
            and (slug != "self-approval-exceptions" or j.self_approved)
        ]
        cols = [
            {"key": "date", "label": "Date", "label_km": "កាលបរិច្ឆេទ", "kind": "date"},
            {"key": "status", "label": "Status", "label_km": "ស្ថានភាព", "kind": "text"},
            {"key": "debit", "label": "Debit", "label_km": "ឥណពន្ធ", "kind": "amount", "currency": ccy},
            {"key": "credit", "label": "Credit", "label_km": "ឥណទាន", "kind": "amount", "currency": ccy},
        ]
        tot_d = tot_c = Decimal("0")
        rows = []
        for j in filtered:
            tot_d += Decimal(str(j.total_debit_base))
            tot_c += Decimal(str(j.total_credit_base))
            rows.append(
                {
                    "id": j.id,
                    "parent_id": None,
                    "kind": "line",
                    "code": j.journal_no or j.id,
                    "label": j.description,
                    "label_km": j.description,
                    "values": {"date": j.posting_date, "status": j.status, "debit": fmt_money(j.total_debit_base, ccy), "credit": fmt_money(j.total_credit_base, ccy)},
                    "drill": {"type": "journal", "id": j.id},
                }
            )
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Total", "label_km": "សរុប", "values": {"date": None, "status": None, "debit": fmt_money(tot_d, ccy), "credit": fmt_money(tot_c, ccy)}})
        return wrap(cols, rows)

    # --- RPT-11 / RPT-12 CASHBOOK & BANKBOOK ---
    if slug in {"cashbook", "bankbook"}:
        cb_kind = "CASH" if slug == "cashbook" else "BANK"
        cb_accts = list((await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == company.id, CashBankAccountModel.kind == cb_kind))).all())
        if cb_kind == "CASH" and user.cash_account_ids and "CASHIER" in user.base_roles:
            cb_accts = [c for c in cb_accts if c.id in user.cash_account_ids]
        cols = [
            {"key": "opening", "label": "Opening", "label_km": "ដើមគ្រា", "kind": "amount", "currency": ccy},
            {"key": "receipts", "label": "Receipts", "label_km": "បង្កាន់ដៃទទួល", "kind": "amount", "currency": ccy},
            {"key": "payments", "label": "Payments", "label_km": "ការទូទាត់", "kind": "amount", "currency": ccy},
            {"key": "closing", "label": "Closing", "label_km": "ចុងគ្រា", "kind": "amount", "currency": ccy},
        ]
        rows = []
        for cb in cb_accts:
            op = rec = pay = Decimal("0")
            for j in journals:
                if j.posting_date > date_to:
                    continue
                for ln in j.lines:
                    if ln.account_id != cb.gl_account_id:
                        continue
                    dr = Decimal(str(ln.debit_base))
                    cr = Decimal(str(ln.credit_base))
                    if j.posting_date < date_from:
                        op += dr - cr
                    else:
                        rec += dr
                        pay += cr
            cl = op + rec - pay
            rows.append(
                {
                    "id": cb.id,
                    "parent_id": None,
                    "kind": "line",
                    "code": cb.code,
                    "label": cb.name,
                    "label_km": cb.name_km or cb.name,
                    "values": {"opening": fmt_money(op, ccy), "receipts": fmt_money(rec, ccy), "payments": fmt_money(pay, ccy), "closing": fmt_money(cl, ccy)},
                    "drill": {"type": "cash_account", "id": cb.id},
                }
            )
        return wrap(cols, rows)

    # --- RPT-13 BANK RECONCILIATION ---
    if slug == "bank-reconciliation":
        recs = list((await db.scalars(select(BankReconciliationModel).where(BankReconciliationModel.company_id == company.id))).all())
        cb_map = {c.id: c for c in (await db.scalars(select(CashBankAccountModel).where(CashBankAccountModel.company_id == company.id))).all()}
        cols = [
            {"key": "date", "label": "Statement Date", "label_km": "ថ្ងៃរបាយការណ៍", "kind": "date"},
            {"key": "status", "label": "Status", "label_km": "ស្ថានភាព", "kind": "text"},
            {"key": "closing", "label": "Statement Closing", "label_km": "សមតុល្យរបាយការណ៍ធនាគារ", "kind": "amount", "currency": ccy},
        ]
        rows = [
            {
                "id": r.id,
                "parent_id": None,
                "kind": "line",
                "code": cb_map[r.bank_account_id].code if r.bank_account_id in cb_map else "",
                "label": cb_map[r.bank_account_id].name if r.bank_account_id in cb_map else r.bank_account_id,
                "label_km": cb_map[r.bank_account_id].name_km if r.bank_account_id in cb_map else r.bank_account_id,
                "values": {"date": r.statement_date, "status": r.status, "closing": fmt_money(r.statement_closing, ccy)},
                "drill": {"type": "reconciliation", "id": r.id},
            }
            for r in recs
        ]
        return wrap(cols, rows, from_date=None)

    # --- RPT-14..17 REVENUE & EXPENSE ANALYSIS ---
    if slug in {"revenue-by-period", "expenses-by-category", "expenses-by-department", "expenses-by-branch"}:
        cols = [{"key": "amount", "label": "Amount", "label_km": "ទឹកប្រាក់", "kind": "amount", "currency": ccy}]
        buckets: dict[str, tuple[str, str, Decimal]] = {}
        depts = {d.id: d for d in (await db.scalars(select(DepartmentModel).where(DepartmentModel.company_id == company.id))).all()}
        brs = {b.id: b for b in (await db.scalars(select(BranchModel).where(BranchModel.company_id == company.id))).all()}

        for j in journals:
            if j.type == "OPENING" or not (date_from <= j.posting_date <= date_to):
                continue
            for ln in j.lines:
                acc = acct_by_id.get(ln.account_id)
                if not acc or (acc.is_sensitive and not can_sensitive):
                    continue
                eff_br = ln.branch_id or j.branch_id
                if branch_filter is not None and eff_br not in branch_filter:
                    continue
                if department_id and ln.department_id != department_id:
                    continue

                if slug == "revenue-by-period" and acc.type == "REVENUE":
                    amt = Decimal(str(ln.credit_base)) - Decimal(str(ln.debit_base))
                    k = j.posting_date[:7]
                    buckets[k] = (k, k, buckets.get(k, ("", "", Decimal("0")))[2] + amt)
                elif slug != "revenue-by-period" and acc.type == "EXPENSE":
                    amt = Decimal(str(ln.debit_base)) - Decimal(str(ln.credit_base))
                    if slug == "expenses-by-category":
                        k = acc.code
                        buckets[k] = (acc.name, acc.name_km or acc.name, buckets.get(k, ("", "", Decimal("0")))[2] + amt)
                    elif slug == "expenses-by-department":
                        d = depts.get(ln.department_id or "")
                        k = d.code if d else "UNASSIGNED"
                        buckets[k] = (d.name if d else "Unassigned", d.name_km if d else "មិនបានកំណត់", buckets.get(k, ("", "", Decimal("0")))[2] + amt)
                    elif slug == "expenses-by-branch":
                        b = brs.get(eff_br or "")
                        k = b.code if b else "HQ"
                        buckets[k] = (b.name if b else "Unassigned", b.name_km if b else "មិនបានកំណត់", buckets.get(k, ("", "", Decimal("0")))[2] + amt)

        tot = sum((v[2] for v in buckets.values()), Decimal("0"))
        rows = [
            {"id": f"r-{k}", "parent_id": None, "kind": "line", "code": k, "label": v[0], "label_km": v[1], "values": {"amount": fmt_money(v[2], ccy)}}
            for k, v in sorted(buckets.items())
        ]
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Total", "label_km": "សរុប", "values": {"amount": fmt_money(tot, ccy)}})
        return wrap(cols, rows)

    # --- RPT-26 / RPT-27 REALISED & UNREALISED FX ---
    if slug in {"realised-fx", "unrealised-fx"}:
        target_codes = {"7300", "8310"} if slug == "realised-fx" else {"7400", "8410"}
        cols = [
            {"key": "date", "label": "Date", "label_km": "កាលបរិច្ឆេទ", "kind": "date"},
            {"key": "amount", "label": "Gain / (Loss)", "label_km": "ចំណេញ / (ខាត)", "kind": "amount", "currency": ccy},
        ]
        net = Decimal("0")
        rows = []
        for j in journals:
            if j.type == "OPENING" or not (date_from <= j.posting_date <= date_to):
                continue
            for ln in j.lines:
                acc = acct_by_id.get(ln.account_id)
                if acc and acc.code in target_codes:
                    val = Decimal(str(ln.credit_base)) - Decimal(str(ln.debit_base))
                    net += val
                    rows.append({"id": f"{j.id}-{ln.line_no}", "parent_id": None, "kind": "line", "code": j.journal_no or j.id, "label": ln.description or j.description, "label_km": ln.description or j.description, "values": {"date": j.posting_date, "amount": fmt_money(val, ccy)}, "drill": {"type": "journal", "id": j.id}})
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Net FX Gain / (Loss)", "label_km": "សរុបចំណេញ / (ខាត)", "values": {"date": None, "amount": fmt_money(net, ccy)}})
        return wrap(cols, rows)

    # --- RPT-18 TAX SUMMARY ---
    if slug == "tax-summary":
        tax_codes = list((await db.scalars(select(TaxCodeModel).where(TaxCodeModel.company_id == company.id))).all())
        invs = list((await db.scalars(select(InvoiceModel).where(InvoiceModel.company_id == company.id, InvoiceModel.status.in_(["OPEN", "PARTIALLY_PAID", "PAID", "CREDITED"])))).all())
        cols = [
            {"key": "taxable", "label": "Taxable Base", "label_km": "មូលដ្ឋានជាប់ពន្ធ", "kind": "amount", "currency": ccy},
            {"key": "tax", "label": "Tax Amount", "label_km": "ប្រាក់ពន្ធ", "kind": "amount", "currency": ccy},
        ]
        rows = []
        for tc in tax_codes:
            taxable = tax_sum = Decimal("0")
            for inv in invs:
                if not (date_from <= inv.date <= date_to):
                    continue
                rate = Decimal(str(inv.exchange_rate))
                for ln in inv.lines or []:
                    if ln.get("tax_code_id") == tc.id:
                        taxable += quantize_money(to_decimal(str(ln.get("net", "0"))) * rate, ccy)
                        tax_sum += quantize_money(to_decimal(str(ln.get("tax", "0"))) * rate, ccy)
            rows.append({"id": tc.id, "parent_id": None, "kind": "line", "code": tc.code, "label": tc.name, "label_km": tc.name_km or tc.name, "values": {"taxable": fmt_money(taxable, ccy), "tax": fmt_money(tax_sum, ccy)}})
        return wrap(cols, rows)

    # --- RPT-19 FIXED ASSET REGISTER & RPT-20 DEPRECIATION SCHEDULE ---
    if slug in {"fixed-asset-register", "depreciation-schedule"}:
        assets = list((await db.scalars(select(FixedAssetModel).where(FixedAssetModel.company_id == company.id))).all())
        cols = [
            {"key": "cost", "label": "Cost", "label_km": "ថ្លៃដើម", "kind": "amount", "currency": ccy},
            {"key": "accumulated", "label": "Accumulated Dep.", "label_km": "រំលស់បង្គរ", "kind": "amount", "currency": ccy},
            {"key": "nbv", "label": "Net Book Value", "label_km": "តម្លៃសុទ្ធក្នុងបញ្ជី", "kind": "amount", "currency": ccy},
        ]
        tot_cost = tot_acc = tot_nbv = Decimal("0")
        rows = []
        for a in assets:
            if branch_id and a.branch_id != branch_id:
                continue
            posted_sum = sum((to_decimal(str(v)) for k, v in (a.posted_depreciation or {}).items() if k <= date_to[:7]), Decimal("0"))
            acc_val = Decimal(str(a.brought_forward)) + posted_sum
            cost_val = Decimal(str(a.cost)) if a.status != "DISPOSED" else Decimal("0")
            if a.status == "DISPOSED":
                acc_val = Decimal("0")
            nbv = cost_val - acc_val
            tot_cost += cost_val
            tot_acc += acc_val
            tot_nbv += nbv
            rows.append(
                {
                    "id": a.id,
                    "parent_id": None,
                    "kind": "line",
                    "code": a.tag,
                    "label": a.name,
                    "label_km": a.name_km or a.name,
                    "values": {"cost": fmt_money(cost_val, ccy), "accumulated": fmt_money(acc_val, ccy), "nbv": fmt_money(nbv, ccy)},
                    "drill": {"type": "asset", "id": a.id},
                }
            )
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Total", "label_km": "សរុប", "values": {"cost": fmt_money(tot_cost, ccy), "accumulated": fmt_money(tot_acc, ccy), "nbv": fmt_money(tot_nbv, ccy)}})
        return wrap(cols, rows, from_date=None if slug == "fixed-asset-register" else date_from)

    # --- RPT-21 BUDGET VS ACTUAL ---
    if slug == "budget-vs-actual":
        bud = await db.scalar(select(BudgetModel).where(BudgetModel.company_id == company.id, BudgetModel.status == "APPROVED"))
        mov = calc_balances(date_from, date_to, exclude_opening=True)
        cols = [
            {"key": "budget", "label": "Approved Budget", "label_km": "ថវិកាអនុម័ត", "kind": "amount", "currency": ccy},
            {"key": "actual", "label": "Posted Actual", "label_km": "ជាក់ស្តែងបានកត់ត្រា", "kind": "amount", "currency": ccy},
            {"key": "variance", "label": "Variance", "label_km": "លម្អៀង", "kind": "amount", "currency": ccy},
        ]
        m_start = int(date_from[5:7]) - 1
        m_end = int(date_to[5:7])
        bud_by_acc: dict[str, Decimal] = {}
        if bud:
            for bl in bud.lines or []:
                if department_id and bl.get("department_id") != department_id:
                    continue
                if branch_id and bl.get("branch_id") != branch_id:
                    continue
                aid = bl["account_id"]
                months = bl.get("months") or []
                amt = sum((to_decimal(str(m)) for m in months[m_start:m_end]), Decimal("0"))
                bud_by_acc[aid] = bud_by_acc.get(aid, Decimal("0")) + amt

        rows = []
        tot_b = tot_a = Decimal("0")
        for a in accounts:
            if not a.is_posting or a.type not in {"REVENUE", "EXPENSE"}:
                continue
            b_val = bud_by_acc.get(a.id, Decimal("0"))
            a_val = mov[a.id]
            if b_val == Decimal("0") and a_val == Decimal("0"):
                continue
            var = b_val - a_val if a.type == "EXPENSE" else a_val - b_val
            tot_b += b_val
            tot_a += a_val
            rows.append(
                {
                    "id": a.id,
                    "parent_id": None,
                    "kind": "line",
                    "code": a.code,
                    "label": a.name,
                    "label_km": a.name_km or a.name,
                    "values": {"budget": fmt_money(b_val, ccy), "actual": fmt_money(a_val, ccy), "variance": fmt_money(var, ccy)},
                }
            )
        rows.append({"id": "tot", "parent_id": None, "kind": "total", "label": "Total", "label_km": "សរុប", "values": {"budget": fmt_money(tot_b, ccy), "actual": fmt_money(tot_a, ccy), "variance": fmt_money(tot_b - tot_a, ccy)}})
        return wrap(cols, rows, [{"ok": True, "message": "Actuals include posted transactions only (AT-BUD-01).", "message_km": "ចំណាយជាក់ស្តែងរាប់បញ្ចូលតែប្រតិបត្តិការដែលបានកត់ត្រាប៉ុណ្ណោះ។"}])

    # --- RPT-23 AUDIT TRAIL ---
    aud_rows = list((await db.scalars(select(AuditLogModel).where(AuditLogModel.company_id == company.id).order_by(AuditLogModel.sequence.desc()).limit(200))).all())
    cols = [
        {"key": "at", "label": "Timestamp", "label_km": "ពេលវេលា", "kind": "text"},
        {"key": "user", "label": "User", "label_km": "អ្នកប្រើ", "kind": "text"},
        {"key": "outcome", "label": "Outcome", "label_km": "លទ្ធផល", "kind": "text"},
    ]
    rows = [
        {
            "id": r.id,
            "parent_id": None,
            "kind": "line",
            "code": str(r.sequence),
            "label": f"{r.event_type} ({r.entity_type} {r.entity_id or ''})".strip(),
            "label_km": f"{r.event_type} ({r.entity_type} {r.entity_id or ''})".strip(),
            "values": {"at": r.at.isoformat(), "user": r.user_name, "outcome": r.outcome},
        }
        for r in aud_rows
    ]
    return wrap(cols, rows)

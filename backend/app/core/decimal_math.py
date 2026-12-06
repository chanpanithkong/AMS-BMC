"""Exact Decimal arithmetic for AMS monetary, FX rate, tax, invoice, and depreciation calculations.

SRS §7.3 (NFR-FIN-001..010) & DECISIONS D-P2-07:
- Never construct Decimal from float; reject float inputs.
- Exchange rates use 12 decimal places (`RATE_DECIMALS = 12`).
- Monetary values use currency minor units (`USD`: 2, `KHR`: 0, `THB`: 2) with ROUND_HALF_UP.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext

RATE_DECIMALS = 12
CURRENCY_DECIMALS: dict[str, int] = {
    "USD": 2,
    "KHR": 0,
    "THB": 2,
    "EUR": 2,
    "SGD": 2,
}


def to_decimal(value: str | int | Decimal | None, field: str = "amount") -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, float):
        raise ValueError(f"Binary float is prohibited for monetary field '{field}' (NFR-FIN-002).")
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite decimal in '{field}'.")
        return value
    text = str(value).strip().replace(",", "")
    if "e" in text.lower() or text.lower() in {"nan", "inf", "-inf", "+inf"}:
        raise ValueError(f"Scientific notation or non-finite value rejected for '{field}'.")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal '{value}' for '{field}'.") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite decimal in '{field}'.")
    return dec


def quantize_money(value: Decimal | str | int, currency: str = "USD", decimals_map: dict[str, int] | None = None) -> Decimal:
    d = to_decimal(value)
    places = (decimals_map or CURRENCY_DECIMALS).get(currency.upper(), 2)
    quantum = Decimal(10) ** (-places) if places > 0 else Decimal("1")
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_UP
        return d.quantize(quantum, rounding=ROUND_HALF_UP)


def fmt_money(value: Decimal | str | int, currency: str = "USD", decimals_map: dict[str, int] | None = None) -> str:
    q = quantize_money(value, currency, decimals_map)
    places = (decimals_map or CURRENCY_DECIMALS).get(currency.upper(), 2)
    return f"{q:.{places}f}"


def quantize_rate(value: Decimal | str | int) -> Decimal:
    d = to_decimal(value, "rate")
    quantum = Decimal(10) ** (-RATE_DECIMALS)
    with localcontext() as ctx:
        ctx.prec = 36
        ctx.rounding = ROUND_HALF_UP
        return d.quantize(quantum, rounding=ROUND_HALF_UP)


def fmt_rate(value: Decimal | str | int) -> str:
    return f"{quantize_rate(value):.{RATE_DECIMALS}f}"


def convert_to_base(amount_txn: Decimal | str, rate: Decimal | str, base_currency: str = "USD") -> Decimal:
    amt = to_decimal(amount_txn)
    r = to_decimal(rate, "rate")
    with localcontext() as ctx:
        ctx.prec = 36
        ctx.rounding = ROUND_HALF_UP
        return quantize_money(amt * r, base_currency)


def calc_tax_line(
    quantity: Decimal | str,
    unit_price: Decimal | str,
    discount: Decimal | str,
    tax_rate_pct: Decimal | str | None,
    calc_method: str,
    currency: str = "USD",
) -> dict[str, Decimal]:
    """Calculate line gross, discount, net, tax, and total (BR-TAX-001, AT-TAX-02)."""
    qty = to_decimal(quantity, "quantity")
    price = to_decimal(unit_price, "unit_price")
    disc = to_decimal(discount or "0", "discount")
    rate = to_decimal(tax_rate_pct or "0", "tax_rate")
    with localcontext() as ctx:
        ctx.prec = 28
        ctx.rounding = ROUND_HALF_UP
        gross = quantize_money(qty * price, currency)
        after_disc = quantize_money(gross - disc, currency)
        if rate <= Decimal("0"):
            net = after_disc
            tax = quantize_money(Decimal("0"), currency)
            total = after_disc
        elif calc_method == "INCLUSIVE":
            # e.g., 110.00 at 10% -> tax = 110 * 10 / 110 = 10.00, net = 100.00 (AT-TAX-02)
            tax = quantize_money(after_disc * rate / (Decimal("100") + rate), currency)
            net = quantize_money(after_disc - tax, currency)
            total = after_disc
        else:
            net = after_disc
            tax = quantize_money(after_disc * rate / Decimal("100"), currency)
            total = quantize_money(net + tax, currency)
    return {"gross": gross, "discount": disc, "net": net, "tax": tax, "total": total}


def split_allocations(
    total_amount: Decimal | str,
    allocations: list[dict],
    currency: str = "USD",
) -> list[dict]:
    """Split expense total across departments by percent or amount; last line absorbs rounding (AT-EXP-02)."""
    total = quantize_money(total_amount, currency)
    if not allocations:
        return []
    out: list[dict] = []
    running = Decimal("0")
    has_pct = any(a.get("percent") not in (None, "") for a in allocations)
    for idx, item in enumerate(allocations):
        is_last = idx == len(allocations) - 1
        if has_pct:
            pct = to_decimal(item.get("percent") or "0", "percent")
            amt = quantize_money(total - running, currency) if is_last else quantize_money(total * pct / Decimal("100"), currency)
        else:
            amt = quantize_money(item.get("amount") or "0", currency)
        running += amt
        out.append({**item, "amount": fmt_money(amt, currency)})
    return out


def build_depreciation_schedule(
    cost: Decimal | str,
    residual_value: Decimal | str,
    useful_life_months: int,
    method: str,
    annual_rate_pct: Decimal | str | None,
    in_service_date: str,
    convention: str = "NEXT_MONTH",
    brought_forward: Decimal | str = "0",
    posted_periods: dict[str, str] | None = None,
    currency: str = "USD",
) -> list[dict]:
    """Generate monthly depreciation schedule (BR-FA-001, AT-FA-01)."""
    c = quantize_money(cost, currency)
    res = quantize_money(residual_value, currency)
    bf = quantize_money(brought_forward or "0", currency)
    depreciable = c - res
    if useful_life_months <= 0 or depreciable <= Decimal("0"):
        return []

    year = int(in_service_date[:4])
    month = int(in_service_date[5:7])
    if convention == "NEXT_MONTH":
        month += 1
        if month > 12:
            month = 1
            year += 1

    posted = posted_periods or {}
    rows: list[dict] = []
    accum = Decimal("0")
    rate_dec = to_decimal(annual_rate_pct or "20") / Decimal("100")

    for i in range(useful_life_months):
        period_code = f"{year:04d}-{month:02d}"
        opening_nbv = c - accum
        remaining = depreciable - accum
        if remaining <= Decimal("0"):
            break

        is_last = i == useful_life_months - 1
        if period_code in posted:
            dep = quantize_money(posted[period_code], currency)
            state = "POSTED"
        elif bf > Decimal("0") and accum < bf:
            monthly_std = quantize_money(depreciable / Decimal(useful_life_months), currency)
            dep = min(monthly_std, bf - accum, remaining)
            state = "BROUGHT_FORWARD"
        else:
            if is_last:
                dep = remaining
            elif method == "DECLINING_BALANCE":
                dep = quantize_money(opening_nbv * rate_dec / Decimal("12"), currency)
                if dep > remaining:
                    dep = remaining
            else:
                dep = quantize_money(depreciable / Decimal(useful_life_months), currency)
                if dep > remaining:
                    dep = remaining
            state = "PLANNED"

        accum = quantize_money(accum + dep, currency)
        closing_nbv = quantize_money(c - accum, currency)
        rows.append(
            {
                "period": period_code,
                "opening": fmt_money(opening_nbv, currency),
                "depreciation": fmt_money(dep, currency),
                "accumulated": fmt_money(accum, currency),
                "closing": fmt_money(closing_nbv, currency),
                "state": state,
            }
        )
        month += 1
        if month > 12:
            month = 1
            year += 1
    return rows

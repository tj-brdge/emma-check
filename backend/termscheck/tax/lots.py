"""Lot selection, gain/loss, holding period and the market-discount character rule. Pure functions.

Rules implemented (assumptions noted where they simplify):
- Holding period is long-term when the asset is held MORE than one year: a sale on the one-year
  anniversary of the start date is still short-term.
- Market discount (IRC 1276/1278): a bond bought below its revised issue price (100 for a bond
  issued at par) has market discount. If it is below the de minimis threshold - 1/4 of 1% of
  face for each complete year from acquisition to maturity - it is treated as zero. Otherwise the
  discount accrued ratably (days held / days from acquisition to maturity) is ORDINARY income on
  a gain, up to the amount of the gain - taxable even for a tax-exempt muni. Losses are capital.
  For agency MBS the ratable method is a simplification (prepayment-based accrual is not modelled).
"""
from __future__ import annotations

from datetime import date

from termscheck.core.daycount import add_months
from termscheck.tax.models import Relief, Security, TaxConfig, TaxLot

METHODS = ("fifo", "lifo", "hifo", "specific", "tax_optimal")


def is_long_term(start: date, sale: date) -> bool:
    return sale > add_months(start, 12)


def complete_years(start: date, end: date) -> int:
    years = end.year - start.year
    if (end.month, end.day) < (start.month, start.day):
        years -= 1
    return max(years, 0)


def market_discount(lot: TaxLot, sec: Security, sale: date, quantity: float) -> tuple[float, str | None]:
    """Accrued market discount (currency) on `quantity` face of `lot` at `sale`, and a note."""
    rip = 100.0 if lot.revised_issue_price is None else lot.revised_issue_price
    md = rip - lot.acquisition_price
    if md <= 0 or sec.maturity_date is None or sec.maturity_date <= lot.acquired:
        return 0.0, None
    years = complete_years(lot.acquired, sec.maturity_date)
    threshold = 0.25 * years
    if md < threshold:
        return 0.0, (f"market discount {md:.3f} per 100 is below the de minimis threshold "
                     f"{threshold:.3f} (0.25 x {years} complete years): treated as zero, gain stays capital")
    days_held = (sale - lot.acquired).days
    days_total = (sec.maturity_date - lot.acquired).days
    accrued = md * min(days_held, days_total) / days_total * quantity / 100.0
    note = (f"market discount {md:.3f} per 100 accrued ratably {days_held}/{days_total} days = "
            f"{accrued:,.2f}; ordinary income to the extent of gain"
            + (" (taxable even though the bond's interest is tax-exempt)" if sec.asset_class == "muni" else "")
            + (" - ratable accrual is a simplification for prepayable MBS" if sec.asset_class == "agency_mbs" else ""))
    return accrued, note


def relieve(lot: TaxLot, quantity: float, price: float, sale: date, sec: Security) -> Relief:
    """Dispose of `quantity` face from a long lot at `price` per 100."""
    basis = lot.basis_per_unit() * quantity
    proceeds = price / 100.0 * quantity
    gain = proceeds - basis
    term = "long" if is_long_term(lot.start, sale) else "short"
    r = Relief(lot.lot_id, lot.acquired, lot.start, quantity, basis, proceeds, gain, term)
    if gain > 0:
        md, note = market_discount(lot, sec, sale, quantity)
        r.ordinary_market_discount = min(gain, md)
        r.capital_gain = gain - r.ordinary_market_discount
        if note:
            r.notes.append(note)
    else:
        r.capital_gain = gain
        r.allowed_loss = -gain
    return r


def relieve_short(lot: TaxLot, quantity: float, price: float, cover: date) -> Relief:
    """Close `quantity` face of an open short lot by buying it back at `price`. For a short lot,
    `adjusted_basis` is the (positive) amount received on the short sale and quantity is negative."""
    open_qty = -lot.quantity
    received = lot.adjusted_basis / open_qty * quantity
    cost = price / 100.0 * quantity
    gain = received - cost
    term = "long" if is_long_term(lot.start, cover) else "short"   # short-sale gains are generally short-term
    r = Relief(lot.lot_id, lot.acquired, lot.start, quantity, cost, received, gain, term,
               capital_gain=gain, allowed_loss=max(-gain, 0.0))
    r.notes.append("short sale closed: gain/loss = amount received on the short sale - cost to cover")
    return r


def per_unit_tax(lot: TaxLot, price: float, sale: date, sec: Security, cfg: TaxConfig) -> float:
    """Estimated tax per unit of face from selling this lot now (negative = a tax benefit)."""
    r = relieve(lot, 1000.0, price, sale, sec)
    return estimated_tax(r, cfg) / 1000.0


def estimated_tax(r: Relief, cfg: TaxConfig, include_disallowed: bool = False) -> float:
    """Tax on one relief at the configured (assumed) rates; losses give a negative number. Short-term
    capital gains and market-discount ordinary income at the ordinary rate; long-term at the LT rate.
    State tax applies at the state rate to the whole amount. Netting across trades is not modelled here."""
    if r.gain >= 0:
        cap_rate = cfg.federal_lt_rate if r.term == "long" else cfg.federal_ordinary_rate
        fed = r.ordinary_market_discount * cfg.federal_ordinary_rate + r.capital_gain * cap_rate
        return fed + cfg.state_rate * r.gain
    loss = r.allowed_loss if not include_disallowed else -r.gain
    cap_rate = cfg.federal_lt_rate if r.term == "long" else cfg.federal_ordinary_rate
    return -loss * (cap_rate + cfg.state_rate)


def select_lots(lots: list[TaxLot], quantity: float, method: str, sale: date, price: float, sec: Security,
                cfg: TaxConfig, specific: tuple[str, ...] = ()) -> tuple[list[tuple[TaxLot, float]], list[str]]:
    """Choose which open long lots a sale of `quantity` face relieves. Returns ((lot, qty), ...) and errors."""
    errors: list[str] = []
    avail = [l for l in lots if l.quantity > 0 and l.acquired <= sale]
    if method == "specific":
        by_id = {l.lot_id: l for l in avail}
        order = [by_id[i] for i in specific if i in by_id]
        missing = [i for i in specific if i not in by_id]
        if missing:
            errors.append(f"specific lots not open on {sale.isoformat()}: {', '.join(missing)}")
    elif method == "lifo":
        order = sorted(avail, key=lambda l: (l.acquired, l.lot_id), reverse=True)
    elif method == "hifo":
        order = sorted(avail, key=lambda l: (-l.basis_per_unit(), l.acquired, l.lot_id))
    elif method == "tax_optimal":
        order = sorted(avail, key=lambda l: (per_unit_tax(l, price, sale, sec, cfg), l.acquired, l.lot_id))
    else:
        if method != "fifo":
            errors.append(f"unknown lot method {method!r}; FIFO used")
        order = sorted(avail, key=lambda l: (l.acquired, l.lot_id))
    out, left = [], quantity
    for l in order:
        if left <= 1e-9:
            break
        q = min(l.quantity, left)
        out.append((l, q))
        left -= q
    if left > 1e-6:
        errors.append(f"only {quantity - left:,.0f} of {quantity:,.0f} face available in open lots")
    return out, errors

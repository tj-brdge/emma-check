"""Compare lot-selection methods for a proposed sale: same trade, each method, full wash-sale check."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from termscheck.tax.identity import IdentityPolicy
from termscheck.tax.models import Security, Side, TaxConfig, TaxLot, Trade
from termscheck.tax.wash import check_trades

COMPARED = ("fifo", "lifo", "hifo", "tax_optimal")


@dataclass
class MethodRow:
    method: str
    lots: list[str]
    realized_gain: float
    short_term: float
    long_term: float
    ordinary_income: float
    disallowed_loss: float
    estimated_tax: float
    errors: list[str]


def compare_methods(trade: Trade, *, lots: list[TaxLot], history: list[Trade], other_proposed: list[Trade],
                    securities: dict[str, Security], fund_map: dict[str, str], configs: dict[str, TaxConfig],
                    policy: IdentityPolicy | None, as_of: date) -> tuple[list[MethodRow], str | None]:
    """Rows per method (plus 'specific' if the trade names lots) and the recommended method
    (lowest estimated tax; ties broken by less disallowed loss)."""
    if trade.side is not Side.SELL:
        return [], None
    methods = list(COMPARED) + (["specific"] if trade.lot_ids else [])
    rows = []
    for m in methods:
        t = replace(trade, lot_method=m, lot_ids=trade.lot_ids if m == "specific" else ())
        res = check_trades(lots=lots, history=history, proposed=[t, *other_proposed], securities=securities,
                           fund_map=fund_map, configs=configs, policy=policy, as_of=as_of).results[0]
        rows.append(MethodRow(m, [r.lot_id for r in res.reliefs], res.realized_gain,
                              sum(r.gain for r in res.reliefs if r.term == "short"),
                              sum(r.gain for r in res.reliefs if r.term == "long"), res.ordinary_income,
                              res.disallowed_loss, res.estimated_tax, res.errors))
    ok = [r for r in rows if not r.errors]
    best = min(ok, key=lambda r: (round(r.estimated_tax, 2), r.disallowed_loss, COMPARED.index(r.method)
                                  if r.method in COMPARED else 9)) if ok else None
    return rows, best.method if best else None

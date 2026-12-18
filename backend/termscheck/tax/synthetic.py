"""Seeded synthetic tax data built on the synthetic muni + MBS universe, with planted wash-sale scenarios.

Everything is generated: two synthetic funds, tax lots with adjusted basis for every position,
a trade history, proposed trades and a tax-team equivalence list. Fund FUND-MBS uses the
fictional state code "XX", configured as NOT conforming to the federal wash-sale rule, to
exercise the state-tax path (no real state's rules are asserted).
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from termscheck.core.identifiers import cusip_check_digit
from termscheck.tax.models import Security

AS_OF = date(2026, 12, 18)
SALE = date(2026, 12, 21)
SEED = 1091
FUNDS = {"MUNI-HY-01": "FUND-NY-MUNI", "MUNI-NATL-02": "FUND-NY-MUNI", "MBS-01": "FUND-MBS", "MBS-02": "FUND-MBS"}
OTHER = {"MUNI-HY-01": "MUNI-NATL-02", "MUNI-NATL-02": "MUNI-HY-01", "MBS-01": "MBS-02", "MBS-02": "MBS-01"}
CONFIG = [
    {"fund": "FUND-NY-MUNI", "state": "NY", "federal_ordinary_rate": 37.0, "federal_lt_rate": 20.0,
     "state_rate": 6.85, "state_conforms_to_wash_sale": "true"},
    {"fund": "FUND-MBS", "state": "XX", "federal_ordinary_rate": 37.0, "federal_lt_rate": 20.0,
     "state_rate": 5.0, "state_conforms_to_wash_sale": "false"},
]


@dataclass
class TaxDataset:
    as_of: date
    securities: dict[str, Security]
    files: dict[str, list[dict[str, Any]]]
    scenarios: list[dict[str, Any]] = field(default_factory=list)


def _sec_universe():
    from termscheck.plugins.agency_mbs.synthetic import generate as gen_mbs
    from termscheck.plugins.muni.synthetic import generate as gen_muni
    muni, mbs = gen_muni(), gen_mbs()
    secs: dict[str, Security] = {}
    positions = []
    for h in muni.holdings:
        r = h.vendor_a
        secs[r.cusip] = Security(r.cusip, "muni", r.description, r.coupon, r.maturity_date, r.state, r.sector,
                                 r.rating, price=r.price)
        positions.append((h.position.portfolio, r.cusip, h.position.par, r.issue_date, r.maturity_date))
    for h in mbs.holdings:
        b = h.book
        cur = [o for o in h.observations if o.month <= AS_OF.replace(day=1) and o.net_coupon is not None]
        coupon = cur[-1].net_coupon if cur else None
        secs[b.cusip] = Security(b.cusip, "agency_mbs", b.description, coupon, b.maturity_date, None, "Agency MBS",
                                 None, h.meta.get("program") or b.description.split()[0], price=b.price)
        positions.append((h.position.portfolio, b.cusip, h.position.par, b.issue_date, b.maturity_date))
    defects = {d.cusip for d in [*muni.defects, *mbs.defects]} | set(mbs.traps)
    return secs, positions, defects


def generate(seed: int = SEED) -> TaxDataset:
    r = random.Random(seed)
    secs, positions, defects = _sec_universe()
    lots, history, proposed, groups = [], [], [], []

    def money(x): return round(x, 2)

    def lot(port, cusip, lot_id, acquired, qty, acq_price, **kw):
        lots.append({"portfolio": port, "cusip": cusip, "lot_id": lot_id, "acquired": acquired.isoformat(),
                     "quantity": qty, "adjusted_basis": money(qty * acq_price / 100.0),
                     "acquisition_price": round(acq_price, 4), **kw})

    def hist(tid, port, cusip, when, side, qty, price, **kw):
        history.append({"trade_id": tid, "portfolio": port, "cusip": cusip, "trade_date": when.isoformat(),
                        "side": side, "instrument": kw.pop("instrument", "security"), "quantity": qty,
                        "price": round(price, 4), **kw})

    def prop(tid, port, cusip, when, side, qty, price, **kw):
        proposed.append({"trade_id": tid, "portfolio": port, "cusip": cusip, "trade_date": when.isoformat(),
                         "side": side, "instrument": kw.pop("instrument", "security"), "quantity": qty,
                         "price": round(price, 4), **kw})

    pos_by_cusip = {c: (p, par) for p, c, par, _, _ in positions}
    clean_muni = sorted(c for c, s in secs.items() if s.asset_class == "muni" and c not in defects
                        and s.maturity_date and s.maturity_date.year >= 2031 and s.coupon)
    clean_mbs = sorted(c for c, s in secs.items() if s.asset_class == "agency_mbs" and c not in defects
                       and s.coupon and "PO" not in s.description)
    below = [c for c in clean_muni if 85 < secs[c].price < 99]
    above = [c for c in clean_muni if secs[c].price > 101.5]
    mid = [c for c in clean_muni if 95 <= secs[c].price <= 100]
    m = {k: below[i] for i, k in enumerate(["W01", "W02", "W03", "W04", "W06", "W07", "W08", "W10", "W13", "W14"])}
    m["W11"] = next(c for c in mid if c not in m.values())
    m["W12"] = above[0]
    p = {"W05": clean_mbs[0], "W05b": clean_mbs[1], "W09": clean_mbs[2]}
    planted = set(m.values()) | set(p.values())
    S = []

    def port(c): return pos_by_cusip[c][0]

    def px(c): return secs[c].price

    # W01: loss sale; same fund bought 400,000 in the other portfolio 17 days earlier -> partial wash
    c = m["W01"]
    lot(port(c), c, "W01-L", date(2025, 3, 3), 1_000_000, px(c) + 6)
    lot(OTHER[port(c)], c, "W01-R", date(2026, 12, 4), 400_000, px(c))
    hist("H-W01", OTHER[port(c)], c, date(2026, 12, 4), "buy", 400_000, px(c), source_lot_id="W01-R")
    prop("P-W01", port(c), c, SALE, "sell", 1_000_000, px(c), lot_ids="W01-L")
    S.append(dict(id="W01", trade_id="P-W01", title="Cross-portfolio purchase in the same fund (partial wash)",
                  wash=True, disallowed=400_000 * 6 / 100, loss=1_000_000 * 6 / 100))
    # W02: loss sale and a planned buy-back 18 days later -> full wash
    c = m["W02"]
    lot(port(c), c, "W02-L", date(2024, 5, 1), 500_000, px(c) + 4)
    prop("P-W02", port(c), c, SALE, "sell", 500_000, px(c), lot_ids="W02-L")
    prop("P-W02B", port(c), c, date(2027, 1, 8), "buy", 500_000, px(c))
    S.append(dict(id="W02", trade_id="P-W02", title="Planned buy-back within 30 days (full wash)",
                  wash=True, disallowed=20_000.0, loss=20_000.0))
    # W03: purchase exactly 31 days before the sale -> outside the window, clean
    c = m["W03"]
    lot(port(c), c, "W03-L", date(2023, 1, 3), 500_000, px(c) + 5)
    lot(OTHER[port(c)], c, "W03-R", date(2026, 11, 20), 200_000, px(c))
    hist("H-W03", OTHER[port(c)], c, date(2026, 11, 20), "buy", 200_000, px(c), source_lot_id="W03-R")
    prop("P-W03", port(c), c, SALE, "sell", 500_000, px(c), lot_ids="W03-L")
    S.append(dict(id="W03", trade_id="P-W03", title="Purchase 31 days before the sale (outside the window)",
                  wash=False, disallowed=0.0, loss=25_000.0))
    # W04: look-alike (same issuer, coupon, maturity; different CUSIP) bought -> warning only
    c = m["W04"]
    base = c[:6] + "Z9"
    twin = base + cusip_check_digit(base)
    s = secs[c]
    lot(port(c), c, "W04-L", date(2024, 2, 1), 500_000, px(c) + 5)
    hist("H-W04", OTHER[port(c)], twin, date(2026, 12, 9), "buy", 500_000, px(c), description=f"{s.description} (twin issue)",
         coupon=round(s.coupon * 100, 4), maturity_date=s.maturity_date.isoformat(), state=s.state, asset_class="muni")
    prop("P-W04", port(c), c, SALE, "sell", 500_000, px(c), lot_ids="W04-L")
    S.append(dict(id="W04", trade_id="P-W04", title="Same issuer/coupon/maturity, different CUSIP (warning)",
                  wash=False, disallowed=0.0, loss=25_000.0, warning="substantially_identical_possible"))
    # W05: MBS pool sold at a loss; tax-team equivalence list says another pool is identical -> wash,
    # and the fund's (fictional) state does not conform -> state warning
    c, c2 = p["W05"], p["W05b"]
    lot(port(c), c, "W05-L", date(2025, 1, 6), 1_000_000, px(c) + 5)
    lot(OTHER[port(c)], c2, "W05-R", date(2026, 12, 7), 1_000_000, px(c2))
    hist("H-W05", OTHER[port(c)], c2, date(2026, 12, 7), "buy", 1_000_000, px(c2), source_lot_id="W05-R")
    groups += [{"group": "G-W05", "cusip": c}, {"group": "G-W05", "cusip": c2}]
    prop("P-W05", port(c), c, SALE, "sell", 1_000_000, px(c), lot_ids="W05-L")
    S.append(dict(id="W05", trade_id="P-W05", title="Tax-team equivalence group (MBS) + non-conforming state",
                  wash=True, disallowed=50_000.0, loss=50_000.0, warning="state"))
    # W06: sale at a GAIN with a recent purchase -> no wash sale
    c = m["W06"]
    lot(port(c), c, "W06-L", date(2024, 3, 1), 500_000, px(c) - 5)
    hist("H-W06", OTHER[port(c)], c, date(2026, 12, 10), "buy", 100_000, px(c))
    prop("P-W06", port(c), c, SALE, "sell", 500_000, px(c), lot_ids="W06-L")
    S.append(dict(id="W06", trade_id="P-W06", title="Gain with a recent purchase (wash rule does not apply)",
                  wash=False, disallowed=0.0, gain=25_000.0))
    # W07: closing a short at a loss; identical sold in the other portfolio 14 days earlier -> partial wash
    c = m["W07"]
    lot(port(c), c, "W07-S", date(2026, 11, 2), -500_000, px(c) - 3)
    lots[-1]["adjusted_basis"] = money(500_000 * (px(c) - 3) / 100.0)
    hist("H-W07", OTHER[port(c)], c, date(2026, 12, 7), "sell", 300_000, px(c))
    prop("P-W07", port(c), c, SALE, "buy_to_cover", 500_000, px(c))
    S.append(dict(id="W07", trade_id="P-W07", title="Short-sale close at a loss, identical sold within 30 days",
                  wash=True, disallowed=300_000 * 3 / 100, loss=15_000.0))
    # W08: a call option bought on the same bond -> acquisition, full wash
    c = m["W08"]
    lot(port(c), c, "W08-L", date(2024, 6, 3), 400_000, px(c) + 5)
    hist("H-W08", OTHER[port(c)], c, date(2026, 12, 11), "buy", 400_000, 1.5, instrument="call")
    prop("P-W08", port(c), c, SALE, "sell", 400_000, px(c), lot_ids="W08-L")
    S.append(dict(id="W08", trade_id="P-W08", title="Call option bought on the bond (option to acquire)",
                  wash=True, disallowed=20_000.0, loss=20_000.0))
    # W09: MBS pool sold at a loss; forward (TBA-style) purchase of it -> contract to acquire, full wash
    c = p["W09"]
    lot(port(c), c, "W09-L", date(2025, 2, 3), 500_000, px(c) + 4)
    hist("H-W09", OTHER[port(c)], c, date(2026, 12, 14), "buy", 500_000, px(c), instrument="forward")
    prop("P-W09", port(c), c, SALE, "sell", 500_000, px(c), lot_ids="W09-L")
    S.append(dict(id="W09", trade_id="P-W09", title="Forward purchase of the pool (contract to acquire)",
                  wash=True, disallowed=20_000.0, loss=20_000.0, warning="state"))
    # W10: deep-in-the-money put written on the bond -> warning, not blocked
    c = m["W10"]
    lot(port(c), c, "W10-L", date(2024, 7, 1), 300_000, px(c) + 5)
    hist("H-W10", OTHER[port(c)], c, date(2026, 12, 9), "sell", 300_000, 6.0, instrument="put", deep_in_the_money="true")
    prop("P-W10", port(c), c, SALE, "sell", 300_000, px(c), lot_ids="W10-L")
    S.append(dict(id="W10", trade_id="P-W10", title="Deep-in-the-money put written (warning)",
                  wash=False, disallowed=0.0, loss=15_000.0, warning="deep_itm_put"))
    # W11: bond bought at a market discount and sold at a gain -> part of the gain is ordinary income
    c = m["W11"]
    lot(port(c), c, "W11-L", date(2023, 2, 1), 200_000, 88.0)
    prop("P-W11", port(c), c, SALE, "sell", 200_000, px(c), lot_ids="W11-L")
    S.append(dict(id="W11", trade_id="P-W11", title="Market discount: ordinary income on a muni gain",
                  wash=False, disallowed=0.0, ordinary=True))
    # W12: de minimis market discount -> gain stays capital
    c = m["W12"]
    lot(port(c), c, "W12-L", date(2024, 9, 3), 200_000, 99.8)
    prop("P-W12", port(c), c, SALE, "sell", 200_000, px(c), lot_ids="W12-L")
    S.append(dict(id="W12", trade_id="P-W12", title="De minimis market discount: gain stays capital",
                  wash=False, disallowed=0.0, ordinary=False))
    # W13: a DIFFERENT fund (taxpayer) bought the bond -> no wash sale
    c = m["W13"]
    lot(port(c), c, "W13-L", date(2024, 8, 1), 400_000, px(c) + 4)
    hist("H-W13", "MBS-02", c, date(2026, 12, 8), "buy", 400_000, px(c))
    prop("P-W13", port(c), c, SALE, "sell", 400_000, px(c), lot_ids="W13-L")
    S.append(dict(id="W13", trade_id="P-W13", title="Purchase by a different fund (different taxpayer)",
                  wash=False, disallowed=0.0, loss=16_000.0))
    # W14: a proposed BUY would turn a loss realised 13 days ago into a wash sale
    c = m["W14"]
    hist("H-W14", port(c), c, date(2026, 12, 8), "sell", 300_000, px(c), realized_gain=-12_000.0,
         holding_start="2024-04-01")
    prop("P-W14", OTHER[port(c)], c, date(2026, 12, 22), "buy", 300_000, px(c))
    S.append(dict(id="W14", trade_id="P-W14", title="Proposed purchase turns last week's loss into a wash sale",
                  wash=True, disallowed=12_000.0, clean_from="2027-01-08"))

    # Realised gains so far this year (for harvesting): one short-term, one long-term
    g1, g2 = clean_muni[-1], clean_muni[-2]
    hist("H-G1", port(g1), g1, date(2026, 5, 4), "sell", 1_000_000, px(g1), realized_gain=150_000.0,
         holding_start="2025-11-03")
    hist("H-G2", port(g2), g2, date(2026, 6, 1), "sell", 1_000_000, px(g2), realized_gain=80_000.0,
         holding_start="2021-03-01")

    # Random lots for every other position (acquired 70+ days ago so they create no wash sales by themselves)
    n = 0
    for port_, cusip, par, issue, maturity in positions:
        if cusip in planted:
            continue
        s = secs[cusip]
        k = r.choice([1, 1, 2, 3])
        parts = [par / k] * k
        earliest = max(issue or AS_OF - timedelta(days=1200), AS_OF - timedelta(days=1100))
        for i, q in enumerate(parts):
            n += 1
            span = max((AS_OF - timedelta(days=70) - earliest).days, 1)
            acq = earliest + timedelta(days=r.randint(0, span))
            ap = max(s.price + r.uniform(-6, 6), 40.0)
            if s.asset_class == "muni" and ap > 100 and maturity and maturity > acq:
                held = (AS_OF - acq).days / (maturity - acq).days
                basis100 = ap - (ap - 100) * held          # premium amortisation (straight-line approximation)
            else:
                basis100 = ap
            lots.append({"portfolio": port_, "cusip": cusip, "lot_id": f"L{n:04d}", "acquired": acq.isoformat(),
                         "quantity": round(q, 2), "adjusted_basis": round(q * basis100 / 100.0, 2),
                         "acquisition_price": round(ap, 4)})
    funds = [{"portfolio": k, "fund": v} for k, v in FUNDS.items()]
    return TaxDataset(AS_OF, secs, {"fund_map": funds, "tax_config": CONFIG, "equivalence_groups": groups,
                                    "tax_lots": lots, "trade_history": history, "proposed_trades": proposed}, S)

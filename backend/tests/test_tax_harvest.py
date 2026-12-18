"""Lot-method comparison, harvesting optimizer and replacement suggestions (hand-worked)."""
from datetime import date

import pytest

from termscheck.tax import IdentityPolicy, Security, Side, TaxConfig, TaxLot, Trade, compare_methods, plan_harvest
from termscheck.tax.harvest import realized_ytd, suggest_replacements

D = date
AS_OF = D(2026, 12, 18)
CFG = {"F1": TaxConfig("F1", state="NY", state_rate=0.06)}          # ST 37%+6% = 43%, LT 20%+6% = 26%
FUNDS = {"P1": "F1", "P2": "F1"}
A = Security("AAAAAA101", "muni", "A 5% 2040", 0.05, D(2040, 6, 1), "NY", "Water", "AA", price=90.0)
B = Security("BBBBBB102", "muni", "B 4% 2036", 0.04, D(2036, 6, 1), "NY", "Water", "AA", price=97.0)
C = Security("CCCCCC103", "muni", "C 5% 2041", 0.05, D(2041, 6, 1), "NY", "Water", "AA", price=99.0)
CTX = Security("CCCCCC111", "muni", "C 5% 2041 twin", 0.05, D(2041, 6, 1), "NY", "Water", "AA", price=99.0)
NJ = Security("DDDDDD104", "muni", "NJ 5% 2040", 0.05, D(2040, 6, 1), "NJ", "Water", "AA", price=99.0)
NY2 = Security("EEEEEE105", "muni", "NY 4.75% 2039", 0.0475, D(2039, 6, 1), "NY", "Water", "AA", price=99.0)
SECS = {s.cusip: s for s in (A, B, C, CTX, NJ, NY2)}
HIST = [  # realised this year: 20,000 short-term gain, 10,000 long-term gain
    Trade("G1", "P1", NJ.cusip, D(2026, 3, 2), Side.SELL, 100_000, 120.0, realized_gain=20_000.0,
          holding_start=D(2025, 12, 1)),
    Trade("G2", "P2", NJ.cusip, D(2026, 4, 2), Side.SELL, 100_000, 110.0, realized_gain=10_000.0,
          holding_start=D(2020, 1, 1)),
]
H1 = TaxLot("H1", "P1", B.cusip, D(2026, 6, 1), 500_000, 500_000, 100.0)      # ST loss 3% = 15,000
H2 = TaxLot("H2", "P1", A.cusip, D(2024, 1, 1), 300_000, 300_000, 100.0)      # LT loss 10% = 30,000
H3 = TaxLot("H3", "P2", C.cusip, D(2024, 1, 1), 50_000, 50_000, 100.0)        # loss 500: below min_loss


def plan(planned=(), **kw):
    return plan_harvest(taxpayer="F1", lots=[H1, H2, H3], history=HIST, planned=list(planned), securities=SECS,
                        fund_map=FUNDS, configs=CFG, as_of=AS_OF, **kw)


def test_realized_ytd_split():
    assert realized_ytd(HIST, "F1", FUNDS, AS_OF) == (20_000.0, 10_000.0)


def test_greedy_selection_and_value():
    p = plan()
    by = {c.lot.lot_id: c for c in p.candidates}
    assert "H3" not in by                                    # below the minimum loss
    # H2 (LT 30,000): 10,000 vs LT gains x 26% = 2,600 + 20,000 vs ST gains x 43% = 8,600 -> 11,200
    # H1 (ST 15,000): 15,000 x 43% = 6,450.  H2 is worth more and uses up all gains; H1 then adds nothing.
    assert by["H2"].selected and not by["H1"].selected
    assert p.tax_saved == pytest.approx(11_200) and p.harvested_lt == pytest.approx(30_000)
    assert p.carryforward == pytest.approx(0) and by["H2"].repurchase_from == D(2027, 1, 18)
    assert [t.trade_id for t in p.trades] == ["HARVEST-H2"]


def test_planned_purchase_blocks_the_harvest():
    planned = [Trade("PB", "P2", A.cusip, D(2026, 12, 30), Side.BUY, 300_000, 90.0, proposed=True)]
    p = plan(planned)
    by = {c.lot.lot_id: c for c in p.candidates}
    assert by["H2"].allowed_loss == 0 and by["H2"].blocked_by == ["PB (2026-12-30)"] and not by["H2"].selected
    assert by["H1"].selected and p.tax_saved == pytest.approx(6_450)


def test_carryforward_option():
    p = plan(include_carryforward=True)
    assert {c.lot.lot_id for c in p.candidates if c.selected} == {"H1", "H2"}
    assert p.carryforward == pytest.approx(15_000)          # H1's loss exceeds this year's remaining gains


def test_replacements_exclude_identical_and_prefer_in_state():
    pol = IdentityPolicy()
    reps = suggest_replacements(C, SECS, pol, CFG["F1"])
    cusips = [r.cusip for r in reps]
    assert CTX.cusip not in cusips                           # same issuer/coupon/maturity look-alike: excluded
    assert cusips[0] in (A.cusip, NY2.cusip)                 # in-state ranks above the NJ bond
    assert cusips.index(NJ.cusip) > cusips.index(NY2.cusip) if NJ.cusip in cusips else True
    nj_reason = [r for r in suggest_replacements(A, SECS, pol, CFG["F1"], n=10) if r.cusip == NJ.cusip]
    assert not nj_reason or any("NY-taxable" in x for x in nj_reason[0].reasons)


def test_compare_methods_recommends_lowest_tax():
    lots = [TaxLot("X1", "P1", A.cusip, D(2024, 1, 1), 100_000, 120_000, 120.0),   # LT loss 30,000
            TaxLot("X2", "P1", A.cusip, D(2026, 8, 1), 100_000, 80_000, 80.0)]     # ST gain 10,000
    sale = Trade("S", "P1", A.cusip, D(2026, 12, 20), Side.SELL, 100_000, 90.0, proposed=True)
    rows, best = compare_methods(sale, lots=lots, history=[], other_proposed=[], securities=SECS, fund_map=FUNDS,
                                 configs=CFG, policy=None, as_of=AS_OF)
    tax = {r.method: round(r.estimated_tax, 2) for r in rows}
    # FIFO sells X1: LT loss 30,000 x 26% = -7,800. LIFO sells X2: ST gain 10,000 x 43% = +4,300.
    assert tax["fifo"] == -7_800 and tax["lifo"] == 4_300 and tax["hifo"] == -7_800
    assert best in ("fifo", "hifo", "tax_optimal") and tax[best] == -7_800

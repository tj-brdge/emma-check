"""Wash-sale engine and lot/character rules against hand-worked scenarios."""
from datetime import date

import pytest

from termscheck.tax import IdentityPolicy, Instrument, Security, Side, TaxConfig, TaxLot, Trade, check_trades
from termscheck.tax.lots import complete_years, is_long_term, market_discount, select_lots

D = date
AS_OF = D(2026, 12, 18)
X = Security("AAAAAA101", "muni", "X 5% 2040", 0.05, D(2040, 6, 1), "NY", price=95.0)
Y = Security("AAAAAA119", "muni", "X issuer twin", 0.05, D(2040, 6, 1), "NY")        # same issuer/coupon/maturity
Z = Security("BBBBBB102", "muni", "other issuer", 0.05, D(2040, 6, 1), "NY")
SECS = {s.cusip: s for s in (X, Y, Z)}
FUNDS = {"P1": "F1", "P2": "F1", "P3": "F2"}
CFG = {"F1": TaxConfig("F1", state="NY", state_rate=0.06), "F2": TaxConfig("F2")}
L1 = TaxLot("L1", "P1", X.cusip, D(2025, 6, 1), 1_000_000, 1_000_000, 100.0)


def sell(qty=1_000_000, price=95.0, when=D(2026, 12, 20), **kw):
    return Trade("S1", "P1", X.cusip, when, Side.SELL, qty, price, proposed=True, **kw)


def buy(tid, port, when, qty, cusip=X.cusip, instrument=Instrument.SECURITY, proposed=False, price=95.0):
    return Trade(tid, port, cusip, when, Side.BUY, qty, price, instrument, proposed=proposed)


def run(proposed, history=(), lots=(L1,), policy=None):
    return check_trades(lots=list(lots), history=list(history), proposed=list(proposed), securities=SECS,
                        fund_map=FUNDS, configs=CFG, policy=policy, as_of=AS_OF)


# ---------------------------------------------------------------- basics
def test_loss_without_replacement_is_allowed():
    r = run([sell()]).results[0]
    # 1,000,000 face at 95 = 950,000 proceeds vs 1,000,000 basis: loss 50,000; held > 1 year
    assert r.realized_gain == pytest.approx(-50_000) and r.allowed_loss == pytest.approx(50_000)
    assert not r.is_wash_sale and r.reliefs[0].term == "long"
    assert r.earliest_clean_repurchase == D(2027, 1, 20)          # Dec 20 + 31 days
    # estimated benefit: 50,000 x (20% LT + 6% NY) = 13,000
    assert r.estimated_tax == pytest.approx(-13_000)


def test_purchase_in_other_portfolio_same_fund_disallows_partially():
    # P2 (same fund F1) bought 400,000 on Dec 5: 400,000 x 5 per 100 = 20,000 disallowed
    r = run([sell()], [buy("H1", "P2", D(2026, 12, 5), 400_000)]).results[0]
    assert r.disallowed_loss == pytest.approx(20_000) and r.allowed_loss == pytest.approx(30_000)
    m = r.matches[0]
    assert m.replacement_ref == "H1" and m.quantity == 400_000
    assert m.holding_period_from == D(2025, 6, 1)                 # replacement's holding period tacks on
    assert "basis of the replacement (H1)" in m.basis_adjustment_to


@pytest.mark.parametrize("when,wash", [(D(2026, 11, 19), False), (D(2026, 11, 20), True),
                                       (D(2027, 1, 19), True), (D(2027, 1, 20), False)])
def test_window_is_30_days_each_side(when, wash):
    proposed = [sell()]
    history = []
    if when <= AS_OF:
        history = [buy("H1", "P2", when, 1_000_000)]
    else:
        proposed.append(buy("B1", "P2", when, 1_000_000, proposed=True))
    assert run(proposed, history).results[0].is_wash_sale is wash


def test_other_taxpayer_and_gains_unaffected():
    assert not run([sell()], [buy("H1", "P3", D(2026, 12, 5), 1_000_000)]).results[0].is_wash_sale   # fund F2
    r = run([sell(price=105.0)], [buy("H1", "P2", D(2026, 12, 5), 1_000_000)]).results[0]
    assert r.realized_gain == pytest.approx(50_000) and not r.matches


def test_shares_sold_are_not_their_own_replacement():
    l2 = TaxLot("L2", "P1", X.cusip, D(2026, 12, 10), 500_000, 500_000, 100.0)
    r = run([sell(qty=500_000, lot_ids=("L2",))], lots=(L1, l2)).results[0]
    assert r.realized_gain == pytest.approx(-25_000) and not r.is_wash_sale


def test_partial_replacement_matches_earliest_loss_lot_first():
    l3 = TaxLot("L3", "P1", X.cusip, D(2025, 9, 1), 1_000_000, 1_010_000, 101.0)
    r = run([sell(qty=2_000_000)], [buy("H1", "P2", D(2026, 12, 5), 600_000)], lots=(L1, l3)).results[0]
    # FIFO: L1 loss 50,000 (5/100), L3 loss 60,000 (6/100). 600,000 replacement matched to L1 first: 30,000
    assert [m.lot_id for m in r.matches] == ["L1"] and r.disallowed_loss == pytest.approx(30_000)
    assert r.allowed_loss == pytest.approx(80_000)


def test_proposed_buy_after_a_proposed_sale():
    r = run([sell(), buy("B1", "P1", D(2027, 1, 10), 1_000_000, proposed=True)]).results
    assert r[0].disallowed_loss == pytest.approx(50_000) and r[0].matches[0].replacement_proposed


def test_proposed_buy_creates_wash_on_recent_historical_loss():
    hist = [Trade("H9", "P2", X.cusip, D(2026, 12, 10), Side.SELL, 400_000, 95.0, realized_gain=-20_000.0,
                  holding_start=D(2025, 1, 15))]
    r = run([buy("B1", "P1", D(2026, 12, 22), 1_000_000, proposed=True)], hist).results[0]
    assert r.disallowed_loss == pytest.approx(20_000)
    assert r.earliest_clean_repurchase == D(2027, 1, 10)          # Dec 10 + 31
    assert r.matches[0].holding_period_from == D(2025, 1, 15)


# ---------------------------------------------------------------- substantially identical policy
def test_look_alike_warns_but_does_not_block():
    r = run([sell()], [buy("H1", "P2", D(2026, 12, 5), 1_000_000, cusip=Y.cusip)]).results[0]
    assert not r.is_wash_sale
    assert any(w.kind == "substantially_identical_possible" and "50,000.00" in w.message for w in r.warnings)
    assert not run([sell()], [buy("H1", "P2", D(2026, 12, 5), 1_000_000, cusip=Z.cusip)]).results[0].warnings


def test_equivalence_group_blocks():
    pol = IdentityPolicy(groups={X.cusip: "G1", Z.cusip: "G1"})
    r = run([sell()], [buy("H1", "P2", D(2026, 12, 5), 1_000_000, cusip=Z.cusip)], policy=pol).results[0]
    assert r.disallowed_loss == pytest.approx(50_000) and "equivalence group G1" in r.matches[0].rule


# ---------------------------------------------------------------- options, forwards, short sales
@pytest.mark.parametrize("inst", [Instrument.CALL, Instrument.FORWARD])
def test_call_or_forward_purchase_is_an_acquisition(inst):
    r = run([sell()], [buy("H1", "P2", D(2026, 12, 5), 1_000_000, instrument=inst)]).results[0]
    assert r.disallowed_loss == pytest.approx(50_000) and r.matches[0].replacement_instrument == inst.value


def test_bought_put_is_not_an_acquisition_and_deep_itm_written_put_warns():
    assert not run([sell()], [buy("H1", "P2", D(2026, 12, 5), 1_000_000, instrument=Instrument.PUT)]).results[0].matches
    put = Trade("H2", "P2", X.cusip, D(2026, 12, 5), Side.SELL, 1_000_000, 4.0, Instrument.PUT, deep_in_the_money=True)
    r = run([sell()], [put]).results[0]
    assert not r.is_wash_sale and any(w.kind == "deep_itm_put" for w in r.warnings)


def test_short_sale_closing_loss_with_identical_sale_in_window():
    # short 1,000,000 at 98 (received 980,000); cover at 101 (cost 1,010,000): loss 30,000
    short = TaxLot("S0", "P1", X.cusip, D(2026, 11, 1), -1_000_000, 980_000, 98.0)
    cover = Trade("C1", "P1", X.cusip, D(2026, 12, 20), Side.BUY_TO_COVER, 1_000_000, 101.0, proposed=True)
    clean = run([cover], lots=(short,)).results[0]
    assert clean.realized_gain == pytest.approx(-30_000) and not clean.is_wash_sale
    hist = [Trade("H5", "P2", X.cusip, D(2026, 12, 1), Side.SELL, 1_000_000, 99.0)]
    r = run([cover], hist, lots=(short,)).results[0]
    assert r.disallowed_loss == pytest.approx(30_000) and "closing a short sale" in r.matches[0].rule


# ---------------------------------------------------------------- holding period and character
@pytest.mark.parametrize("sale,term", [(D(2026, 12, 20), False), (D(2026, 12, 21), True)])
def test_more_than_one_year(sale, term):
    assert is_long_term(D(2025, 12, 20), sale) is term


def test_market_discount_ordinary_income():
    sec = Security("MDMDMD101", "muni", maturity_date=D(2034, 1, 1))
    lot = TaxLot("M1", "P1", sec.cusip, D(2024, 1, 1), 100_000, 90_000, 90.0)
    # discount 10 per 100; 10 complete years -> de minimis threshold 2.5, so not de minimis.
    # days held Jan 1 2024 -> Dec 20 2026 = 366 + 365 + 353 = 1,084; to maturity = 3,653 (3 leap days)
    # accrued = 10 x 1,084 / 3,653 x 1,000 = 2,967.42
    md, note = market_discount(lot, sec, D(2026, 12, 20), 100_000)
    assert md == pytest.approx(10 * 1084 / 3653 * 1000) and "tax-exempt" in note
    r = check_trades(lots=[lot], history=[], proposed=[Trade("S", "P1", sec.cusip, D(2026, 12, 20), Side.SELL,
                                                             100_000, 97.0, proposed=True)],
                     securities={sec.cusip: sec}, fund_map={}, configs={}, as_of=AS_OF).results[0]
    rel = r.reliefs[0]
    assert rel.gain == pytest.approx(7_000) and rel.ordinary_market_discount == pytest.approx(2967.42, abs=0.01)
    assert rel.capital_gain == pytest.approx(7_000 - 2967.42, abs=0.01) and r.ordinary_income == pytest.approx(2967.42, abs=0.01)


def test_de_minimis_market_discount_is_zero():
    sec = Security("MDMDMD101", "muni", maturity_date=D(2034, 1, 1))
    lot = TaxLot("M2", "P1", sec.cusip, D(2024, 1, 1), 100_000, 99_000, 99.0)     # 1.0 < 0.25 x 10 = 2.5
    md, note = market_discount(lot, sec, D(2026, 12, 20), 100_000)
    assert md == 0 and "de minimis" in note and complete_years(D(2024, 1, 1), D(2034, 1, 1)) == 10


def test_lot_methods():
    a = TaxLot("A", "P1", X.cusip, D(2024, 1, 1), 100, 90, 90.0)
    b = TaxLot("B", "P1", X.cusip, D(2025, 1, 1), 100, 110, 110.0)
    c = TaxLot("C", "P1", X.cusip, D(2026, 6, 1), 100, 100, 100.0)
    cfg = TaxConfig("F")
    pick = lambda m: [l.lot_id for l, _ in select_lots([a, b, c], 100, m, D(2026, 12, 20), 95.0, X, cfg)[0]]  # noqa: E731
    assert pick("fifo") == ["A"] and pick("lifo") == ["C"] and pick("hifo") == ["B"]
    # tax-optimal per 100 face: B long-term loss 15 x 20% = 3.00 benefit beats C short-term loss 5 x 37% = 1.85
    assert pick("tax_optimal") == ["B"]
    # make C's short-term loss 10 per 100: 10 x 37% = 3.70 now beats B's 3.00
    c2 = TaxLot("C", "P1", X.cusip, D(2026, 6, 1), 100, 105, 105.0)
    assert [l.lot_id for l, _ in select_lots([a, b, c2], 100, "tax_optimal", D(2026, 12, 20), 95.0, X, cfg)[0]] == ["C"]
    lots, errs = select_lots([a], 500, "fifo", D(2026, 12, 20), 95.0, X, cfg)
    assert errs and "only 100" in errs[0]


def test_short_cover_triggers_do_not_leak_into_ordinary_sales():
    """Regression: a short-sale check must not register sales as acquisitions for other loss sales."""
    short = TaxLot("S0", "P1", Z.cusip, D(2026, 11, 1), -1_000_000, 980_000, 98.0)
    cover = Trade("C1", "P1", Z.cusip, D(2026, 12, 20), Side.BUY_TO_COVER, 1_000_000, 101.0, proposed=True)
    res = run([cover, sell()], [Trade("H5", "P2", Z.cusip, D(2026, 12, 1), Side.SELL, 1_000_000, 99.0)],
              lots=(L1, short)).results
    assert res[0].is_wash_sale and not res[1].is_wash_sale and not res[1].matches

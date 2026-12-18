"""Wash-sale engine (IRC section 1091) for proposed trades, against open lots and trade history.

What it applies
- A LOSS on a sale is disallowed to the extent that, within 30 days before or after the sale date
  (a 61-day window), the same taxpayer acquired - or entered into a contract or option to acquire -
  substantially identical securities (BLOCK matches of the identity policy). Gains are unaffected.
- Taxpayer: wash sales look across every account of the same taxpayer; portfolios map to a fund.
- Partial replacement: only the loss on as many units as were acquired is disallowed. Loss units
  are matched to replacement units in order of acquisition, earliest first (Treas. Reg. 1.1091-1).
  An acquisition can serve as the replacement for only one loss, and the units being sold can never
  be their own replacement.
- The disallowed loss is added to the basis of the replacement (1091(d)) and the replacement's
  holding period includes that of the units sold (1223(3)).
- Short sales (1091(e)): a loss on closing a short sale is disallowed if, within 30 days before or
  after the closing, substantially identical securities were sold or another short sale was made.
- Options and forwards: buying a call or entering a forward purchase (e.g. a TBA purchase) is an
  acquisition. A WRITTEN deep-in-the-money put is reported as a warning (it may be treated as a
  contract to acquire), not blocked.
- WARN-level look-alikes (same issuer/coupon/maturity) are reported with the loss at stake.
Not tax advice: the identity policy, rates and these interpretations are configuration to be
confirmed by the fund's tax department.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from termscheck.tax.identity import BLOCK, WARN, IdentityPolicy
from termscheck.tax.lots import estimated_tax, relieve, relieve_short, select_lots
from termscheck.tax.models import (Instrument, Relief, Security, Side, TaxConfig, TaxLot, Trade, TradeResult,
                                   WashMatch, Warning_)

ACQUIRING = {Instrument.SECURITY, Instrument.CALL, Instrument.FORWARD}


@dataclass
class _Acq:
    ref: str
    portfolio: str
    cusip: str
    when: date
    quantity: float
    instrument: str
    proposed: bool
    lot_id: str | None = None
    used: float = 0.0

    @property
    def remaining(self) -> float:
        return self.quantity - self.used


@dataclass
class _LossItem:
    lot_id: str
    holding_start: date | None
    quantity: float
    loss_per_unit: float               # positive number
    relief: Relief | None = None


@dataclass
class _LossEvent:
    ref: str
    portfolio: str
    cusip: str
    when: date
    kind: str                          # "sale" | "short_cover"
    proposed: bool
    items: list[_LossItem]
    excluded: dict[str, float] = field(default_factory=dict)   # acquisition ref -> qty not usable


@dataclass
class CheckReport:
    as_of: date
    results: list[TradeResult]
    rules: str = __doc__ or ""

    def summary(self) -> dict:
        r = self.results
        return {"trades": len(r), "wash_sales": sum(1 for x in r if x.matches),
                "disallowed_loss": round(sum(x.disallowed_loss for x in r), 2),
                "realized_gain": round(sum(x.realized_gain for x in r), 2),
                "ordinary_income": round(sum(x.ordinary_income for x in r), 2),
                "estimated_tax": round(sum(x.estimated_tax for x in r), 2),
                "warnings": sum(len(x.warnings) for x in r),
                "errors": sum(len(x.errors) for x in r)}


def _sec(securities: dict[str, Security], cusip: str) -> Security:
    return securities.get(cusip) or Security(cusip)


def check_trades(*, lots: list[TaxLot], history: list[Trade], proposed: list[Trade],
                 securities: dict[str, Security], fund_map: dict[str, str], configs: dict[str, TaxConfig],
                 policy: IdentityPolicy | None = None, as_of: date) -> CheckReport:
    policy = policy or IdentityPolicy()
    fund = lambda p: fund_map.get(p, p)                                   # noqa: E731
    cfg = lambda p: configs.get(fund(p)) or TaxConfig(fund=fund(p))       # noqa: E731
    window = lambda p: timedelta(days=cfg(p).wash_window_days)            # noqa: E731

    book: dict[tuple[str, str], list[TaxLot]] = {}
    remaining: dict[str, float] = {}
    for l in lots:
        book.setdefault((l.portfolio, l.cusip), []).append(l)
        remaining[l.lot_id] = l.quantity

    # Acquisitions: history buys, open lots not explained by a history buy, proposed buys.
    acqs: list[_Acq] = []
    hist_buy_lots = {t.source_lot_id for t in history if t.source_lot_id}
    hist_buy_keys = {(t.portfolio, t.cusip, t.trade_date) for t in history if t.side is Side.BUY}
    for t in history:
        if t.side is Side.BUY and t.instrument in ACQUIRING:
            acqs.append(_Acq(t.trade_id, t.portfolio, t.cusip, t.trade_date, t.quantity, t.instrument.value, False,
                             t.source_lot_id))
    for l in lots:
        if l.quantity > 0 and l.lot_id not in hist_buy_lots and (l.portfolio, l.cusip, l.acquired) not in hist_buy_keys:
            acqs.append(_Acq(f"lot:{l.lot_id}", l.portfolio, l.cusip, l.acquired, l.quantity, "security", False,
                             l.lot_id))
    results: dict[str, TradeResult] = {}
    events: list[_LossEvent] = []
    for t in sorted(proposed, key=lambda x: x.trade_date):
        res = TradeResult(t, fund(t.portfolio))
        results[t.trade_id] = res
        if t.side is Side.BUY and t.instrument in ACQUIRING:
            acqs.append(_Acq(t.trade_id, t.portfolio, t.cusip, t.trade_date, t.quantity, t.instrument.value, True))
            continue
        sec = _sec(securities, t.cusip)
        if t.side is Side.SELL and t.instrument is Instrument.SECURITY:
            open_lots = [l for l in book.get((t.portfolio, t.cusip), []) if remaining[l.lot_id] > 0]
            open_lots = [_with_qty(l, remaining[l.lot_id]) for l in open_lots]
            method = t.lot_method or ("specific" if t.lot_ids else "fifo")
            chosen, errs = select_lots(open_lots, t.quantity, method, t.trade_date, t.price, sec, cfg(t.portfolio),
                                       t.lot_ids)
            res.errors += errs
            res.lot_method_used = method
            ev = _LossEvent(t.trade_id, t.portfolio, t.cusip, t.trade_date, "sale", True, [])
            for lot, q in chosen:
                r = relieve(lot, q, t.price, t.trade_date, sec)
                res.reliefs.append(r)
                remaining[lot.lot_id] -= q
                ev.excluded.update(_own_acquisitions(acqs, lot, q))
                if r.gain < 0:
                    ev.items.append(_LossItem(lot.lot_id, lot.start, q, -r.gain / q, r))
            if ev.items:
                events.append(ev)
        elif t.side is Side.BUY_TO_COVER:
            shorts = sorted((l for l in book.get((t.portfolio, t.cusip), []) if remaining[l.lot_id] < 0),
                            key=lambda l: (l.acquired, l.lot_id))
            left = t.quantity
            ev = _LossEvent(t.trade_id, t.portfolio, t.cusip, t.trade_date, "short_cover", True, [])
            for l in shorts:
                if left <= 1e-9:
                    break
                q = min(-remaining[l.lot_id], left)
                r = relieve_short(_with_qty(l, remaining[l.lot_id]), q, t.price, t.trade_date)
                res.reliefs.append(r)
                remaining[l.lot_id] += q
                left -= q
                ev.excluded[f"lot:{l.lot_id}"] = float("inf")
                if r.gain < 0:
                    ev.items.append(_LossItem(l.lot_id, l.start, q, -r.gain / q, r))
            if left > 1e-6:
                res.errors.append(f"no open short position for {left:,.0f} of the {t.quantity:,.0f} face to cover")
            if ev.items:
                events.append(ev)
        elif t.side is Side.SELL and t.instrument is Instrument.PUT:
            res.lot_method_used = "n/a"
            if t.deep_in_the_money:
                res.warnings.append(Warning_(t.trade_id, "deep_itm_put",
                                             "Writing a deep-in-the-money put may be treated as a contract to acquire "
                                             "the underlying (Rev. Rul. 85-87); a loss sale of a substantially identical "
                                             "security within 30 days could then be a wash sale."))

    # Recent historical losses: a proposed purchase can turn them into wash sales.
    first = min((t.trade_date for t in proposed), default=as_of)
    for t in history:
        if t.realized_gain is not None and t.realized_gain < 0 and t.trade_date >= first - timedelta(days=61):
            kind = "sale" if t.side is Side.SELL else "short_cover" if t.side is Side.BUY_TO_COVER else None
            if kind:
                events.append(_LossEvent(t.trade_id, t.portfolio, t.cusip, t.trade_date, kind, False,
                                         [_LossItem(t.trade_id, t.holding_start, t.quantity,
                                                    -t.realized_gain / t.quantity)]))

    triggers: list[_Acq] = []          # sells / short sales that can replace a short-sale loss (kept apart
                                       # from acquisitions: a sale is never a replacement for a sale)
    sell_triggers = [t for t in [*history, *proposed]
                     if t.side in (Side.SELL, Side.SELL_SHORT) and t.instrument is Instrument.SECURITY]
    written_puts = [t for t in [*history, *proposed]
                    if t.side is Side.SELL and t.instrument is Instrument.PUT and t.deep_in_the_money]

    for ev in sorted(events, key=lambda e: (e.when, not e.proposed, e.ref)):
        payer, w = fund(ev.portfolio), window(ev.portfolio)
        sec = _sec(securities, ev.cusip)
        lo, hi = ev.when - w, ev.when + w
        if ev.kind == "sale":
            pool = [a for a in acqs if fund(a.portfolio) == payer and lo <= a.when <= hi and a.ref != ev.ref]
            cands, warns = [], []
            for a in sorted(pool, key=lambda a: (a.when, a.ref)):
                level, why = policy.match(sec, _sec(securities, a.cusip))
                usable = a.remaining - ev.excluded.get(a.ref, 0.0)
                if level == BLOCK and usable > 1e-9:
                    cands.append((a, usable, why))
                elif level == WARN:
                    warns.append((a, why))
            _match(ev, cands, results, rule_prefix="acquired")
        else:
            cands, warns = [], []
            for t in sorted(sell_triggers, key=lambda t: (t.trade_date, t.trade_id)):
                if fund(t.portfolio) != payer or not (lo <= t.trade_date <= hi) or t.trade_id == ev.ref:
                    continue
                level, why = policy.match(sec, _sec(securities, t.cusip))
                if level is None:
                    continue
                acq = _trigger_acq(triggers, t)
                if level == BLOCK and acq.remaining > 1e-9:
                    cands.append((acq, acq.remaining, why))
                elif level == WARN:
                    warns.append((acq, why))
            _match(ev, cands, results, rule_prefix="sold or sold short")
        for a, why in warns:
            target = ev.ref if ev.proposed else (a.ref if a.proposed else None)
            if target and target in results:
                at_stake = sum(i.loss_per_unit for i in ev.items) / max(len(ev.items), 1) * min(
                    a.quantity, sum(i.quantity for i in ev.items))
                results[target].warnings.append(Warning_(
                    target, "substantially_identical_possible",
                    f"{a.cusip} ({a.ref}, {a.when.isoformat()}) {why}. Not blocked by policy; if your tax "
                    f"team treats it as identical, about ${at_stake:,.2f} of loss would be disallowed.", a.ref))
        for p in written_puts:
            if fund(p.portfolio) == payer and lo <= p.trade_date <= hi and \
                    policy.match(sec, _sec(securities, p.cusip))[0] == BLOCK:
                target = ev.ref if ev.proposed else (p.trade_id if p.proposed else None)
                if target and target in results:
                    results[target].warnings.append(Warning_(
                        target, "deep_itm_put", f"Deep-in-the-money put written on {p.cusip} on "
                        f"{p.trade_date.isoformat()} ({p.trade_id}) within 30 days of the loss sale {ev.ref}: it may be "
                        "treated as a contract to acquire, making this a wash sale.", p.trade_id))

    for res in results.values():
        _finalise(res, cfg(res.trade.portfolio))
    return CheckReport(as_of, [results[t.trade_id] for t in proposed])


def _with_qty(lot: TaxLot, qty: float) -> TaxLot:
    from dataclasses import replace
    if abs(qty - lot.quantity) < 1e-9:
        return lot
    return replace(lot, quantity=qty, adjusted_basis=lot.basis_per_unit() * qty)


def _own_acquisitions(acqs: list[_Acq], lot: TaxLot, qty: float) -> dict[str, float]:
    """Acquisitions that created the lot being sold: they can't replace it."""
    out = {}
    for a in acqs:
        if a.lot_id == lot.lot_id or (a.portfolio == lot.portfolio and a.cusip == lot.cusip and a.when == lot.acquired
                                      and not a.proposed):
            out[a.ref] = out.get(a.ref, 0.0) + qty
    return out


def _trigger_acq(acqs: list[_Acq], t: Trade) -> _Acq:
    """Sells / short sales used as short-sale replacement triggers (tracked in their own list)."""
    ref = f"trigger:{t.trade_id}"
    for a in acqs:
        if a.ref == ref:
            return a
    a = _Acq(ref, t.portfolio, t.cusip, t.trade_date, t.quantity, t.side.value, t.proposed)
    acqs.append(a)
    return a


def _match(ev: _LossEvent, cands, results: dict[str, TradeResult], rule_prefix: str) -> None:
    items = sorted(ev.items, key=lambda i: (i.holding_start or ev.when, i.lot_id))
    ci = 0
    for item in items:
        left = item.quantity
        while left > 1e-9 and ci < len(cands):
            a, usable, why = cands[ci]
            take = min(left, usable, a.remaining)
            if take <= 1e-9:
                ci += 1
                continue
            a.used += take
            cands[ci] = (a, usable - take, why)
            left -= take
            dis = take * item.loss_per_unit
            if item.relief is not None:
                item.relief.disallowed_loss += dis
                item.relief.allowed_loss = max(item.relief.allowed_loss - dis, 0.0)
            m = WashMatch(ev.ref, item.lot_id, a.ref.replace("trigger:", "").replace("lot:", "lot "), a.when,
                          a.instrument, a.proposed, take, dis,
                          basis_adjustment_to=(f"basis of the replacement ({a.ref.replace('trigger:', '')})"
                                               if ev.kind == "sale" else f"the later position ({a.ref.replace('trigger:', '')})"),
                          holding_period_from=item.holding_start or ev.when,
                          rule=f"{'loss on sale' if ev.kind == 'sale' else 'loss on closing a short sale'} {ev.ref} "
                               f"({ev.when.isoformat()}); substantially identical {rule_prefix} {a.when.isoformat()} "
                               f"({why})",
                          sale_date=ev.when)
            if ev.proposed and ev.ref in results:
                results[ev.ref].matches.append(m)
            elif a.proposed and a.ref.replace("trigger:", "") in results:
                results[a.ref.replace("trigger:", "")].matches.append(m)
            if usable - take <= 1e-9:
                ci += 1


def _finalise(res: TradeResult, cfg: TaxConfig) -> None:
    t = res.trade
    res.realized_gain = sum(r.gain for r in res.reliefs)
    res.ordinary_income = sum(r.ordinary_market_discount for r in res.reliefs)
    res.disallowed_loss = sum(m.disallowed_loss for m in res.matches)
    res.allowed_loss = sum(r.allowed_loss for r in res.reliefs)
    res.estimated_tax = sum(estimated_tax(r, cfg) for r in res.reliefs)
    if any(r.gain < 0 for r in res.reliefs):
        res.earliest_clean_repurchase = t.trade_date + timedelta(days=cfg.wash_window_days + 1)
    if res.matches and t.side is Side.BUY:
        # the purchase itself creates the wash sale: it would be clean 31 days after the latest loss sale
        res.earliest_clean_repurchase = max(m.sale_date for m in res.matches) + timedelta(days=cfg.wash_window_days + 1)
    if res.disallowed_loss > 0 and not cfg.state_conforms_to_wash_sale and cfg.state_rate:
        res.warnings.append(Warning_(t.trade_id, "state",
                                     f"State {cfg.state} does not follow the federal wash-sale rule in this "
                                     f"configuration: the ${res.disallowed_loss:,.2f} loss stays deductible for state "
                                     f"tax (about ${res.disallowed_loss * cfg.state_rate:,.2f} at {cfg.state_rate:.2%})."))


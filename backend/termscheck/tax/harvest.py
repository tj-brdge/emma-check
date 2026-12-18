"""Tax-loss harvesting: which lots to sell now, what to buy instead, and what it is worth.

Method
1. Realised gains so far this year per taxpayer (fund), split short / long term, from history.
2. Candidates: open long lots whose unrealised loss is at least `min_loss` and `min_loss_pct`.
3. Each candidate is run through the wash-sale engine as a sale today, together with recent
   purchases and any PLANNED purchases (so a harvest that a planned buy would undo is caught).
   Only the allowed part of the loss counts.
4. Value: short-term losses offset short-term gains first (ordinary rate), then long-term gains;
   long-term losses offset long-term gains first, then short-term. Losses beyond this year's gains
   are reported as carryforward and not valued this year.
5. Greedy selection by current-year value, up to `max_trades`.
6. Replacements: similar securities from the universe that are neither blocked nor warned as
   substantially identical; for a single-state fund, in-state munis rank first. The original can be
   bought back without a wash sale from 31 days after the harvest date.
Estimates use the configured (assumed) rates. Not tax advice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from termscheck.tax.identity import IdentityPolicy
from termscheck.tax.lots import is_long_term
from termscheck.tax.models import Security, Side, TaxConfig, TaxLot, Trade
from termscheck.tax.wash import check_trades


@dataclass
class Replacement:
    cusip: str
    description: str
    score: float
    reasons: list[str]


@dataclass
class HarvestCandidate:
    lot: TaxLot
    security: Security
    unrealized_loss: float
    term: str
    allowed_loss: float
    disallowed_loss: float
    blocked_by: list[str]
    value: float = 0.0
    offsets: dict[str, float] = field(default_factory=dict)
    selected: bool = False
    replacements: list[Replacement] = field(default_factory=list)
    repurchase_from: date | None = None
    trade: Trade | None = None
    note: str | None = None


@dataclass
class HarvestPlan:
    taxpayer: str
    as_of: date
    realized_st: float
    realized_lt: float
    candidates: list[HarvestCandidate]
    harvested_st: float = 0.0
    harvested_lt: float = 0.0
    tax_saved: float = 0.0
    carryforward: float = 0.0

    @property
    def trades(self) -> list[Trade]:
        return [c.trade for c in self.candidates if c.selected and c.trade]


def realized_ytd(history: list[Trade], taxpayer: str, fund_map: dict[str, str], as_of: date) -> tuple[float, float]:
    st = lt = 0.0
    for t in history:
        if t.realized_gain is None or t.trade_date.year != as_of.year or t.trade_date > as_of:
            continue
        if fund_map.get(t.portfolio, t.portfolio) != taxpayer:
            continue
        if t.holding_start is not None and is_long_term(t.holding_start, t.trade_date):
            lt += t.realized_gain
        else:
            st += t.realized_gain
    return st, lt


def _similarity(a: Security, b: Security, cfg: TaxConfig) -> tuple[float, list[str]]:
    reasons, score = [], 0.0
    if a.asset_class != b.asset_class:
        return -1, []
    if a.sector and a.sector == b.sector:
        score += 2
        reasons.append(f"same sector ({a.sector})")
    if a.rating and a.rating == b.rating:
        score += 2
        reasons.append(f"same rating ({a.rating})")
    if a.maturity_date and b.maturity_date:
        yrs = abs((a.maturity_date - b.maturity_date).days) / 365.25
        if yrs > 4:
            return -1, []
        score += 2 - yrs / 2
        reasons.append(f"maturity within {yrs:.1f} years")
    if a.coupon is not None and b.coupon is not None:
        gap = abs(a.coupon - b.coupon)
        if gap > 0.0125:
            return -1, []
        score += 1 - gap * 80
        reasons.append(f"coupon {b.coupon:.3%}")
    if a.asset_class == "muni" and cfg.state:
        if b.state == cfg.state:
            score += 3
            reasons.append(f"in-state ({cfg.state}): interest stays state-exempt")
        else:
            score -= 3
            reasons.append(f"out-of-state: interest would be {cfg.state}-taxable")
    if a.program and a.program == b.program:
        score += 1
    return score, reasons


def suggest_replacements(sec: Security, universe: dict[str, Security], policy: IdentityPolicy, cfg: TaxConfig,
                         n: int = 3) -> list[Replacement]:
    out = []
    for other in universe.values():
        if other.cusip == sec.cusip:
            continue
        level, _ = policy.match(sec, other)
        if level is not None:          # blocked OR warned look-alike: not a safe replacement
            continue
        score, reasons = _similarity(sec, other, cfg)
        if score > 0:
            out.append(Replacement(other.cusip, other.description, round(score, 2), reasons))
    return sorted(out, key=lambda r: (-r.score, r.cusip))[:n]


def plan_harvest(*, taxpayer: str, lots: list[TaxLot], history: list[Trade], planned: list[Trade],
                 securities: dict[str, Security], fund_map: dict[str, str], configs: dict[str, TaxConfig],
                 policy: IdentityPolicy | None = None, as_of: date, min_loss: float = 1_000.0,
                 min_loss_pct: float = 0.01, max_trades: int = 10, include_carryforward: bool = False) -> HarvestPlan:
    policy = policy or IdentityPolicy()
    cfg = configs.get(taxpayer) or TaxConfig(taxpayer)
    st, lt = realized_ytd(history, taxpayer, fund_map, as_of)
    cands: list[HarvestCandidate] = []
    for lot in lots:
        if lot.quantity <= 0 or fund_map.get(lot.portfolio, lot.portfolio) != taxpayer:
            continue
        sec = securities.get(lot.cusip)
        if sec is None or sec.price is None:
            continue
        value_now = sec.price / 100.0 * lot.quantity
        loss = lot.adjusted_basis - value_now
        if loss < min_loss or loss / lot.adjusted_basis < min_loss_pct:
            continue
        trade = Trade(f"HARVEST-{lot.lot_id}", lot.portfolio, lot.cusip, as_of, Side.SELL, lot.quantity, sec.price,
                      lot_ids=(lot.lot_id,), lot_method="specific", proposed=True)
        res = check_trades(lots=lots, history=history, proposed=[trade, *planned], securities=securities,
                           fund_map=fund_map, configs=configs, policy=policy, as_of=as_of).results[0]
        term = "long" if is_long_term(lot.start, as_of) else "short"
        cands.append(HarvestCandidate(lot, sec, loss, term, res.allowed_loss, res.disallowed_loss,
                                      [f"{m.replacement_ref} ({m.replacement_date.isoformat()})" for m in res.matches],
                                      trade=trade, repurchase_from=as_of + timedelta(days=cfg.wash_window_days + 1)))

    # Greedy by current-year value given the remaining gains to offset.
    gains = {"short": max(st, 0.0), "long": max(lt, 0.0)}
    rate = {"short": cfg.federal_ordinary_rate + cfg.state_rate, "long": cfg.federal_lt_rate + cfg.state_rate}

    def value(c: HarvestCandidate) -> tuple[float, dict[str, float]]:
        left, v, used = c.allowed_loss, 0.0, {}
        for bucket in ((c.term, "long" if c.term == "short" else "short")):
            take = min(left, gains[bucket])
            if take > 0:
                v += take * rate[bucket]
                used[bucket] = take
                left -= take
        return v, used

    chosen = 0
    pool = [c for c in cands if c.allowed_loss > 0]
    while pool and chosen < max_trades:
        for c in pool:
            c.value, c.offsets = value(c)
        best = max(pool, key=lambda c: (c.value, c.allowed_loss))
        if best.value <= 0 and not include_carryforward:
            break
        best.selected = True
        for b, amt in best.offsets.items():
            gains[b] -= amt
        chosen += 1
        pool.remove(best)
    plan = HarvestPlan(taxpayer, as_of, st, lt, sorted(cands, key=lambda c: (not c.selected, -c.value, -c.allowed_loss)))
    for c in plan.candidates:
        if c.selected:
            c.replacements = suggest_replacements(c.security, securities, policy, cfg)
            if not c.replacements:
                c.note = (f"No similar security in the holdings universe passes the identity policy"
                          f"{' and stays in-state' if cfg.state and c.security.asset_class == 'muni' else ''}; "
                          f"hold cash or buy the original back from {c.repurchase_from.isoformat()} "
                          "without a wash sale.")
            if c.term == "short":
                plan.harvested_st += c.allowed_loss
            else:
                plan.harvested_lt += c.allowed_loss
            plan.tax_saved += c.value
            plan.carryforward += c.allowed_loss - sum(c.offsets.values())
    return plan

"""Tax checks and harvest plans over uploaded tax files and the holdings universe."""
from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from termscheck.audit import record
from termscheck.db.models import TaxCheck, TaxRecord, UploadBatch, VendorTerms
from termscheck.services.serialize import jsonable
from termscheck.tax import IdentityPolicy, Security, check_trades, compare_methods, plan_harvest
from termscheck.tax import io as tio

INPUT_KINDS = {"lots": "tax_lots", "history": "trade_history", "proposed": "proposed_trades",
               "fund_map": "fund_map", "config": "tax_config", "groups": "equivalence_groups",
               "holdings": "holdings"}
REQUIRED_INPUTS = ("lots", "proposed")


class TaxInputError(ValueError):
    pass


def latest_batch(session: Session, kind: str) -> int | None:
    return session.scalars(select(UploadBatch.id).where(UploadBatch.kind == kind)
                           .order_by(UploadBatch.id.desc())).first()


def resolve_inputs(session: Session, ids: dict[str, int | None], required=REQUIRED_INPUTS) -> dict[str, int | None]:
    out = {}
    for name, kind in INPUT_KINDS.items():
        bid = ids.get(name) or latest_batch(session, kind)
        if bid is not None:
            b = session.get(UploadBatch, bid)
            if b is None or b.kind != kind:
                raise TaxInputError(f"batch {bid} is not a {kind} upload")
        out[name] = bid
    missing = [n for n in required if out.get(n) is None]
    if missing:
        raise TaxInputError("upload these first: " + ", ".join(INPUT_KINDS[m] for m in missing))
    return out


def _rows(session: Session, batch_id: int | None) -> list[dict]:
    if batch_id is None:
        return []
    return [r.data for r in session.scalars(select(TaxRecord).where(TaxRecord.batch_id == batch_id)
                                            .order_by(TaxRecord.row_no))]


def universe(session: Session, holdings_batch_id: int | None) -> dict[str, Security]:
    if holdings_batch_id is None:
        return {}
    out = {}
    for v in session.scalars(select(VendorTerms).where(VendorTerms.batch_id == holdings_batch_id)):
        program = v.description.split()[0] if v.asset_class == "agency_mbs" and v.description else None
        out[v.cusip] = Security(v.cusip, v.asset_class, v.description, v.coupon, v.maturity_date, v.state, v.sector,
                                v.rating, program, v.price)
    return out


def load(session: Session, ids: dict[str, int | None]) -> dict[str, Any]:
    hist_rows, prop_rows = _rows(session, ids["history"]), _rows(session, ids["proposed"])
    secs = universe(session, ids["holdings"])
    for rows in (hist_rows, prop_rows):
        for c, s in tio.trade_securities(rows).items():
            secs.setdefault(c, s)
    return {"lots": tio.to_lots(_rows(session, ids["lots"])), "history": tio.to_trades(hist_rows, False),
            "proposed": tio.to_trades(prop_rows, True), "fund_map": tio.to_fund_map(_rows(session, ids["fund_map"])),
            "configs": tio.to_configs(_rows(session, ids["config"])),
            "policy": IdentityPolicy(tio.to_groups(_rows(session, ids["groups"]))), "securities": secs}


def run_trade_check(session: Session, *, as_of: date, user: str, ids: dict[str, int | None]) -> TaxCheck:
    ids = resolve_inputs(session, ids)
    d = load(session, ids)
    rep = check_trades(lots=d["lots"], history=d["history"], proposed=d["proposed"], securities=d["securities"],
                       fund_map=d["fund_map"], configs=d["configs"], policy=d["policy"], as_of=as_of)
    results = []
    for res in rep.results:
        t = res.trade
        others = [x for x in d["proposed"] if x.trade_id != t.trade_id]
        rows, best = compare_methods(t, lots=d["lots"], history=d["history"], other_proposed=others,
                                     securities=d["securities"], fund_map=d["fund_map"], configs=d["configs"],
                                     policy=d["policy"], as_of=as_of)
        sec = d["securities"].get(t.cusip)
        results.append(jsonable(res) | {"is_wash_sale": res.is_wash_sale,
                                        "description": sec.description if sec else "",
                                        "methods": jsonable(rows), "recommended_method": best})
    check = TaxCheck(kind="trade_check", as_of=as_of, inputs=ids, summary=rep.summary(),
                     results={"trades": results, "rules": rep.rules}, created_by=user)
    session.add(check)
    session.flush()
    record(session, actor=user, event_type="tax.trade_check", entity_type="tax_check", entity_id=check.id,
           payload={"as_of": as_of, "inputs": ids, "summary": check.summary,
                    "wash_sales": [r["trade"]["trade_id"] for r in results if r["is_wash_sale"]]})
    return check


def run_harvest(session: Session, *, as_of: date, user: str, ids: dict[str, int | None], taxpayer: str,
                min_loss: float = 1_000.0, min_loss_pct: float = 0.01, max_trades: int = 10,
                include_carryforward: bool = False) -> TaxCheck:
    ids = resolve_inputs(session, ids, required=("lots", "holdings"))
    d = load(session, ids)
    plan = plan_harvest(taxpayer=taxpayer, lots=d["lots"], history=d["history"], planned=d["proposed"],
                        securities=d["securities"], fund_map=d["fund_map"], configs=d["configs"], policy=d["policy"],
                        as_of=as_of, min_loss=min_loss, min_loss_pct=min_loss_pct, max_trades=max_trades,
                        include_carryforward=include_carryforward)
    summary = {"taxpayer": taxpayer, "realized_st": plan.realized_st, "realized_lt": plan.realized_lt,
               "candidates": len(plan.candidates), "selected": sum(c.selected for c in plan.candidates),
               "harvested_st": round(plan.harvested_st, 2), "harvested_lt": round(plan.harvested_lt, 2),
               "tax_saved": round(plan.tax_saved, 2), "carryforward": round(plan.carryforward, 2),
               "blocked": sum(1 for c in plan.candidates if c.disallowed_loss > 0)}
    cands = [jsonable(c) | {"description": c.security.description} for c in plan.candidates]
    for c in cands:
        c.pop("security", None)
    check = TaxCheck(kind="harvest", as_of=as_of, inputs=ids | {"taxpayer": taxpayer, "min_loss": min_loss,
                                                                 "max_trades": max_trades,
                                                                 "include_carryforward": include_carryforward},
                     summary=summary, results={"candidates": cands}, created_by=user)
    session.add(check)
    session.flush()
    record(session, actor=user, event_type="tax.harvest_plan", entity_type="tax_check", entity_id=check.id,
           payload={"as_of": as_of, "inputs": check.inputs, "summary": summary})
    return check


def taxpayers(session: Session) -> list[str]:
    bid = latest_batch(session, "fund_map")
    return sorted({r["fund"] for r in _rows(session, bid)}) if bid else []

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from termscheck.api.deps import current_user, get_session
from termscheck.db.models import TaxCheck
from termscheck.services.tax import TaxInputError, run_harvest, run_trade_check, taxpayers

router = APIRouter(prefix="/api/tax", tags=["tax"])


class Inputs(BaseModel):
    as_of: date
    lots: int | None = None
    history: int | None = None
    proposed: int | None = None
    fund_map: int | None = None
    config: int | None = None
    groups: int | None = None
    holdings: int | None = None

    def ids(self) -> dict:
        return {k: getattr(self, k) for k in ("lots", "history", "proposed", "fund_map", "config", "groups", "holdings")}


class HarvestRequest(Inputs):
    taxpayer: str
    min_loss: float = 1_000.0
    min_loss_pct: float = 0.01
    max_trades: int = 10
    include_carryforward: bool = False


def check_json(c: TaxCheck, full: bool = True) -> dict:
    out = {"id": c.id, "kind": c.kind, "as_of": c.as_of.isoformat(), "inputs": c.inputs, "summary": c.summary,
           "created_by": c.created_by, "created_at": c.created_at.isoformat() if c.created_at else None}
    if full:
        out["results"] = c.results
    return out


@router.post("/trade-check")
def trade_check(req: Inputs, user: str = Depends(current_user), session: Session = Depends(get_session)):
    try:
        c = run_trade_check(session, as_of=req.as_of, user=user, ids=req.ids())
    except TaxInputError as e:
        session.rollback()
        raise HTTPException(422, str(e))
    session.commit()
    return check_json(c)


@router.post("/harvest")
def harvest(req: HarvestRequest, user: str = Depends(current_user), session: Session = Depends(get_session)):
    try:
        c = run_harvest(session, as_of=req.as_of, user=user, ids=req.ids(), taxpayer=req.taxpayer,
                        min_loss=req.min_loss, min_loss_pct=req.min_loss_pct, max_trades=req.max_trades,
                        include_carryforward=req.include_carryforward)
    except TaxInputError as e:
        session.rollback()
        raise HTTPException(422, str(e))
    session.commit()
    return check_json(c)


@router.get("/checks")
def list_checks(session: Session = Depends(get_session)):
    return [check_json(c, full=False) for c in session.scalars(select(TaxCheck).order_by(TaxCheck.id.desc()))]


@router.get("/checks/{check_id}")
def get_check(check_id: int, session: Session = Depends(get_session)):
    c = session.get(TaxCheck, check_id)
    if c is None:
        raise HTTPException(404, "tax check not found")
    return check_json(c)


@router.get("/taxpayers")
def list_taxpayers(session: Session = Depends(get_session)):
    return taxpayers(session)

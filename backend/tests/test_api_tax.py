"""Tax checks through the HTTP API and PostgreSQL, on the synthetic tax files."""
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.db
SYN = Path(__file__).resolve().parents[2] / "data" / "synthetic"
TAX = SYN / "tax"
SCEN = json.loads((TAX / "tax_scenarios.json").read_text())
KINDS = ("fund_map", "tax_config", "equivalence_groups", "tax_lots", "trade_history", "proposed_trades")


def up(client, kind, path):
    r = client.post(f"/api/uploads/{kind}", files={"file": (path.name, path.read_bytes(), "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()["batch"]["id"]


@pytest.fixture
def tax_loaded(client):
    up(client, "holdings", SYN / "holdings_combined.csv")
    return {k: up(client, k, TAX / f"{k}.csv") for k in KINDS}


def test_trade_check_matches_every_planted_scenario(client, tax_loaded):
    r = client.post("/api/tax/trade-check", json={"as_of": SCEN["as_of"]})
    assert r.status_code == 200, r.text
    body = r.json()
    by = {t["trade"]["trade_id"]: t for t in body["results"]["trades"]}
    for s in SCEN["scenarios"]:
        t = by[s["trade_id"]]
        assert t["is_wash_sale"] is s["wash"], s["id"]
        assert t["disallowed_loss"] == pytest.approx(s["disallowed"], abs=0.01), s["id"]
        if s.get("warning"):
            assert s["warning"] in [w["kind"] for w in t["warnings"]], s["id"]
        if "ordinary" in s:
            assert (t["ordinary_income"] > 0) is s["ordinary"], s["id"]
        if s.get("clean_from"):
            assert t["earliest_clean_repurchase"] == s["clean_from"], s["id"]
    w01 = by["P-W01"]
    assert w01["matches"][0]["replacement_ref"] == "H-W01" and w01["recommended_method"]
    assert {m["method"] for m in w01["methods"]} >= {"fifo", "lifo", "hifo", "tax_optimal", "specific"}
    assert body["summary"]["wash_sales"] == sum(s["wash"] for s in SCEN["scenarios"])
    ev = client.get("/api/audit?event_type=tax.trade_check").json()
    assert ev and set(ev[0]["payload"]["wash_sales"]) == {s["trade_id"] for s in SCEN["scenarios"] if s["wash"]}


def test_harvest_plan(client, tax_loaded):
    r = client.post("/api/tax/harvest", json={"as_of": SCEN["as_of"], "taxpayer": "FUND-NY-MUNI", "max_trades": 5})
    assert r.status_code == 200, r.text
    s = r.json()["summary"]
    # 80,000 LT gain less W14's 12,000 LT loss realised on Dec 8 (holding period from 2024)
    assert s["realized_st"] == 150_000 and s["realized_lt"] == 68_000
    assert 0 < s["selected"] <= 5 and s["tax_saved"] > 0
    sel = [c for c in r.json()["results"]["candidates"] if c["selected"]]
    assert all(c["allowed_loss"] > 0 for c in sel)
    assert all(c["replacements"] or "buy the original back from" in c["note"] for c in sel)
    # including carryforward selects more lots; at least one gets replacement suggestions
    r2 = client.post("/api/tax/harvest", json={"as_of": SCEN["as_of"], "taxpayer": "FUND-NY-MUNI", "max_trades": 5,
                                               "include_carryforward": True}).json()
    sel2 = [c for c in r2["results"]["candidates"] if c["selected"]]
    assert len(sel2) == 5 and any(c["replacements"] for c in sel2) and r2["summary"]["carryforward"] > 0
    assert client.get("/api/tax/taxpayers").json() == ["FUND-MBS", "FUND-NY-MUNI"]
    assert [c["kind"] for c in client.get("/api/tax/checks").json()] == ["harvest", "harvest"]


def test_missing_inputs_and_bad_files(client):
    r = client.post("/api/tax/trade-check", json={"as_of": "2026-12-18"})
    assert r.status_code == 422 and "upload these first" in r.json()["detail"]
    bad = "trade_id,portfolio,cusip,trade_date,side,quantity,price\nT1,P1,NOTACUSIP,2026-12-21,swap,-5,90\n"
    r = client.post("/api/uploads/proposed_trades", files={"file": ("p.csv", bad, "text/csv")})
    assert r.status_code == 422
    cols = {e["column"] for e in r.json()["detail"]["errors"]}
    assert {"cusip", "side", "quantity"} <= cols


def test_tax_tables_are_append_only(client, tax_loaded, engine):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    client.post("/api/tax/trade-check", json={"as_of": SCEN["as_of"]})
    for sql in ("DELETE FROM tax_record", "UPDATE tax_check SET created_by='x'"):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as c:
                c.execute(text(sql))

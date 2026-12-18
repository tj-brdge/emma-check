"""CSV formats for the tax module: parse (whole-file validation, row-level errors) and write.

fund_map            portfolio, fund
tax_config          fund, state, federal_ordinary_rate, federal_lt_rate, state_rate, state_conforms_to_wash_sale
                    (rates in percent)
equivalence_groups  group, cusip                       (tax-team list of substantially identical CUSIPs)
tax_lots            portfolio, cusip, lot_id, acquired, quantity, adjusted_basis, acquisition_price
                    [, holding_start, revised_issue_price]   (short positions: negative quantity,
                    adjusted_basis = amount received on the short sale)
trade_history       trade_id, portfolio, cusip, trade_date, side, quantity, price
                    [, instrument, realized_gain, holding_start, source_lot_id, deep_in_the_money,
                       description, coupon, maturity_date, state, asset_class]
proposed_trades     trade_id, portfolio, cusip, trade_date, side, quantity, price
                    [, instrument, lot_method, lot_ids (separated by ;), deep_in_the_money,
                       description, coupon, maturity_date, state, asset_class]
Blank optional cells stay blank (None). Coupons in percent.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from termscheck.core.identifiers import is_valid_cusip
from termscheck.tax.lots import METHODS
from termscheck.tax.models import Instrument, Security, Side, TaxConfig, TaxLot, Trade

KINDS = ("fund_map", "tax_config", "equivalence_groups", "tax_lots", "trade_history", "proposed_trades")
REQUIRED = {
    "fund_map": ["portfolio", "fund"],
    "tax_config": ["fund"],
    "equivalence_groups": ["group", "cusip"],
    "tax_lots": ["portfolio", "cusip", "lot_id", "acquired", "quantity", "adjusted_basis", "acquisition_price"],
    "trade_history": ["trade_id", "portfolio", "cusip", "trade_date", "side", "quantity", "price"],
    "proposed_trades": ["trade_id", "portfolio", "cusip", "trade_date", "side", "quantity", "price"],
}
NULLS = {"", "na", "n/a", "null", "none", "-", "--"}


@dataclass
class TaxParse:
    kind: str
    rows: list[dict[str, Any]] = field(default_factory=list)     # normalised rows (JSON-able)
    errors: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _cell(row, k):
    v = row.get(k)
    if v is None:
        return None
    v = v.strip()
    return None if v.lower() in NULLS else v


def parse(kind: str, text: str) -> TaxParse:
    if kind not in KINDS:
        raise ValueError(f"unknown tax file kind {kind!r}")
    out = TaxParse(kind)
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text))
    heads = {("" if h is None else h).strip().lower().replace(" ", "_"): h for h in (reader.fieldnames or [])}
    missing = [c for c in REQUIRED[kind] if c not in heads]
    if missing:
        out.errors += [{"row": 0, "column": c, "message": "required column missing"} for c in missing]
        return out
    for n, raw in enumerate(reader, start=1):
        row = {k: _cell(raw, h) for k, h in heads.items()}
        errs: list[tuple[str, str]] = []

        def need(k):
            if row.get(k) is None:
                errs.append((k, "required value missing"))
            return row.get(k)

        def num(k, required=False, pct=False):
            v = need(k) if required else row.get(k)
            if v is None:
                return None
            try:
                x = float(v.replace(",", "").replace("$", "").rstrip("%"))
            except ValueError:
                errs.append((k, f"not a number: {v!r}"))
                return None
            return x / 100.0 if pct else x

        def day(k, required=False):
            v = need(k) if required else row.get(k)
            if v is None:
                return None
            for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
                try:
                    return datetime.strptime(v, fmt).date().isoformat()
                except ValueError:
                    pass
            errs.append((k, f"unrecognised date: {v!r}"))
            return None

        def cusip(k="cusip"):
            v = need(k)
            if v is not None and not is_valid_cusip(v.upper()):
                errs.append((k, f"invalid CUSIP {v!r}"))
            return None if v is None else v.upper()

        def flag(k):
            v = row.get(k)
            return v is not None and v.lower() in ("1", "true", "yes", "y")

        rec: dict[str, Any] = {"row": n}
        if kind == "fund_map":
            rec |= {"portfolio": need("portfolio"), "fund": need("fund")}
        elif kind == "tax_config":
            conf = row.get("state_conforms_to_wash_sale")
            rec |= {"fund": need("fund"), "state": (row.get("state") or None) and row["state"].upper(),
                    "federal_ordinary_rate": num("federal_ordinary_rate", pct=True),
                    "federal_lt_rate": num("federal_lt_rate", pct=True), "state_rate": num("state_rate", pct=True),
                    "state_conforms_to_wash_sale": True if conf is None else conf.lower() in ("1", "true", "yes", "y")}
        elif kind == "equivalence_groups":
            rec |= {"group": need("group"), "cusip": cusip()}
        elif kind == "tax_lots":
            rec |= {"portfolio": need("portfolio"), "cusip": cusip(), "lot_id": need("lot_id"),
                    "acquired": day("acquired", True), "quantity": num("quantity", True),
                    "adjusted_basis": num("adjusted_basis", True), "acquisition_price": num("acquisition_price", True),
                    "holding_start": day("holding_start"), "revised_issue_price": num("revised_issue_price")}
            if rec["quantity"] == 0:
                errs.append(("quantity", "quantity must not be zero"))
        else:
            side = (need("side") or "").lower()
            if side and side not in {s.value for s in Side}:
                errs.append(("side", f"{side!r} not one of {[s.value for s in Side]}"))
            inst = (row.get("instrument") or "security").lower()
            if inst not in {i.value for i in Instrument}:
                errs.append(("instrument", f"{inst!r} not one of {[i.value for i in Instrument]}"))
            rec |= {"trade_id": need("trade_id"), "portfolio": need("portfolio"), "cusip": cusip(),
                    "trade_date": day("trade_date", True), "side": side, "instrument": inst,
                    "quantity": num("quantity", True), "price": num("price", True),
                    "deep_in_the_money": flag("deep_in_the_money"),
                    "description": row.get("description"), "coupon": num("coupon", pct=True),
                    "maturity_date": day("maturity_date"), "state": row.get("state"),
                    "asset_class": row.get("asset_class")}
            if rec["quantity"] is not None and rec["quantity"] <= 0:
                errs.append(("quantity", "quantity must be positive (side gives the direction)"))
            if kind == "trade_history":
                rec |= {"realized_gain": num("realized_gain"), "holding_start": day("holding_start"),
                        "source_lot_id": row.get("source_lot_id")}
            else:
                m = (row.get("lot_method") or "").lower() or None
                if m and m not in METHODS:
                    errs.append(("lot_method", f"{m!r} not one of {list(METHODS)}"))
                lot_ids = [x.strip() for x in (row.get("lot_ids") or "").split(";") if x.strip()]
                rec |= {"lot_method": m, "lot_ids": lot_ids}
        for col, msg in errs:
            out.errors.append({"row": n, "column": col, "message": msg})
        if not errs:
            out.rows.append(rec)
    if not out.rows and not out.errors:
        out.errors.append({"row": 0, "column": None, "message": "no data rows"})
    keys = {"fund_map": ("portfolio",), "tax_lots": ("lot_id",), "trade_history": ("trade_id",),
            "proposed_trades": ("trade_id",), "tax_config": ("fund",)}.get(kind)
    if keys and out.ok:
        seen: dict[tuple, int] = {}
        for r in out.rows:
            k = tuple(r[x] for x in keys)
            if k in seen:
                out.errors.append({"row": r["row"], "column": keys[0], "message": f"duplicate of row {seen[k]}"})
            seen[k] = r["row"]
    return out


# ---------------------------------------------------------------- rows -> typed objects
def _d(s): return date.fromisoformat(s) if s else None


def to_lots(rows) -> list[TaxLot]:
    return [TaxLot(r["lot_id"], r["portfolio"], r["cusip"], _d(r["acquired"]), r["quantity"], r["adjusted_basis"],
                   r["acquisition_price"], _d(r.get("holding_start")), r.get("revised_issue_price")) for r in rows]


def to_trades(rows, proposed: bool) -> list[Trade]:
    return [Trade(r["trade_id"], r["portfolio"], r["cusip"], _d(r["trade_date"]), Side(r["side"]), r["quantity"],
                  r["price"], Instrument(r.get("instrument") or "security"), tuple(r.get("lot_ids") or ()),
                  r.get("lot_method"), bool(r.get("deep_in_the_money")), proposed, r.get("realized_gain"),
                  _d(r.get("holding_start")), r.get("source_lot_id")) for r in rows]


def to_fund_map(rows) -> dict[str, str]:
    return {r["portfolio"]: r["fund"] for r in rows}


def to_configs(rows) -> dict[str, TaxConfig]:
    out = {}
    for r in rows:
        kw = {k: r[k] for k in ("federal_ordinary_rate", "federal_lt_rate", "state_rate") if r.get(k) is not None}
        out[r["fund"]] = TaxConfig(r["fund"], r.get("state"), state_conforms_to_wash_sale=r["state_conforms_to_wash_sale"],
                                   **kw)
    return out


def to_groups(rows) -> dict[str, str]:
    return {r["cusip"]: r["group"] for r in rows}


def trade_securities(rows) -> dict[str, Security]:
    """Security facts supplied on trade rows (for CUSIPs not in the holdings universe)."""
    out = {}
    for r in rows:
        if r.get("description") or r.get("coupon") is not None or r.get("maturity_date"):
            out[r["cusip"]] = Security(r["cusip"], r.get("asset_class") or "muni", r.get("description") or "",
                                       r.get("coupon"), _d(r.get("maturity_date")), r.get("state"))
    return out


# ---------------------------------------------------------------- writers
def write(kind: str, rows: list[dict[str, Any]]) -> str:
    cols = {
        "fund_map": ["portfolio", "fund"],
        "tax_config": ["fund", "state", "federal_ordinary_rate", "federal_lt_rate", "state_rate",
                       "state_conforms_to_wash_sale"],
        "equivalence_groups": ["group", "cusip"],
        "tax_lots": ["portfolio", "cusip", "lot_id", "acquired", "quantity", "adjusted_basis", "acquisition_price",
                     "holding_start", "revised_issue_price"],
        "trade_history": ["trade_id", "portfolio", "cusip", "trade_date", "side", "instrument", "quantity", "price",
                          "realized_gain", "holding_start", "source_lot_id", "deep_in_the_money", "description",
                          "coupon", "maturity_date", "state", "asset_class"],
        "proposed_trades": ["trade_id", "portfolio", "cusip", "trade_date", "side", "instrument", "quantity", "price",
                            "lot_method", "lot_ids", "deep_in_the_money", "description", "coupon", "maturity_date",
                            "state", "asset_class"],
    }[kind]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow(["" if r.get(c) is None else (";".join(r[c]) if isinstance(r.get(c), list) else r[c]) for c in cols])
    return buf.getvalue()

"""Typed inputs and outputs for the tax module. Pure data; no I/O.

Quantities are face amounts (current face for MBS); prices are per 100 of face; money is in
currency units. Nothing here is tax advice: rates and the substantially-identical policy are
configuration to be confirmed by the fund's tax department.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"
    SELL_SHORT = "sell_short"
    BUY_TO_COVER = "buy_to_cover"


class Instrument(StrEnum):
    SECURITY = "security"
    CALL = "call"          # option to acquire the underlying
    PUT = "put"
    FORWARD = "forward"    # contract to acquire (e.g. a TBA purchase for agency MBS)


@dataclass(frozen=True)
class Security:
    """What the tax engine needs to know about a CUSIP (from holdings or the trade files)."""
    cusip: str
    asset_class: str = "muni"
    description: str = ""
    coupon: float | None = None           # annual decimal
    maturity_date: date | None = None
    state: str | None = None              # issuer state (munis)
    sector: str | None = None
    rating: str | None = None
    program: str | None = None            # MBS program, e.g. "FHLMC 45-day"
    price: float | None = None            # current market price per 100 (for unrealised P&L)

    @property
    def issuer(self) -> str:
        """CUSIP issuer number (first six characters)."""
        return self.cusip[:6]


@dataclass(frozen=True)
class TaxLot:
    lot_id: str
    portfolio: str
    cusip: str
    acquired: date                        # trade date of acquisition
    quantity: float                       # face; negative for an open short position
    adjusted_basis: float                 # total adjusted tax basis (premium amortised, OID accreted)
    acquisition_price: float              # per 100 face, as paid
    holding_start: date | None = None     # differs from `acquired` after a wash-sale tack-on
    revised_issue_price: float | None = None  # per 100; for market discount on OID bonds (None = 100)
    wash_adjustment: float = 0.0          # disallowed loss already added to basis

    @property
    def start(self) -> date:
        return self.holding_start or self.acquired

    def basis_per_unit(self) -> float:
        return self.adjusted_basis / self.quantity if self.quantity else 0.0


@dataclass(frozen=True)
class Trade:
    """An executed trade (history) or a proposed one."""
    trade_id: str
    portfolio: str
    cusip: str                            # the security, or the underlying for options/forwards
    trade_date: date
    side: Side
    quantity: float                       # face (positive)
    price: float                          # per 100 face (option premium per 100 face for options)
    instrument: Instrument = Instrument.SECURITY
    lot_ids: tuple[str, ...] = ()         # specific identification for sells / covers
    lot_method: str | None = None         # fifo | lifo | hifo | specific | tax_optimal
    deep_in_the_money: bool = False       # written puts
    proposed: bool = False
    realized_gain: float | None = None    # history sells/covers: realised gain (loss < 0) as booked
    holding_start: date | None = None     # history sells: holding-period start of the lots sold
    source_lot_id: str | None = None      # history buys: the open lot this purchase created, if known


@dataclass(frozen=True)
class TaxConfig:
    fund: str
    state: str | None = None              # fund's state for state-specific muni funds (None = national)
    federal_ordinary_rate: float = 0.37   # assumed rates for estimates only
    federal_lt_rate: float = 0.20
    state_rate: float = 0.0
    state_conforms_to_wash_sale: bool = True
    wash_window_days: int = 30


@dataclass
class Relief:
    """One lot (or part of one) disposed of by a sale or a short-cover."""
    lot_id: str
    acquired: date
    holding_start: date
    quantity: float
    basis: float
    proceeds: float
    gain: float                           # proceeds - basis (negative = loss)
    term: str                             # "short" | "long"
    ordinary_market_discount: float = 0.0 # part of a gain that is ordinary income (market discount)
    capital_gain: float = 0.0             # gain - ordinary part (or the loss)
    disallowed_loss: float = 0.0          # wash sale
    allowed_loss: float = 0.0
    notes: list[str] = field(default_factory=list)


@dataclass
class WashMatch:
    sale_trade_id: str
    lot_id: str
    replacement_ref: str                  # trade id or lot id of the acquisition
    replacement_date: date
    replacement_instrument: str
    replacement_proposed: bool
    quantity: float
    disallowed_loss: float
    basis_adjustment_to: str              # where the disallowed loss goes
    holding_period_from: date             # tacked holding period start for the replacement
    rule: str
    sale_date: date | None = None         # date of the loss sale this match disallows


@dataclass
class Warning_:
    trade_id: str
    kind: str                             # substantially_identical_possible | deep_itm_put | state | data
    message: str
    related: str | None = None


@dataclass
class TradeResult:
    trade: Trade
    taxpayer: str
    reliefs: list[Relief] = field(default_factory=list)
    matches: list[WashMatch] = field(default_factory=list)
    warnings: list[Warning_] = field(default_factory=list)
    realized_gain: float = 0.0
    disallowed_loss: float = 0.0
    allowed_loss: float = 0.0
    ordinary_income: float = 0.0
    earliest_clean_repurchase: date | None = None
    estimated_tax: float = 0.0
    lot_method_used: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def is_wash_sale(self) -> bool:
        return self.disallowed_loss > 0.005

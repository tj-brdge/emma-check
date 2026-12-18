"""Tax analysis of proposed trades: wash sales, lot selection, gain character, harvesting.

Pure functions; no database or network. Not tax advice - rates and the substantially-identical
policy are configuration for the fund's tax department to confirm.
"""
from termscheck.tax.identity import BLOCK, WARN, IdentityPolicy
from termscheck.tax.models import (Instrument, Relief, Security, Side, TaxConfig, TaxLot, Trade, TradeResult,
                                   WashMatch)
from termscheck.tax.wash import CheckReport, check_trades

__all__ = ["BLOCK", "WARN", "CheckReport", "IdentityPolicy", "Instrument", "Relief", "Security", "Side",
           "TaxConfig", "TaxLot", "Trade", "TradeResult", "WashMatch", "check_trades"]
from termscheck.tax.harvest import HarvestPlan, plan_harvest, suggest_replacements  # noqa: E402
from termscheck.tax.methods import compare_methods  # noqa: E402

__all__ += ["HarvestPlan", "compare_methods", "plan_harvest", "suggest_replacements"]

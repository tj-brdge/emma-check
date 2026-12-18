"""Is security B 'substantially identical' to security A?  (IRC section 1091 uses the term but does
not define it; it is a facts-and-circumstances judgment.)

Policy (configurable, to be confirmed by the fund's tax department):
- BLOCK: the same CUSIP, or both CUSIPs in the same tax-team equivalence group.
- WARN (reported, not blocked): likely look-alikes -
  * munis: same issuer (CUSIP issuer number), same coupon and same maturity date;
  * agency MBS: same agency program, same coupon and same maturity year.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from termscheck.tax.models import Security

BLOCK, WARN = "block", "warn"


@dataclass
class IdentityPolicy:
    groups: dict[str, str] = field(default_factory=dict)      # cusip -> equivalence group id
    warn_heuristics: bool = True

    def match(self, a: Security, b: Security) -> tuple[str | None, str]:
        if a.cusip == b.cusip:
            return BLOCK, "same CUSIP"
        ga, gb = self.groups.get(a.cusip), self.groups.get(b.cusip)
        if ga is not None and ga == gb:
            return BLOCK, f"tax-team equivalence group {ga}"
        if not self.warn_heuristics or a.asset_class != b.asset_class:
            return None, ""
        same_coupon = a.coupon is not None and b.coupon is not None and abs(a.coupon - b.coupon) < 1e-9
        if a.asset_class == "muni":
            if a.issuer == b.issuer and same_coupon and a.maturity_date and a.maturity_date == b.maturity_date:
                return WARN, (f"same issuer ({a.issuer}), coupon {a.coupon:.3%} and maturity "
                              f"{a.maturity_date.isoformat()}: possibly substantially identical")
        elif a.asset_class == "agency_mbs":
            if (a.program and a.program == b.program and same_coupon and a.maturity_date and b.maturity_date
                    and a.maturity_date.year == b.maturity_date.year):
                return WARN, (f"same program ({a.program}), coupon {a.coupon:.3%} and maturity year "
                              f"{a.maturity_date.year}: possibly substantially identical")
        return None, ""

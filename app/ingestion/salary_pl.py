"""Polish take-home ("na rękę") and gross estimates for PLN offers, 2026 rules.

Offers quote salaries in different terms -- employment contracts (umowa o pracę, UoP) usually
as monthly gross, B2B contracts as the monthly invoice amount without VAT -- so the raw
numbers are not comparable. This module turns a quoted range into two comparable ranges:

- `net`: estimated monthly take-home pay.
- `gross`: UoP monthly gross, or for B2B the monthly invoice amount without VAT.

Assumptions (deliberately simple, for ranking offers, not for payroll):

- Amounts are averaged over a full year at a constant monthly rate, so the second PIT
  bracket and the annual pension/disability contribution cap are spread evenly.
- UoP: employee social contributions 13.71% (pension 9.76% + disability 1.5%, capped at the
  2026 annual base of 282 600 PLN, + sickness 2.45%), health 9% of gross minus social,
  standard deductible costs 250 PLN/month, PIT 12%/32% with the 120 000 PLN threshold and the
  3 600 PLN tax-reducing amount, 4% solidarity levy above 1 000 000 PLN of income.
  No PPK, no 50% author's costs, no youth relief.
- B2B: lump-sum tax (ryczałt) 12% (IT services), full ZUS 2026 (1 926.76 PLN/month incl.
  voluntary sickness and the 2.45% Labour Fund), health contribution by annual revenue tier
  (498.35 / 830.58 / 1 495.04 PLN per month for <= 60k / <= 300k / > 300k PLN), social
  contributions and half of the health contribution deducted from the taxed revenue.
- A quoted amount below `_HOURLY_MAX` PLN is assumed to be an hourly rate and multiplied by
  `HOURS_PER_MONTH`.

Every constant is for 2026 and must be updated together once a year.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

ContractKind = Literal["uop", "b2b"]

# --- 2026 parameters -------------------------------------------------------------------
UOP_PENSION_DISABILITY_RATE = 0.0976 + 0.015
UOP_SICKNESS_RATE = 0.0245
PENSION_ANNUAL_CAP = 282_600.0
HEALTH_RATE = 0.09
UOP_ANNUAL_DEDUCTIBLE_COSTS = 250.0 * 12
PIT_THRESHOLD = 120_000.0
PIT_LOW_RATE = 0.12
PIT_HIGH_RATE = 0.32
PIT_REDUCING_AMOUNT = 3_600.0
SOLIDARITY_THRESHOLD = 1_000_000.0
SOLIDARITY_RATE = 0.04

# Full ZUS for the self-employed: pension, disability, sickness, accident (deductible) + FP.
B2B_SOCIAL_DEDUCTIBLE_MONTHLY = 1_103.27 + 452.16 + 138.47 + 94.39
B2B_LABOUR_FUND_MONTHLY = 138.47
B2B_HEALTH_TIERS: tuple[tuple[float, float], ...] = (
    (60_000.0, 498.35),
    (300_000.0, 830.58),
    (float("inf"), 1_495.04),
)
B2B_RYCZALT_RATE = 0.12
VAT_RATE = 0.23

HOURS_PER_MONTH = 168
_HOURLY_MAX = 1_000


def uop_net_from_gross(gross_monthly: float) -> float:
    annual = gross_monthly * 12
    social = min(annual, PENSION_ANNUAL_CAP) * UOP_PENSION_DISABILITY_RATE + annual * (
        UOP_SICKNESS_RATE
    )
    health = HEALTH_RATE * (annual - social)
    taxable = max(0.0, annual - social - UOP_ANNUAL_DEDUCTIBLE_COSTS)
    if taxable <= PIT_THRESHOLD:
        tax = max(0.0, taxable * PIT_LOW_RATE - PIT_REDUCING_AMOUNT)
    else:
        tax = PIT_THRESHOLD * PIT_LOW_RATE - PIT_REDUCING_AMOUNT
        tax += (taxable - PIT_THRESHOLD) * PIT_HIGH_RATE
    if taxable > SOLIDARITY_THRESHOLD:
        tax += (taxable - SOLIDARITY_THRESHOLD) * SOLIDARITY_RATE
    return (annual - social - health - tax) / 12


def b2b_net_from_invoice(invoice_monthly: float) -> float:
    revenue = invoice_monthly * 12
    health = next(amount for limit, amount in B2B_HEALTH_TIERS if revenue <= limit) * 12
    social = B2B_SOCIAL_DEDUCTIBLE_MONTHLY * 12
    taxed = max(0.0, revenue - social - 0.5 * health)
    tax = taxed * B2B_RYCZALT_RATE
    return (revenue - social - B2B_LABOUR_FUND_MONTHLY * 12 - health - tax) / 12


def _invert(forward: Callable[[float], float], target_net: float) -> float:
    """Bisection: the input whose (increasing) `forward` value equals `target_net`."""
    low, high = 0.0, max(1_000.0, target_net * 4)
    for _ in range(80):
        mid = (low + high) / 2
        if forward(mid) < target_net:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def uop_gross_from_net(net_monthly: float) -> float:
    return _invert(uop_net_from_gross, net_monthly)


def contract_kind(contract_type: str | None) -> ContractKind | None:
    """UoP or B2B from the free-text contract type each source reports; None if unclear
    (mandate contracts, "full time", unknown)."""
    if not contract_type:
        return None
    label = contract_type.strip().lower()
    if "b2b" in label or "kontrakt" in label:
        return "b2b"
    if any(term in label for term in ("permanent", "umowa o prac", "uop", "employment")):
        return "uop"
    return None


def _children(node: Any) -> list[Any]:
    if isinstance(node, dict):
        return list(node.values())
    return list(node) if isinstance(node, list) else []


def _gross_indicator(node: Any) -> bool | None:
    """First explicit gross/net marker at or below `node`."""
    if isinstance(node, dict):
        if isinstance(node.get("gross"), bool):
            return bool(node["gross"])
        kind = node.get("salaryKind")
        if isinstance(kind, dict) and kind.get("code") in ("gross", "net"):
            return kind.get("code") == "gross"
    for child in _children(node):
        found = _gross_indicator(child)
        if found is not None:
            return found
    return None


def _labels(node: Any) -> set[str]:
    if not isinstance(node, dict):
        return set()
    return {value.strip().lower() for value in node.values() if isinstance(value, str)}


def amount_is_gross(raw_payload: Any, contract_type: str | None) -> bool | None:
    """Whether the source says the quoted amount is gross, read from the raw payload block
    that belongs to the offer's contract type (JustJoin.it: `{"type": "b2b", "gross": false}`,
    Pracuj.pl: `{"pracujPlName": "umowa o pracę", ... "salaryKind": {"code": "gross"}}`)."""
    if not contract_type:
        return None
    wanted = contract_type.strip().lower()
    pending: list[Any] = [raw_payload]
    while pending:
        node = pending.pop(0)
        if wanted in _labels(node):
            found = _gross_indicator(node)
            if found is not None:
                return found
        pending.extend(_children(node))
    return None


@dataclass(frozen=True)
class SalaryEstimate:
    net_min: int | None = None
    net_max: int | None = None
    gross_min: int | None = None
    gross_max: int | None = None


def _monthly(amount: int | None) -> float | None:
    if amount is None or amount <= 0:
        return None
    return float(amount * HOURS_PER_MONTH if amount < _HOURLY_MAX else amount)


def _round(value: float | None) -> int | None:
    return None if value is None else int(round(value))


def estimate(
    *,
    salary_min: int | None,
    salary_max: int | None,
    currency: str | None,
    contract_type: str | None,
    raw_payload: Any,
) -> SalaryEstimate:
    """Net and gross ranges for one offer; all None when it can't be estimated (non-PLN,
    no amounts, unknown contract type)."""
    kind = contract_kind(contract_type)
    if (currency or "PLN").upper() != "PLN" or kind is None:
        return SalaryEstimate()
    low, high = _monthly(salary_min), _monthly(salary_max)
    if low is None and high is None:
        return SalaryEstimate()

    is_gross = amount_is_gross(raw_payload, contract_type)

    def convert(amount: float | None) -> tuple[float | None, float | None]:
        if amount is None:
            return None, None
        if kind == "uop":
            if is_gross is False:
                return amount, uop_gross_from_net(amount)
            return uop_net_from_gross(amount), amount
        # B2B: "gross" here means an invoice amount that already includes VAT.
        invoice = amount / (1 + VAT_RATE) if is_gross is True else amount
        return b2b_net_from_invoice(invoice), invoice

    net_low, gross_low = convert(low)
    net_high, gross_high = convert(high)
    return SalaryEstimate(
        net_min=_round(net_low),
        net_max=_round(net_high),
        gross_min=_round(gross_low),
        gross_max=_round(gross_high),
    )

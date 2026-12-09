"""Money evidence: what billing really charged, and whether two charges are one bill twice.

Pure functions over the rows the billing service returned. No model, no I/O, no state. The rule
for a duplicate is written here in one place so the answer to "why did the agent ask for a refund"
is a sentence, not a guess: two successful charges, same amount, same currency, either for the same
billing period or charged within a few days of each other. The refund amount is the amount of one
of those two charges, never a number the customer or the model supplied.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

#: Two charges this many days apart can be the same bill paid twice.
DUPLICATE_WINDOW_DAYS = 3

#: Only a charge that went through can be refunded. A refunded one cannot be charged twice.
SUCCEEDED = "succeeded"


def _day(value: Any) -> date | None:
    """The date part of ``charged_at`` ("2026-11-03" or "2026-11-03T10:00:00+02:00")."""
    text = str(value or "")[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _amount(charge: Mapping[str, Any]) -> float:
    try:
        return round(float(charge.get("amount") or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def is_refundable(charge: Mapping[str, Any]) -> bool:
    """A charge we may give back: it went through and is for real money."""
    return str(charge.get("status") or "").lower() == SUCCEEDED and _amount(charge) > 0


def same_bill_twice(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """True when these two charges look like the same bill charged twice."""
    if not (is_refundable(first) and is_refundable(second)):
        return False
    if str(first.get("currency") or "") != str(second.get("currency") or ""):
        return False
    if _amount(first) != _amount(second):
        return False
    period = str(first.get("period") or "")
    if period and period == str(second.get("period") or ""):
        return True
    first_day, second_day = _day(first.get("charged_at")), _day(second.get("charged_at"))
    if first_day is None or second_day is None:
        return False
    return abs((first_day - second_day).days) <= DUPLICATE_WINDOW_DAYS


def duplicate_charge(charges: Iterable[Mapping[str, Any]] | None) -> dict[str, Any] | None:
    """The newest pair of charges that are one bill charged twice, or ``None``.

    Returns the two charge ids, the amount to give back (one charge, not the sum) and the billing
    period, so the refund request can cite the records it came from.
    """
    rows = sorted(
        (charge for charge in (charges or []) if is_refundable(charge)),
        key=lambda charge: str(charge.get("charged_at") or ""),
        reverse=True,
    )
    for index, first in enumerate(rows):
        for second in rows[index + 1 :]:
            if same_bill_twice(first, second):
                return {
                    "charge_ids": [
                        str(first.get("charge_id") or ""),
                        str(second.get("charge_id") or ""),
                    ],
                    "amount": _amount(first),
                    "currency": str(first.get("currency") or ""),
                    "period": str(first.get("period") or ""),
                    "description": str(first.get("description") or ""),
                }
    return None


def duplicate_reason(duplicate: Mapping[str, Any]) -> str:
    """The sentence stored with the refund request: which two charges, for how much."""
    first, second = duplicate["charge_ids"]
    return (
        f"Duplicate charge: {first} and {second} for {duplicate['period']} "
        f"({duplicate['currency']} {duplicate['amount']:.2f})"
    )

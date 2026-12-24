"""What a plan is called, in both directions.

A subscription stores a ``Plan`` tier (``pro``); the catalogue stores tariffs with SKUs
(``plan-mobile-plus``). They are the same thing said twice, so the mapping lives here once and both
lookups read it. Prices are never written in this file: they come from the products table.
"""

from __future__ import annotations

from collections.abc import Iterable

from app.models.entities import Product
from app.schemas.common import Plan


class UnknownPlanError(ValueError):
    """The name given is neither a tier nor a tariff in the catalogue."""


#: Tariffs whose own name does not say their tier. ``plan-<tier>`` needs no entry here.
SKU_TIERS: dict[str, Plan] = {
    "plan-mobile-start": Plan.FREE,
    "plan-mobile-plus": Plan.PRO,
    "plan-mobile-max": Plan.PRO,
    "plan-fiber-50": Plan.PRO,
    "plan-fiber-100": Plan.BUSINESS,
    "plan-fiber-200": Plan.ENTERPRISE,
    "plan-business-pro": Plan.ENTERPRISE,
}

#: What a bare tier means when nobody named a tariff: the smallest tariff of that tier.
DEFAULT_SKU: dict[Plan, str] = {
    Plan.FREE: "plan-mobile-start",
    Plan.PRO: "plan-mobile-plus",
    Plan.BUSINESS: "plan-fiber-100",
    Plan.ENTERPRISE: "plan-fiber-200",
}


def tier_of_sku(sku: str) -> Plan | None:
    """The tier a tariff belongs to, or ``None`` when the sku is not a plan."""
    name = (sku or "").strip().lower()
    if name in SKU_TIERS:
        return SKU_TIERS[name]
    if name.startswith("plan-"):
        try:
            return Plan(name[len("plan-") :])
        except ValueError:
            return None
    return None


def entry_plan(products: Iterable[Product]) -> tuple[Plan, Product] | None:
    """The tariff a brand-new account starts on: the cheapest plan the catalogue sells.

    ``None`` when the catalogue has no plan tariffs at all, which is a data problem, not a reason
    to invent a plan.
    """
    plans = [
        (tier, product)
        for product in products
        if product.kind == "plan"
        for tier in (tier_of_sku(product.sku),)
        if tier is not None
    ]
    if not plans:
        return None
    tier, product = min(plans, key=lambda item: (float(item[1].monthly_price), item[1].sku))
    return tier, product


def _accepted(catalogue: dict[str, Product]) -> str:
    tiers = ", ".join(plan.value for plan in Plan)
    skus = ", ".join(sorted(catalogue)) or "no tariffs in the catalogue"
    return f"tiers: {tiers}; tariffs: {skus}"


def resolve_plan(value: str, products: Iterable[Product]) -> tuple[Plan, Product]:
    """The tier and the catalogue row for the name a customer used: a tier or a tariff."""
    catalogue = {p.sku: p for p in products if p.kind == "plan"}
    wanted = (value or "").strip().lower()
    if not wanted:
        raise UnknownPlanError(f"no plan given. Accepted {_accepted(catalogue)}")
    if wanted in catalogue:
        tier = tier_of_sku(wanted)
        if tier is None:
            raise UnknownPlanError(f"{wanted!r} is not a plan tariff. Accepted {_accepted(catalogue)}")
        return tier, catalogue[wanted]

    try:
        tier = Plan(wanted)
    except ValueError:
        raise UnknownPlanError(f"unknown plan {wanted!r}. Accepted {_accepted(catalogue)}") from None

    for sku in (f"plan-{tier.value}", DEFAULT_SKU.get(tier, "")):
        if sku and sku in catalogue:
            return tier, catalogue[sku]
    for sku, product in sorted(catalogue.items()):
        if tier_of_sku(sku) is tier:
            return tier, product
    raise UnknownPlanError(f"no tariff for {tier.value}. Accepted {_accepted(catalogue)}")

"""The NileTel demo dataset (``sample_data_niletel/``) loads and respects the schema's enums.

The directory is a drop-in SAMPLE_DATA_DIR: telecom content (Arabic tickets, Egyptian customers,
fiber/mobile products) with the few columns the database constrains (plan, article category)
mapped onto the repo's existing enums, documented in docs/NILETEL_DEMO.md.
"""

from pathlib import Path

from app.schemas.common import Category, Plan
from app.services.seed_service import build_seed_records

ROOT = Path(__file__).resolve().parents[2]
NILETEL = ROOT / "sample_data_niletel"


def test_niletel_records_build():
    records = build_seed_records(NILETEL)
    assert len(records["customers"]) == 100
    assert len(records["tickets"]) == 120
    assert len(records["support_articles"]) == 28
    assert len(records["subscriptions"]) == 100
    assert len(records["workspaces"]) == 15
    assert len(records["incidents"]) == 6
    assert len(records["products"]) == 10


def test_niletel_values_fit_the_schema_enums():
    records = build_seed_records(NILETEL)
    plans = {p.value for p in Plan}
    assert {c["plan"] for c in records["customers"]} <= plans
    assert {s["plan"] for s in records["subscriptions"]} <= plans
    categories = {c.value for c in Category}
    assert {a["category"] for a in records["support_articles"]} <= categories


def test_niletel_content_is_telecom_and_arabic():
    records = build_seed_records(NILETEL)
    assert all(t["number"].startswith("NT-") for t in records["tickets"])
    assert any("إنترنت" in t["body"] or "النت" in t["body"] for t in records["tickets"])
    assert any("NileTel" in p["name"] for p in records["products"])

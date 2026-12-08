"""The offline playbook must not describe another product's features (the reply-quality eval).

With no model the diagnosis steps come from ``PLAYBOOKS``, so a step written for the original
cloud-storage product ("Check the file recovery and version history options", "Compare seats
purchased with seats in use") went straight into a telecom ticket and read as invented. The
deployment's own knowledge base supplies the specifics; the playbook stays product-neutral.
"""

import pytest
from app.schemas.common import Category
from app.schemas.workflow import CustomerContext

from agents.specialists.troubleshooting import PLAYBOOKS, TroubleshootingAgent

#: Words that name a feature of one particular product, not something any support agent can do.
OTHER_PRODUCT_TERMS = [
    "seat",
    "file version",
    "file recovery",
    "version history",
    "workspace",
    "sso",
    "static ip",
    "clouddesk",
]


@pytest.mark.parametrize("category", list(Category))
def test_no_playbook_step_names_another_product(category):
    causes, steps = PLAYBOOKS[category]
    text = " ".join([*causes, *steps]).lower()
    found = [term for term in OTHER_PRODUCT_TERMS if term in text]
    assert not found, f"{category.value} playbook still names {found}: {steps}"


@pytest.mark.parametrize("category", list(Category))
def test_every_category_has_a_usable_playbook(category):
    causes, steps = PLAYBOOKS[category]
    assert len(causes) >= 1 and len(steps) >= 2, f"{category.value} playbook is too thin"


async def test_the_offline_diagnosis_for_a_telecom_ticket_has_no_other_product_words():
    """End to end of the fallback: an unknown telecom ticket, no model, no evidence."""
    result = await TroubleshootingAgent().run(
        "النت بيفصل كل شوية",
        "النت بيقطع كل شوية والراوتر بيسخن.",
        Category.OTHER,
        CustomerContext(customer={"id": "cus-1", "name": "Amin", "plan": "pro"}),
    )
    text = " ".join([*result.output.probable_causes, *result.output.steps]).lower()
    assert not [term for term in OTHER_PRODUCT_TERMS if term in text]
    assert result.output.steps, "the offline fallback must still give the agent something to do"

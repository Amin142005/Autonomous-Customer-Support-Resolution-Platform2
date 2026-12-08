"""The diagnosis reads the article section, not just its title (FR-12, FR-13).

Only the titles used to reach the model, so the steps came from a title plus a playbook, and an
Arabic article title produced Arabic steps for an English ticket (CD-3121, CD-3123). The retrieved
text was already in the state; these tests pin that it reaches the prompt and that the retriever no
longer cuts a section down to a 240-character teaser.
"""

from types import SimpleNamespace

from app.schemas.common import Category
from app.schemas.workflow import CustomerContext, Diagnosis, EvidenceItem

from agents.prompts import DIAGNOSIS_PROMPT
from agents.specialists import troubleshooting as troubleshooting_module
from agents.specialists.troubleshooting import TroubleshootingAgent
from rag.chunking import Chunk
from rag.retriever import _snippet

SECTION = (
    "Intermittent drops are usually a line fault, a loose splitter, or router overheating. "
    "Check the router's uptime counter, move it away from heat, and try a different power socket. "
    "If drops continue, a technician visit is needed to test the line."
)
TITLE = "Intermittent connection drops"
SOURCE = "kb://intermittent-drops#what-to-tell-the-customer"
EVIDENCE = [
    EvidenceItem(
        id="chunk-1",
        title=TITLE,
        source=SOURCE,
        snippet=SECTION,
        score=0.03,
        url="/knowledge/intermittent-drops",
        article_id="intermittent-drops",
    )
]
CONTEXT = CustomerContext(customer={"id": "cus-1", "name": "Amin Sherif", "plan": "pro"})


async def _diagnose(monkeypatch, seen: dict, evidence):
    async def fake_call(*args, **kwargs):
        seen["prompt"] = kwargs.get("user", "")
        return SimpleNamespace(
            output=Diagnosis(probable_causes=["Line fault"], steps=["Restart the router"]),
            usage=None,
            duration_ms=0,
        )

    monkeypatch.setattr(troubleshooting_module, "call_structured", fake_call)
    return (
        await TroubleshootingAgent().run(
            "Internet keeps dropping",
            "My connection drops every few minutes.",
            Category.OTHER,
            CONTEXT,
            evidence,
        )
    ).output


async def test_the_article_text_reaches_the_diagnosis(monkeypatch):
    seen: dict = {}
    await _diagnose(monkeypatch, seen, EVIDENCE)
    prompt = seen["prompt"]
    assert SECTION in prompt, "the section text must be in the prompt, not only the title"
    assert TITLE in prompt and SOURCE in prompt, "the model is told which section it is reading"
    assert prompt.index(SECTION) > prompt.index(TITLE)


async def test_no_evidence_is_stated_rather_than_left_empty(monkeypatch):
    seen: dict = {}
    await _diagnose(monkeypatch, seen, [])
    assert "Knowledge base excerpts: none." in seen["prompt"]


def test_a_section_is_no_longer_cut_to_a_teaser():
    chunk = Chunk(
        id="chunk-1",
        article_id="intermittent-drops",
        slug="intermittent-drops",
        title=TITLE,
        category="other",
        heading="What to tell the customer",
        content=SECTION,
        ordinal=1,
    )
    snippet = _snippet(chunk)
    assert len(snippet) > 240, "the old 240-character cap is what hid the article from the model"
    assert snippet.endswith("test the line.")


def test_the_prompt_asks_for_the_text_not_the_titles():
    assert "not on the article titles" in DIAGNOSIS_PROMPT

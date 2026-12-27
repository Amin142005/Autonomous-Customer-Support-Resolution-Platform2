"""How much knowledge reaches the model, and which passage it may take steps from.

CD-3132, live: "How much is extra data?" came back with the right price and then a payment
walkthrough. The price was in the article and in the product list; the walkthrough was not in
either - it was lifted from a third article that had nothing to do with the question. The chunker
was not at fault: the knowledge base splits on headings and every section is one chunk.

Three doors are shut here:

* the reply prompt reads two passages, not three, so one unrelated article cannot ride along
  (the diagnosis and the citations keep three: at two, two demo tickets lose their steps);
* the best-matching passage is labelled in both prompts, and steps may come only from it;
* a question that asks what something costs gets the answer and no steps list.
"""

from app.schemas.common import Category, Severity
from app.schemas.workflow import (
    Classification,
    CustomerContext,
    Diagnosis,
    EvidenceItem,
    ReplyDraft,
    TokenUsage,
)
from app.tools import ToolResult

from agents import rules
from agents.specialists import base as base_module
from agents.specialists import resolution as resolution_module
from agents.specialists.knowledge import TOP_K_EVIDENCE, KnowledgeAgent
from agents.specialists.resolution import wants_steps
from agents.specialists.troubleshooting import _excerpts

QUESTION = "How much is extra data?"
QUESTION_AR = "كام جيجا الإضافة؟"
FAULT = "النت قاطع من الصبح، الجيجا بكام؟"

EVIDENCE = [
    EvidenceItem(
        id="ev-1",
        title="Mobile data top-up and rollover",
        source="kb://mobile-data-topup-and-rollover#policy",
        snippet="Data add-ons activate instantly and expire with the main bundle.",
        score=0.9,
        url="",
        article_id="mobile-data-topup-and-rollover",
    ),
    EvidenceItem(
        id="ev-2",
        title="How to read your bill",
        source="kb://how-to-read-your-bill#what-to-tell-the-customer",
        snippet="Walk them through the sections. Most confusion comes from prorated charges.",
        score=0.4,
        url="",
        article_id="how-to-read-your-bill",
    ),
]


# ---------------------------------------------------------------------------------------------
# (a) the reply reads two passages, not three
# ---------------------------------------------------------------------------------------------


def test_the_pipeline_still_retrieves_three_articles():
    """Recall and the citation/grounding bars are measured at three; two lost two demo tickets."""
    assert TOP_K_EVIDENCE == 3
    # The reply's passage count is a safety cap now, not the rule (see the article-expansion tests).
    assert base_module.MAX_REPLY_PASSAGES == 6


async def test_the_knowledge_agent_requests_the_configured_number(monkeypatch):
    captured: dict = {}

    async def fake_run_tool(registry, name, args, calls, *, approved=False):
        captured["args"] = dict(args)
        return ToolResult(tool=name, ok=True, status="ok", executed=True, data={"evidence": []})

    monkeypatch.setattr("agents.specialists.knowledge.run_tool", fake_run_tool)
    await KnowledgeAgent().run(subject=QUESTION, body=QUESTION, category="other")

    assert captured["args"]["top_k"] == TOP_K_EVIDENCE


def test_a_reply_without_steps_reads_one_passage():
    third = EvidenceItem(
        id="ev-3",
        title="Fair usage policy",
        source="kb://fair-usage-policy#policy",
        snippet="After the quota ends, speed drops to 2 Mbps until renewal.",
        score=0.2,
        url="",
        article_id="fair-usage-policy",
    )
    items = [item.model_dump() for item in [*EVIDENCE, third]]

    price_lines = base_module.excerpt_facts(items, mark_best=True, limit=1)
    default_lines = base_module.excerpt_facts(items)

    assert len(price_lines) == 1
    assert "best match" in price_lines[0]
    # The diagnosis path keeps all three.
    assert len(default_lines) == 3


def test_a_reply_with_steps_reads_its_best_article_only():
    """The steps live in a section of their own, so the best article travels whole."""
    third = EvidenceItem(
        id="ev-3",
        title="Fair usage policy",
        source="kb://fair-usage-policy#policy",
        snippet="After the quota ends, speed drops to 2 Mbps until renewal.",
        score=0.2,
        url="",
        article_id="fair-usage-policy",
    )
    sibling = EvidenceItem(
        id="ev-1b",
        title="Mobile data top-up and rollover",
        source="kb://mobile-data-topup-and-rollover#verification",
        snippet="Check the bundle status before advising.",
        score=0.9,
        url="",
        article_id="mobile-data-topup-and-rollover",
    )
    items = [item.model_dump() for item in [EVIDENCE[0], sibling, *EVIDENCE[1:], third]]

    lines = base_module.excerpt_facts(
        items, mark_best=True, same_article=True, limit=base_module.MAX_REPLY_PASSAGES
    )

    assert len(lines) == 2
    assert "Check the bundle status" in lines[1]
    assert all("How to read your bill" not in line for line in lines)
    assert all("Fair usage policy" not in line for line in lines)


# ---------------------------------------------------------------------------------------------
# (b) the best match is labelled
# ---------------------------------------------------------------------------------------------


def test_the_diagnosis_prompt_marks_the_best_section_only():
    text = _excerpts(EVIDENCE)

    assert "best match" in text
    # Marked once, on the first (best-ranked) section.
    assert text.count("best match") == 1
    assert text.index("best match") < text.index("How to read your bill")


def test_no_evidence_is_still_one_line():
    assert _excerpts([]) == "Knowledge base excerpts: none."
    assert "best match" not in _excerpts([])


def test_the_reply_passages_mark_the_best_match_only_when_asked():
    items = [item.model_dump() for item in EVIDENCE]

    marked = base_module.excerpt_facts(items, mark_best=True)
    plain = base_module.excerpt_facts(items)

    assert marked[0].startswith("- (best match) Mobile data top-up and rollover:")
    assert "best match" not in marked[1]
    # The follow-up path (0043) keeps the plain wording it had.
    assert all("best match" not in line for line in plain)


def test_the_prompts_keep_steps_to_the_best_match():
    from agents.prompts import DIAGNOSIS_PROMPT, REPLY_PROMPT

    assert "marked as the best" in REPLY_PROMPT
    assert "never add a step of its own" in REPLY_PROMPT
    assert "gets no numbered steps at all" in REPLY_PROMPT
    assert "marked as the best match" in DIAGNOSIS_PROMPT


# ---------------------------------------------------------------------------------------------
# (b) a price/fact question gets no steps list
# ---------------------------------------------------------------------------------------------


def test_a_price_question_is_recognised_in_both_languages():
    assert rules.asks_for_a_price(QUESTION)
    assert rules.asks_for_a_price(QUESTION_AR)
    assert rules.asks_for_a_price("what's the price of the 10 GB add-on?")
    assert rules.asks_for_a_price("الجيجا بكام؟")
    # A fault report is not a price question, even when money is in it.
    assert not rules.asks_for_a_price("النت قاطع من الصبح")
    # A word that only looks like "كام": "الكاميرات" is cameras, not "how much".
    assert not rules.asks_for_a_price("الكاميرات مش شغالة عندي")
    assert rules.asks_for_a_price("السعر كام؟")
    # Neither is a disputed charge: the noun alone is not a price question (CD-1011).
    assert not rules.asks_for_a_price("Unauthorized charge - we are disputing it with our bank")
    # A duration is asked the same way and answered by the steps, so it keeps them (0052).
    assert not rules.asks_for_a_price("نقل الرقم من شركة تانية بياخد وقت قد ايه؟")
    assert not rules.asks_for_a_price("when does my bill get issued?")


def test_a_price_question_gets_no_steps_in_any_category():
    # The live ticket: billing, phrased as a question, answered with a walkthrough.
    assert not wants_steps(Category.BILLING, QUESTION)
    assert not wants_steps(Category.OTHER, QUESTION)
    assert not wants_steps(Category.BILLING, QUESTION_AR)
    # No question mark needed: "عايز أعرف سعر الباقة" is a price question too.
    assert not wants_steps(Category.BILLING, "عايز أعرف سعر الباقة")
    assert not wants_steps(Category.OTHER, "how much is the 10 GB add-on")
    # The porting ticket of 0052 is a duration question: its steps are the answer, so they stay.
    assert wants_steps(Category.ACCOUNT, "نقل الرقم من شركة تانية بياخد وقت قد ايه؟")
    # A fault keeps its steps, and a fault that also asks for a number is still a fault.
    assert wants_steps(Category.BILLING, FAULT)
    assert wants_steps(Category.OTHER, FAULT)
    # A category that reports something and asks nothing keeps its steps.
    assert wants_steps(Category.BILLING, "الفاتورة اتخصمت مرتين")
    # A disputed charge keeps them too: it is a dispute, not a question about a price.
    assert wants_steps(Category.BILLING, "Unauthorized charge - we are disputing it with our bank")


async def test_a_price_question_is_handed_no_steps(monkeypatch):
    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResultFor(
            ReplyDraft(summary="s", customer_reply="It is 60 EGP for 10 GB.", internal_notes="n")
        )

    monkeypatch.setattr(resolution_module, "call_structured", fake_call)
    await resolution_module.ResolutionAgent().run(
        ticket_id="ticket-1",
        subject=QUESTION,
        body=QUESTION,
        classification=Classification(category=Category.BILLING, summary="extra data price"),
        severity=Severity.MEDIUM,
        context=CustomerContext(
            customer={"id": "cus-1", "name": "Amin Sherif", "email": "amin@example.com"}
        ),
        diagnosis=Diagnosis(
            probable_causes=["The customer asks for a price"],
            steps=["Check the add-on price"],
            customer_steps=["افصل الراوتر ٣٠ ثانية وشغله تاني"],
        ),
        evidence=[
            *EVIDENCE,
            EvidenceItem(
                id="ev-3",
                title="Fair usage policy",
                source="kb://fair-usage-policy#policy",
                snippet="After the quota ends, speed drops to 2 Mbps until renewal.",
                score=0.2,
                url="",
                article_id="fair-usage-policy",
            ),
        ],
        newest_customer_text=QUESTION,
    )

    assert "Steps:" not in captured["user"]
    assert "best match" in captured["user"]
    # The third passage never reaches the reply prompt.
    assert "Fair usage policy" not in captured["user"]


def StructuredResultFor(draft: ReplyDraft):
    """The envelope ``call_structured`` returns, without a real model."""
    from app.core.llm import StructuredResult

    return StructuredResult(draft, TokenUsage(), 0)

"""Escalation on a condition the article states, not only on a keyword family.

Live ticket: "السرعة بالكابل أقل من 70% من الباقة". The article says that is a line fault, not
coverage, and that the network team takes it. The system answered with Wi-Fi tips and never
escalated: escalation only read keyword families (money, security, complaints), so a condition
written in the article was invisible to it.

The mechanism is the data: every article's "### امتى بتتصل بالدعم" section is that article's
escalation policy, and it is passed to the decision as its own input. A condition added to an
article therefore escalates with no code change. The rule in agents/rules.py is the safety net for
a model that says nothing at all, not the mechanism.
"""

import pathlib

from app.core.llm import StructuredResult
from app.schemas.common import Severity
from app.schemas.workflow import EscalationDecision, EvidenceItem, TokenUsage

from agents import rules
from agents.specialists import escalation as escalation_module
from agents.specialists.escalation import EscalationAgent, escalation_policy, team_id
from rag.chunking import chunk_article
from rag.ingest import ingest_articles
from rag.retriever import retrieve
from rag.vector_store import InMemoryVectorStore

ROOT = pathlib.Path(__file__).resolve().parents[2]
KB = ROOT / "sample_data_niletel" / "knowledge_base"
QUESTION = "السرعة بالكابل أقل من 70% من الباقة"
SLUG = "problem-weak-wifi-in-far-room"


def _policy_evidence(snippet: str, heading: str = "إمتى يتصعّد لموظف") -> list[EvidenceItem]:
    return [
        EvidenceItem(
            id="ev-1",
            title="الواي فاي ضعيف في أوضة تانية",
            source="kb://problem-weak-wifi-in-far-room#arabic",
            snippet=snippet,
            score=0.9,
            url="",
            article_id=SLUG,
            heading=heading,
        )
    ]


REAL_POLICY = (
    "- السرعة بالكابل أقل من 70% من الباقة: ده عطل خط مش تغطية، وفريق الشبكة بياخده.\n"
    "- الخط سليم والمشكلة في الأوضة البعيدة بس: تغطية، والراوتر محتاج Mesh."
)


# ---------------------------------------------------------------------------------------------
# The policy comes from the article
# ---------------------------------------------------------------------------------------------


def test_the_policy_is_the_articles_own_section():
    assert escalation_policy(_policy_evidence(REAL_POLICY)) == REAL_POLICY
    # English articles use their own heading.
    english = _policy_evidence("- cabled speed under 70%: line fault", "When to escalate")
    assert escalation_policy(english) == "- cabled speed under 70%: line fault"
    # A section that is not the escalation policy is not passed as one.
    other = _policy_evidence("كابل الشبكة بيوصل بالراوتر", "خطوات الحل بالترتيب")
    assert escalation_policy(other) == ""


def test_the_shipped_article_carries_its_policy_section():
    """The real chunker really produces a section with that heading, so this is not a fiction."""
    body = (KB / f"{SLUG}.md").read_text(encoding="utf-8").split("---", 2)[2]
    chunks = chunk_article(
        {"id": SLUG, "slug": SLUG, "title": "الواي فاي", "category": "other", "body": body}
    )
    headings = [chunk.heading for chunk in chunks]
    assert any("تصعّد" in heading or "بتتصل بالدعم" in heading for heading in headings), headings
    policy_chunk = next(
        chunk for chunk in chunks if "تصعّد" in chunk.heading or "بتتصل بالدعم" in chunk.heading
    )
    assert "70" in policy_chunk.content


# ---------------------------------------------------------------------------------------------
# The decision: data first, rule second
# ---------------------------------------------------------------------------------------------


async def test_his_sentence_escalates_to_the_network_team(monkeypatch):
    """(a) The exact sentence, with a model that reads the policy and names the team."""

    async def fake_call(schema, *, system, user, offline, agent):
        assert "فريق الشبكة" in user, "the policy never reached the decision"
        return StructuredResult(
            EscalationDecision(
                escalation_required=True,
                team="فريق الشبكة",
                reason="السرعة بالكابل أقل من 70% من الباقة: عطل خط مش تغطية",
                confidence=0.8,
            ),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(escalation_module, "call_structured", fake_call)
    result = await EscalationAgent().run(
        "بطء", QUESTION, "fiber-50", Severity.MEDIUM, evidence=_policy_evidence(REAL_POLICY)
    )

    assert result.output.escalation_required is True
    assert result.output.team == "network_team"


async def test_a_new_condition_escalates_with_no_code_change(monkeypatch):
    """(b) A condition that exists nowhere in the code, only in the article."""

    invented = "- لو العميل عنده 3 راوترات في نفس البيت، حوّل الحالة لفريق التركيبات."

    async def fake_call(schema, *, system, user, offline, agent):
        assert "فريق التركيبات" in user
        return StructuredResult(
            EscalationDecision(
                escalation_required=True,
                team="فريق التركيبات",
                reason="3 راوترات في نفس البيت",
                confidence=0.75,
            ),
            TokenUsage(),
            0,
        )

    monkeypatch.setattr(escalation_module, "call_structured", fake_call)
    result = await EscalationAgent().run(
        "تركيب", "عندي 3 راوترات", "fiber-50", Severity.MEDIUM, evidence=_policy_evidence(invented)
    )

    assert result.output.escalation_required is True
    # An unknown team name is kept as the article wrote it: no code knows this team.
    assert result.output.team == "فريق التركيبات"


async def test_a_normal_question_in_the_same_article_does_not_escalate(monkeypatch):
    """(c) The policy is present, the model reads it and finds no matching condition."""

    async def fake_call(schema, *, system, user, offline, agent):
        return StructuredResult(
            EscalationDecision(escalation_required=False, confidence=0.9), TokenUsage(), 0
        )

    monkeypatch.setattr(escalation_module, "call_structured", fake_call)
    result = await EscalationAgent().run(
        "سؤال",
        "إزاي أغير كلمة سر الواي فاي؟",
        "fiber-50",
        Severity.LOW,
        evidence=_policy_evidence(REAL_POLICY),
    )

    assert result.output.escalation_required is False


# ---------------------------------------------------------------------------------------------
# What must not change
# ---------------------------------------------------------------------------------------------


def test_no_rule_knows_about_line_speed():
    """The condition lives in the article, not in a keyword list: no code matches it."""
    assert rules.rule_escalation(QUESTION) is None
    assert all("line_speed" not in rule.id for rule in rules.ESCALATION_RULES)


def test_evening_slowness_is_not_a_line_fault():
    """The article says evening slowness is congestion, so it must not reach the network team."""
    for text in ("النت بطيء بالليل", "slow in the evening on wifi", "جربت الكابل والراوتر ومفيش نت"):
        assert rules.rule_escalation(text) is None, text


def test_the_other_families_are_untouched():
    assert rules.rule_escalation("حد دخل على حسابي وغير الباسورد").team == "security_response"
    assert (
        rules.rule_escalation("There is an unauthorised charge on my card").team
        == "billing_disputes"
    )
    assert rules.rule_escalation("هكلم المحامي").team == "legal_team"


def test_team_names_map_to_ids():
    assert team_id("فريق الشبكة") == "network_team"
    assert team_id("network team") == "network_team"
    assert team_id("فريق التركيبات") == "فريق التركيبات"
    assert team_id(None) is None


async def test_the_retrieved_article_brings_its_policy(monkeypatch):
    """End to end over the real chunker and store: the heading survives retrieval."""
    store = InMemoryVectorStore()
    body = (KB / f"{SLUG}.md").read_text(encoding="utf-8").split("---", 2)[2]
    await ingest_articles(
        [{"id": SLUG, "slug": SLUG, "title": "الواي فاي", "category": "other", "body": body}],
        store,
        cache=None,
    )
    hits = await retrieve(QUESTION, store=store, cache=None, top_k=1)
    evidence = [
        EvidenceItem(
            id=hit.id,
            title=hit.title,
            source=hit.source,
            snippet=hit.snippet,
            score=hit.score,
            url=hit.url,
            article_id=hit.article_id,
            heading=hit.heading,
        )
        for hit in hits
    ]

    captured: dict = {}

    async def fake_call(schema, *, system, user, offline, agent):
        captured["user"] = user
        return StructuredResult(
            EscalationDecision(escalation_required=False, confidence=0.9), TokenUsage(), 0
        )

    monkeypatch.setattr(escalation_module, "call_structured", fake_call)
    await EscalationAgent().run("بطء", QUESTION, "fiber-50", Severity.MEDIUM, evidence=evidence)

    assert "policy" in captured["user"].lower()

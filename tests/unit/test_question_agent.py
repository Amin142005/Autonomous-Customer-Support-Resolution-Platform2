"""0043: the question path answers from the knowledge base, in the ticket's language.

A live run with the real model showed the gap: a brand-new customer asked "امتى بتقفلوا؟" and got
"A person on the team will follow up with you regarding your question about closing times." The
gate worked (no re-diagnosis), the model was called, and it answered - in English, with a fallback,
because the question path had four facts and no knowledge base behind it.

These tests hold the three fixes:
* the answer is built from the knowledge-base passages the question retrieved;
* the reply language is stated to the model as a fact, the way the ResolutionAgent does it (0031);
* the "a person will follow up" sentence is ours, fixed, in the ticket's language, and the model
  cannot write it.
"""

import pytest
from app.core.llm import LLMError, StructuredResult
from app.schemas.workflow import TokenUsage
from app.tools import ToolResult

from agents.specialists import followup as followup_module
from agents.specialists.followup import (
    _NO_ANSWER,
    _NO_ANSWER_AR,
    MAX_EXCERPTS,
    FollowUpAnswer,
    QuestionAgent,
    excerpt_facts,
)

ARABIC_QUESTION = "امتى بتقفلوا؟"
ENGLISH_QUESTION = "when do you close?"
ARABIC_SUBJECT = "النت فاصل من الصبح"

PASSAGES = [
    {
        "title": "تركيب خط جديد (New line installation)",
        "snippet": "التركيب مجاني مع العقود السنوية. المواعيد من السبت للخميس، من 10 الصبح لـ8 بالليل.",
    },
    {"title": "الفواتير", "snippet": "الفاتورة بتوصل أول كل شهر."},
]


@pytest.fixture
def search_returns(monkeypatch):
    """The knowledge-base search answers with these passages, and records the query."""

    def _install(evidence=None, *, ok=True, raises=False):
        seen: dict[str, str] = {}

        async def fake_run_tool(registry, name, args, calls, *, approved=False):
            seen["query"] = args.get("query", "")
            seen["tool"] = name
            if raises:
                raise RuntimeError("the vector store is down")
            return ToolResult(
                tool=name,
                ok=ok,
                status="ok" if ok else "error",
                data={"evidence": evidence if evidence is not None else PASSAGES},
            )

        monkeypatch.setattr(followup_module, "run_tool", fake_run_tool)
        return seen

    return _install


@pytest.fixture
def model_answers(monkeypatch):
    """Capture the prompt the model is given, and answer with what the model would have said."""

    def _install(*, answered=True, reply="المواعيد من السبت للخميس، من 10 الصبح لـ8 بالليل."):
        captured: dict[str, str] = {}

        async def fake_call_structured(schema, *, system, user, offline, agent="agent"):
            captured["user"] = user
            captured["system"] = system
            return StructuredResult(
                FollowUpAnswer(answered=answered, reply=reply), TokenUsage(), 0
            )

        monkeypatch.setattr(followup_module, "call_structured", fake_call_structured)
        return captured

    return _install


async def test_the_answer_is_built_from_a_knowledge_base_passage(search_returns, model_answers):
    seen = search_returns()
    captured = model_answers()
    answer = await QuestionAgent().answer(
        subject=ARABIC_SUBJECT, question=ARABIC_QUESTION, first_name="سارة"
    )
    assert seen["tool"] == "search_docs"
    assert seen["query"] == ARABIC_QUESTION
    assert "المواعيد من السبت للخميس" in captured["user"]  # the passage reached the model
    assert "10 الصبح" in answer


async def test_the_reply_language_is_a_fact_not_a_hope(search_returns, model_answers):
    search_returns()
    captured = model_answers()
    await QuestionAgent().answer(subject=ARABIC_SUBJECT, question=ARABIC_QUESTION)
    assert "Reply language: Arabic" in captured["user"]

    captured = model_answers()
    await QuestionAgent().answer(subject="Internet down", question=ENGLISH_QUESTION)
    assert "Reply language: English" in captured["user"]


async def test_the_model_cannot_write_the_no_answer_sentence(search_returns, model_answers):
    """The exact live defect: the model paraphrased the fallback, in English, on an Arabic ticket."""
    search_returns(evidence=[])
    model_answers(
        answered=False,
        reply="A person on the team will follow up with you regarding your question about closing times.",
    )
    answer = await QuestionAgent().answer(subject=ARABIC_SUBJECT, question=ARABIC_QUESTION)
    assert answer == _NO_ANSWER_AR
    assert "follow up" not in answer


async def test_an_english_question_gets_the_english_sentence(search_returns, model_answers):
    search_returns(evidence=[])
    model_answers(answered=False, reply="Anything at all.")
    answer = await QuestionAgent().answer(subject="Internet down", question=ENGLISH_QUESTION)
    assert answer == _NO_ANSWER


async def test_an_empty_answer_falls_back(search_returns, model_answers):
    search_returns()
    model_answers(answered=True, reply="   ")
    answer = await QuestionAgent().answer(subject=ARABIC_SUBJECT, question=ARABIC_QUESTION)
    assert answer == _NO_ANSWER_AR


async def test_a_model_that_cannot_answer_falls_back_in_the_right_language(
    search_returns, monkeypatch
):
    search_returns()

    async def boom(schema, *, system, user, offline, agent="agent"):
        raise LLMError("the provider is down")

    monkeypatch.setattr(followup_module, "call_structured", boom)
    answer = await QuestionAgent().answer(subject=ARABIC_SUBJECT, question=ARABIC_QUESTION)
    assert answer == _NO_ANSWER_AR


async def test_a_broken_search_does_not_break_the_answer(monkeypatch):
    """A dead vector store must not turn a question into a 500, and must not add passages."""

    async def fake_run_tool(registry, name, args, calls, *, approved=False):
        raise RuntimeError("the vector store is down")

    captured: dict[str, str] = {}

    async def fake_call_structured(schema, *, system, user, offline, agent="agent"):
        captured["user"] = user
        return StructuredResult(
            FollowUpAnswer(answered=True, reply="باقتك اسمها برونز."), TokenUsage(), 0
        )

    monkeypatch.setattr(followup_module, "run_tool", fake_run_tool)
    monkeypatch.setattr(followup_module, "call_structured", fake_call_structured)
    answer = await QuestionAgent().answer(
        subject=ARABIC_SUBJECT, question="باقتي اسمها إيه؟", plan="bronze"
    )
    assert "Knowledge-base passages" not in captured["user"]
    assert "Their plan: bronze" in captured["user"]
    assert answer == "باقتك اسمها برونز."


async def test_a_search_that_fails_returns_no_passages(search_returns):
    search_returns(ok=False)
    assert await QuestionAgent().excerpts(ARABIC_QUESTION) == []


def test_excerpt_facts_trim_and_cap():
    long_snippet = "كلمة " * 200
    items = [{"title": f"Article {i}", "snippet": long_snippet} for i in range(5)]
    lines = excerpt_facts(items)
    assert len(lines) == MAX_EXCERPTS
    assert all(line.startswith("- Article") for line in lines)
    assert all(len(line) <= len("- Article 0: ") + 400 for line in lines)
    assert excerpt_facts([{"title": "Empty", "snippet": "   "}]) == []

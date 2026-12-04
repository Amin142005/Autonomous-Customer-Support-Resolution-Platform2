"""Arabic support: the tokeniser, the two prompts, the step heading, and the NileTel articles.

An Arabic ticket is the demo case, so these tests pin the three things that made it fail: the
tokeniser dropped Arabic entirely, no prompt asked for the customer's language, and the knowledge
base had no Arabic text to match against.
"""

import pathlib

import pytest
from app.services.seed_service import build_seed_records

from agents.prompts import DIAGNOSIS_PROMPT, REPLY_PROMPT
from agents.specialists import resolution as resolution_module
from rag.chunking import chunk_article
from rag.retriever import BM25
from rag.text import has_arabic, normalize, tokenize
from rag.vector_store import FakeEmbeddings, InMemoryVectorStore

ROOT = pathlib.Path(__file__).resolve().parents[2]
NILETEL = ROOT / "sample_data_niletel"
TICKET = "النت فاصل من الصبح والراوتر نوره أحمر"


def test_arabic_text_produces_tokens():
    tokens = tokenize("عايز أسترجع فلوسي من الفاتورة الشهرية")
    assert tokens == ["عايز", "استرجع", "فلوسي", "فاتوره", "شهريه"]


def test_arabic_variants_fold_to_one_term():
    assert normalize("الفاتورة") == normalize("فاتورة")
    assert normalize("أَشْتَرِي") == normalize("اشتري")
    assert normalize("والراوتر") == normalize("راوتر")
    # short words keep their letters: nothing is cut off a word that would stop being a word
    assert normalize("وقت") == "وقت"


def test_english_tokenising_is_unchanged():
    assert tokenize("locked") == ["lock"]
    assert tokenize("codes") == ["cod"]  # the stemmer is crude on purpose; this is its old result
    assert tokenize("and the of") == []
    assert tokenize("") == []


def test_has_arabic_distinguishes_the_two_scripts():
    assert has_arabic("النت فاصل")
    assert not has_arabic("No internet at all")


@pytest.fixture(scope="module")
def chunks():
    records = build_seed_records(NILETEL)
    return [chunk for article in records["support_articles"] for chunk in chunk_article(article)]


def test_every_niletel_article_carries_an_arabic_section(chunks):
    arabic_chunks = [c for c in chunks if has_arabic(c.content)]
    assert len({c.article_id for c in arabic_chunks}) == 28


def test_arabic_question_finds_the_arabic_article(chunks):
    hits = BM25(chunks).search("الفاتورة عالية الشهر ده", 3)
    assert hits, "an Arabic question must return something"
    assert "الفاتورة" in hits[0][0].title


def test_arabic_ticket_finds_outage_or_router_evidence(chunks):
    hits = [chunk for chunk, _score in BM25(chunks).search(TICKET, 3)]
    titles = " ".join(chunk.title for chunk in hits)
    assert "انقطاع" in titles or "الراوتر" in titles or "الخط" in titles


async def test_semantic_search_returns_an_arabic_hit(chunks):
    store = InMemoryVectorStore(FakeEmbeddings())
    await store.add_documents(chunks)
    hits = await store.search("عايز أسترجع فلوسي من الفاتورة", top_k=3)
    assert hits and hits[0].score > 0
    assert "الفاتورة" in hits[0].chunk.title


def test_prompts_ask_for_the_customers_language():
    assert "language the customer used" in REPLY_PROMPT
    assert "Arabic" in REPLY_PROMPT
    assert "internal_notes in English" in REPLY_PROMPT
    assert "language the customer wrote in" in DIAGNOSIS_PROMPT


def test_step_heading_follows_the_reply_language():
    arabic = resolution_module._ground_response("تم", ["اعمل ريستارت للراوتر"])
    english = resolution_module._ground_response("Done", ["Restart the router"])
    assert resolution_module.STEP_HEADING_ARABIC in arabic
    assert "Steps to try:" not in arabic
    assert "Steps to try:" in english


async def test_retrieval_returns_arabic_evidence_and_no_noise(chunks):
    from rag.retriever import retrieve

    store = InMemoryVectorStore(FakeEmbeddings())
    await store.add_documents(chunks)
    results = await retrieve(
        "الفاتورة عالية الشهر ده ومش فاهم ليه", top_k=3, store=store, use_cache=False
    )
    assert results, "an Arabic question must cite something"
    assert all(has_arabic(item.snippet) for item in results)
    assert not any("Voicemail" in item.title for item in results)

"""Measure the knowledge base retrieval and the chunking behind it, and write the numbers down.

What it does
------------
1. Reads the NileTel articles from ``SAMPLE_DATA_DIR`` (``sample_data_niletel`` in the demo .env)
   and builds the index in memory for this run only. Your Qdrant collection and your database are
   not touched.
2. Cuts the same articles at several chunk sizes (200, 400, 600, 900, 1200 characters by default)
   and asks the same questions against each index. That is the part that shows what the chunking
   costs.
3. Compares the three searches: hybrid (embeddings + keywords), semantic alone, keyword alone.
4. Adds the configured pipeline on top - the query rewrite and the model rerank, when they are on -
   so the last row is what a real ticket gets.
5. Writes ``reports/eval-rag-<stamp>.md`` (English), ``-ar.md`` (Arabic) and ``.json`` (every score).

The questions live in ``datasets/retrieval_questions.json``: 68 questions, English, Modern Standard
Arabic and Egyptian colloquial, each with the one article that answers it.

Usage
-----
    uv run python scripts/eval_rag.py                  # everything, real provider from .env
    uv run python scripts/eval_rag.py --no-sweep       # one size only (the configured one)
    uv run python scripts/eval_rag.py --sizes 600,900  # compare two sizes
    uv run python scripts/eval_rag.py --limit 20       # a quick look, not the report numbers

Cost: the sweep and the three searches cost embeddings only (one call per chunk and per question,
and the disk cache keeps repeats free). The last pass costs one model call per question, two when
``QUERY_REWRITE_ENABLED=true``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "backend"))

from app.core.config import get_settings
from app.services.seed_service import load_article_files, resolve_data_dir

from rag.chunking import CHUNK_OVERLAP, CHUNK_SIZE
from rag.evaluation import (
    TOP_K,
    ChunkProfile,
    Question,
    Report,
    RetrievalScore,
    RunPass,
    SweepRow,
    load_questions,
    metrics,
    metrics_by_language,
    misses,
    profile_chunks,
    render_markdown,
    render_markdown_ar,
    summarize,
)
from rag.ingest import ingest_articles
from rag.retriever import retrieve
from rag.vector_store import InMemoryVectorStore

DEFAULT_SIZES = "200,400,600,900,1200"
MODES: tuple[str, ...] = ("hybrid", "semantic", "keyword")
FAKE = "fake"


def say(text: str = "") -> None:
    """Console progress. ASCII only, so a Windows console never trips over Arabic."""
    print(text, flush=True)


def slug_of(evidence) -> str:
    return evidence.source.split("#")[0].removeprefix("kb://")


def overlap_for(size: int) -> int:
    """The overlap used at a size: a sixth of it, never below 50 characters (150 at 900)."""
    return max(50, size // 6)


async def build_index(articles, size: int, overlap: int):
    """A private in-memory index for this run, cut at ``size``. Nothing external is written."""
    from rag.embeddings import get_embeddings

    store = InMemoryVectorStore(get_embeddings())
    result = await ingest_articles(
        articles, store, recreate=True, chunk_size=size, chunk_overlap=overlap
    )
    return store, result


async def run_questions(
    questions: list[Question],
    store,
    *,
    mode: str = "hybrid",
    rewrite: bool = False,
    rerank: bool = False,
) -> list[RetrievalScore]:
    """Ask every question through the real retrieval path and keep the article order."""
    scores: list[RetrievalScore] = []
    for question in questions:
        try:
            evidence = await retrieve(
                question.text,
                mode=mode,
                top_k=TOP_K,
                store=store,
                use_cache=False,
                rewrite=rewrite,
                rerank=rerank,
            )
            ranked = tuple(slug_of(item) for item in evidence)
            chunk_ids = tuple(item.id for item in evidence)
        except Exception as exc:  # noqa: BLE001 - one bad question must not end the run
            say(f"  {question.id:7s} ERROR {type(exc).__name__}: {str(exc)[:100]}")
            ranked = ()
            chunk_ids = ()
        scores.append(
            RetrievalScore(
                question_id=question.id,
                language=question.language,
                expected_slug=question.expected_slug,
                ranked_slugs=ranked,
                chunk_ids=chunk_ids,
            )
        )
    return scores


def as_pass(label: str, scores: list[RetrievalScore]) -> RunPass:
    return RunPass(
        label=label,
        overall=metrics(label, scores),
        by_language=metrics_by_language(label, scores),
    )


def _describe_embeddings(settings) -> str:
    if settings.embedding_provider == FAKE:
        return "fake (offline, hash-based - NOT the model)"
    model = settings.embedding_model or "(model not set)"
    return f"{settings.embedding_provider} / {model}"


def _describe_llm(settings) -> str:
    if settings.llm_provider == FAKE:
        return "fake (offline - rerank and rewrite are no-ops)"
    return f"{settings.llm_provider} / {settings.llm_model or '(model not set)'}"


def _notes(settings) -> list[tuple[str, str]]:
    notes = [
        (
            ("This measures retrieval: is the right article in the top k. Whether the model then "
            "writes a correct reply is a different test."),
            ("ده بيقيس الـretrieval: هل المقالة الصح في أول k. إن الموديل بعد كده يكتب رد صح ده "
            "اختبار تاني خالص."),
        ),
        (
            ("Every question expects one article. A second reasonable article counts as a miss, so "
            "the real quality is a little better than the number."),
            ("كل سؤال له مقالة واحدة متوقعة. لو رجعت مقالة تانية معقولة بتتحسب miss، يعني الجودة "
            "الحقيقية أعلى شوية من الرقم."),
        ),
        (
            ("The knowledge base is the NileTel demo data that ships with the project, not a "
            "production corpus. The numbers describe this corpus, and a real corpus would need its "
            "own questions."),
            ("قاعدة المعرفة هي بيانات ديمو NileTel اللي مع المشروع، مش corpus إنتاجي. الأرقام "
            "بتوصف الـcorpus ده، وأي corpus حقيقي محتاج أسئلته."),
        ),
        (
            ("The questions are written by us in the customer's voice, in the three languages a "
            "NileTel customer actually uses. They are not a sample of real tickets."),
            ("الأسئلة مكتوبة بإيدينا بصيغة العميل، بالتلات لغات اللي عميل NileTel بيستخدمها فعلاً. "
            "مش عينة من تذاكر حقيقية."),
        ),
        (
            ("The index is built in memory for this run, so a Qdrant outage or a stale collection "
            "cannot move the numbers."),
            ("الـindex بيتبنى في الـmemory للرن ده، فأي مشكلة في Qdrant أو collection قديمة مش بتغيّر "
            "الأرقام."),
        ),
    ]
    if settings.embedding_provider == FAKE:
        notes.insert(
            0,
            (
                ("FAKE EMBEDDINGS: these numbers come from the offline stand-in, not from the real "
                "embedding model. They prove the harness runs; do not quote them."),
                ("الـembeddings هنا fake: الأرقام دي من البديل اللي بيشتغل offline، مش من الموديل "
                "الحقيقي. بتثبت إن الأداة شغالة، ومتنقلهاش كأرقام."),
            ),
        )
    return notes


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes",
        default=DEFAULT_SIZES,
        help=f"chunk sizes to compare, comma separated (default {DEFAULT_SIZES})",
    )
    parser.add_argument(
        "--no-sweep",
        action="store_true",
        help=f"only the configured size ({CHUNK_SIZE}), no size comparison",
    )
    parser.add_argument("--limit", type=int, default=0, help="use only the first N questions")
    parser.add_argument("--questions", default="", help="a different question set (JSON)")
    parser.add_argument("--out", default="reports", help="where the reports go (default reports/)")
    args = parser.parse_args()

    settings = get_settings()
    articles = load_article_files(resolve_data_dir())
    questions = load_questions(Path(args.questions) if args.questions else None)
    if args.limit:
        questions = questions[: args.limit]

    sizes = [CHUNK_SIZE] if args.no_sweep else _parse_sizes(args.sizes)
    if CHUNK_SIZE not in sizes:
        sizes.append(CHUNK_SIZE)
    sizes = sorted(set(sizes))

    say("=== CloudDesk retrieval and chunking evaluation ===")
    say(f"data       : {resolve_data_dir()}")
    say(f"articles   : {len(articles)}")
    say(f"questions  : {len(questions)}")
    say(f"embeddings : {_describe_embeddings(settings)}")
    say(f"llm        : {_describe_llm(settings)}")
    say(f"sizes      : {', '.join(str(size) for size in sizes)}   (in use: {CHUNK_SIZE}/{CHUNK_OVERLAP})")
    if settings.embedding_provider == FAKE:
        say("")
        say("WARNING: EMBEDDING_PROVIDER=fake. These numbers measure the harness, not the model.")
        say("         Set the real embedding provider in .env before quoting any number.")
    say("")

    profiles: list[ChunkProfile] = []
    sweep: list[SweepRow] = []
    stores: dict[int, object] = {}
    plain_at_chosen: list[RetrievalScore] = []


    for size in sizes:
        overlap = overlap_for(size)
        store, result = await build_index(articles, size, overlap)
        stores[size] = store
        chunks = await store.list_chunks()
        profile = profile_chunks(articles, chunks, size, overlap)
        profiles.append(profile)
        scores = await run_questions(questions, store)
        if size == CHUNK_SIZE:
            plain_at_chosen = scores
        sweep.append(
            SweepRow(profile=profile, pass_result=as_pass(f"size {size}", scores))
        )
        overall = sweep[-1].pass_result.overall
        say(
            f"size {size:5d}: {result.chunks:4d} chunks  "
            f"hit@1 {overall.hit_rate(1):.0%}  hit@3 {overall.hit_rate(3):.0%}  "
            f"hit@5 {overall.hit_rate(5):.0%}  mrr {overall.mrr:.2f}"
        )

    chosen_store = stores[CHUNK_SIZE]

    modes: list[RunPass] = []
    say("")
    for mode in MODES:
        scores = await run_questions(questions, chosen_store, mode=mode)
        modes.append(as_pass(mode, scores))
        overall = modes[-1].overall
        say(f"{mode:9s}: hit@1 {overall.hit_rate(1):.0%}  hit@3 {overall.hit_rate(3):.0%}  mrr {overall.mrr:.2f}")

    pipeline: list[RunPass] = []
    say("")
    plain = as_pass("plain retrieval", plain_at_chosen)
    pipeline.append(plain)
    say(f"plain retrieval  : hit@3 {plain.overall.hit_rate(3):.0%}  mrr {plain.overall.mrr:.2f}")
    configured = await run_questions(
        questions,
        chosen_store,
        rewrite=settings.query_rewrite_enabled,
        rerank=settings.retrieval_rerank_enabled,
    )
    pipeline.append(as_pass("as configured", configured))
    say(
        f"as configured    : hit@3 {pipeline[-1].overall.hit_rate(3):.0%}  "
        f"mrr {pipeline[-1].overall.mrr:.2f}   "
        f"(rewrite={settings.query_rewrite_enabled}, rerank={settings.retrieval_rerank_enabled})"
    )

    report = Report(
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        llm=_describe_llm(settings),
        embeddings=_describe_embeddings(settings),
        store="in-memory, built for this run (Qdrant not touched)",
        corpus_articles=len(articles),
        corpus_chars=sum(len(str(article["body"])) for article in articles),
        questions=len(questions),
        questions_by_language=_count_languages(questions),
        chosen_size=CHUNK_SIZE,
        profiles=profiles,
        sweep=sweep,
        modes=modes,
        pipeline=pipeline,
        misses=misses(plain_at_chosen),
        notes=_notes(settings),
        fake_embeddings=settings.embedding_provider == FAKE,
    )

    written = _write(report, Path(args.out))
    say("")
    say(summarize(report))
    say("")
    for path in written:
        say(f"written: {path}")
    return 0


def _parse_sizes(raw: str) -> list[int]:
    sizes = []
    for piece in raw.split(","):
        piece = piece.strip()
        if not piece:
            continue
        value = int(piece)
        if value < 100 or value > 4000:
            raise SystemExit(f"chunk size {value} is outside 100-4000; the sweep is not useful there")
        sizes.append(value)
    if not sizes:
        raise SystemExit("no chunk sizes given")
    return sizes


def _count_languages(questions: list[Question]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for question in questions:
        counts[question.language] = counts.get(question.language, 0) + 1
    return counts


def _write(report: Report, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    english = out_dir / f"eval-rag-{stamp}.md"
    arabic = out_dir / f"eval-rag-{stamp}-ar.md"
    payload = out_dir / f"eval-rag-{stamp}.json"
    english.write_text(render_markdown(report), encoding="utf-8")
    arabic.write_text(render_markdown_ar(report), encoding="utf-8")
    payload.write_text(
        json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return [english, arabic, payload]


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

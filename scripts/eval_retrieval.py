"""P5-5: retrieval quality, measured. 22 questions, one expected article each.

    python scripts/eval_retrieval.py            # the configured settings, hit@3
    python scripts/eval_retrieval.py --ab       # fused only, +rewrite, +rerank, both (4 passes)
    python scripts/eval_retrieval.py --mode semantic

``hit@3`` is the share of questions whose expected article is in the top three. The question set
covers the same knowledge base from three directions: English, Modern Standard Arabic, and Egyptian
colloquial, because that last one is what customers actually type and it is the hardest.

Everything runs through the real retrieval path (``rag.retriever.retrieve``), so the numbers include
the rewrite, the fusion, the boosts and the rerank exactly as a ticket would see them. ``--ab`` runs
the same questions with each feature switched off and on, so the improvement is visible instead of
claimed. Rerank passes cost one model call per question; with a real provider use ``--ab`` when you
want the comparison, not on every run.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "backend"))

from app.core.config import get_settings

from rag.retriever import retrieve
from rag.vector_store import get_vector_store

TOP_K = 3

# (id, language, question, the article that answers it)
QUERIES: list[tuple[str, str, str, str]] = [
    ("en-01", "en", "my verification code is not working", "niletel-app-account-management"),
    ("en-02", "en", "my card payment was declined", "failed-card-payments"),
    ("en-03", "en", "how do I pay my bill at a Fawry kiosk", "fawry-and-cash-payments"),
    ("en-04", "en", "my internet keeps disconnecting every few minutes", "intermittent-drops"),
    ("en-05", "en", "how much is the early termination fee", "contract-and-early-termination"),
    ("en-06", "en", "I want to move my number from Vodafone to NileTel", "number-porting-in"),
    (
        "en-07",
        "en",
        "someone called me asking for my OTP and said they are from NileTel",
        "phishing-and-fraud-messages",
    ),
    ("en-08", "en", "my speed dropped after I used up my data quota", "fair-usage-policy"),
    ("msa-01", "msa", "رمز التحقق لا يعمل", "niletel-app-account-management"),
    ("msa-02", "msa", "كيف أغير كلمة سر الواي فاي", "wifi-password-change"),
    ("msa-03", "msa", "أريد إلغاء الخط نهائياً", "line-cancellation"),
    ("msa-04", "msa", "ما هي رسوم الإلغاء المبكر للعقد", "contract-and-early-termination"),
    ("msa-05", "msa", "الإنترنت بطيء جداً في المساء", "slow-speed-troubleshooting"),
    ("msa-06", "msa", "أريد استبدال شريحة مفقودة", "sim-swap-and-replacement"),
    ("msa-07", "msa", "كيف أشترك في التجوال الدولي", "international-roaming"),
    ("eg-01", "eg", "رقمى متحولش", "number-porting-in"),
    ("eg-02", "eg", "النت عندي بيقطع كل شوية", "intermittent-drops"),
    ("eg-03", "eg", "الكارت اترفض ومش عارف أدفع", "failed-card-payments"),
    ("eg-04", "eg", "عايز ألغي الخط بتاعي", "line-cancellation"),
    ("eg-05", "eg", "الواي فاي مش واصل في أوضة النوم", "wifi-coverage-and-mesh"),
    ("eg-06", "eg", "السرعة بقت بطيئة بعد ما خلصت الباقة", "fair-usage-policy"),
    ("eg-07", "eg", "الشريحة ضاعت مني أعمل إيه", "sim-swap-and-replacement"),
    # Second question per article, so every one of the 28 is covered at least twice.
    ("en-09", "en", "does my phone support 5G on NileTel", "5g-coverage-and-device-support"),
    (
        "en-10",
        "en",
        "is there an outage in my area and when will it be fixed",
        "area-outages-and-etrs",
    ),
    ("en-11", "en", "why is there a prorated charge on my bill", "how-to-read-your-bill"),
    (
        "en-12",
        "en",
        "I want to escalate my complaint to the NTRA",
        "complaints-and-ntra-escalation",
    ),
    ("en-13", "en", "how do I activate roaming before I travel", "international-roaming"),
    ("en-14", "en", "no internet at all, what should I check first", "internet-outage-checks"),
    ("en-15", "en", "does unused data roll over to next month", "mobile-data-topup-and-rollover"),
    (
        "en-16",
        "en",
        "I am moving to a new apartment, how do I transfer my line",
        "moving-home-service-transfer",
    ),
    ("en-17", "en", "which ways can I pay my bill", "payment-methods"),
    ("en-18", "en", "I want to downgrade my plan", "plan-upgrades-and-downgrades"),
    ("en-19", "en", "how do I factory reset my router", "router-restart-and-setup"),
    ("en-20", "en", "my speed test shows less than my plan speed", "slow-speed-troubleshooting"),
    ("en-21", "en", "I need a static IP for my company cameras", "static-ip-for-business"),
    ("en-22", "en", "how do I turn on voicemail", "voicemail-and-call-features"),
    ("en-23", "en", "how do I change my Wi-Fi password", "wifi-password-change"),
    ("msa-08", "msa", "هل التغطية 5G متاحة في القاهرة الجديدة", "5g-coverage-and-device-support"),
    ("msa-09", "msa", "متى تصدر الفاتورة الشهرية", "billing-and-invoices"),
    ("msa-10", "msa", "كيف أقرأ بنود الفاتورة", "how-to-read-your-bill"),
    ("msa-11", "msa", "شحنت بيانات إضافية ولم تُضف", "mobile-data-topup-and-rollover"),
    ("msa-12", "msa", "متى يحضر الفني لتركيب الخط الجديد", "new-line-installation"),
    ("msa-13", "msa", "ما طرق دفع الفاتورة المتاحة", "payment-methods"),
    ("msa-14", "msa", "أريد ترقية الباقة في منتصف الشهر", "plan-upgrades-and-downgrades"),
    ("msa-15", "msa", "هل يمكن الحصول على IP ثابت للشركة", "static-ip-for-business"),
    ("msa-16", "msa", "التغطية ضعيفة في الغرف البعيدة، هل يوجد Mesh", "wifi-coverage-and-mesh"),
    ("eg-08", "eg", "في انقطاع في المنطقة ولا لأ وإمتى هيرجع", "area-outages-and-etrs"),
    ("eg-09", "eg", "مش راضي عن الرد وعايز أشتكي للجهاز", "complaints-and-ntra-escalation"),
    ("eg-10", "eg", "دفعت في فوري وبعد ساعتين لسه مش ظاهر", "fawry-and-cash-payments"),
    ("eg-11", "eg", "النت واقف خالص أعمل إيه الأول", "internet-outage-checks"),
    ("eg-12", "eg", "هانتقل لشقة جديدة أعمل إيه في الخط", "moving-home-service-transfer"),
    ("eg-13", "eg", "تركيب خط جديد بيكلف كام", "new-line-installation"),
    (
        "eg-14",
        "eg",
        "واحد اتصل بي وقالي أنا من NileTel وعايز الكود",
        "phishing-and-fraud-messages",
    ),
    ("eg-15", "eg", "الراوتر محتاج ريستارت إزاي", "router-restart-and-setup"),
    ("eg-16", "eg", "عايز أشغل البريد الصوتي", "voicemail-and-call-features"),
    ("eg-17", "eg", "الفاتورة بتنزل إمتى كل شهر", "billing-and-invoices"),
]

LANGUAGES = ("en", "msa", "eg")


def _slug(item) -> str:
    return item.source.split("#")[0].removeprefix("kb://")


async def _ingest() -> None:
    from app.services.seed_service import load_article_files

    from rag.ingest import ingest_articles

    configured = Path(settings_dir())
    data_dir = configured if configured.is_absolute() else _ROOT / configured
    result = await ingest_articles(load_article_files(data_dir), recreate=True)
    print(f"indexed    : {result.chunks} chunks from {result.articles} articles ({data_dir.name})")


def settings_dir() -> str:
    return get_settings().sample_data_dir


async def _run_pass(mode: str, rewrite: bool, rerank: bool, top_k: int = TOP_K) -> dict[str, bool]:
    results: dict[str, bool] = {}
    for qid, _lang, question, expected in QUERIES:
        try:
            evidence = await retrieve(
                question,
                mode=mode,
                top_k=top_k,
                use_cache=False,
                rewrite=rewrite,
                rerank=rerank,
            )
        except Exception as exc:  # noqa: BLE001 - one bad question must not stop the run
            print(f"  {qid:7s} ERROR {type(exc).__name__}: {str(exc)[:120]}")
            results[qid] = False
            continue
        slugs = [_slug(item) for item in evidence]
        results[qid] = expected in slugs
        mark = "PASS" if results[qid] else "FAIL"
        got = ", ".join(slugs) if slugs else "no results"
        print(f"  {qid:7s} {mark}  {question[:58]:58s} -> {got}")
    return results


def _summary(results: dict[str, bool]) -> str:
    parts = []
    for lang in LANGUAGES:
        ids = [qid for qid, language, _, _ in QUERIES if language == lang]
        hits = sum(1 for qid in ids if results.get(qid))
        parts.append(f"{lang} {hits}/{len(ids)}")
    total = sum(1 for value in results.values() if value)
    return f"ALL {total}/{len(QUERIES)} ({100 * total / len(QUERIES):.0f}%)   " + "   ".join(parts)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="hybrid", choices=("hybrid", "semantic", "keyword"))
    parser.add_argument(
        "--ingest",
        action="store_true",
        help="index SAMPLE_DATA_DIR first (an empty store scores 0)",
    )
    parser.add_argument(
        "--ab",
        action="store_true",
        help="run fused-only, +rewrite, +rerank and both, and print the comparison",
    )
    parser.add_argument("--top-k", type=int, default=TOP_K, help="cut-off for hit@k (default 3)")
    args = parser.parse_args()

    top_k = args.top_k
    settings = get_settings()
    if args.ingest:
        await _ingest()
    print(f"store      : {settings.vector_store}  {settings.qdrant_collection}")
    print(f"embeddings : {settings.embedding_provider} {settings.embedding_model}".rstrip())
    print(f"llm        : {settings.llm_provider} {settings.llm_model}".rstrip())
    print(
        f"features   : rewrite={settings.query_rewrite_enabled} "
        f"rerank={settings.retrieval_rerank_enabled} "
        f"(candidates={settings.retrieval_rerank_candidates})"
    )
    print(f"questions  : {len(QUERIES)}   mode={args.mode}   hit@{top_k}\n")

    if await get_vector_store().count() == 0:
        print("\nThe index is empty. Run with --ingest, or index it first:")
        print("  python scripts/check_qdrant.py --ingest")
        return 1

    started = time.perf_counter()
    if not args.ab:
        print("one pass, settings as configured")
        results = await _run_pass(
            args.mode,
            settings.query_rewrite_enabled,
            settings.retrieval_rerank_enabled,
            top_k,
        )
        print(f"\n{_summary(results)}")
    else:
        configs = [
            ("fused only", False, False),
            ("+ rewrite", True, False),
            ("+ rerank", False, True),
            ("both", True, True),
        ]
        table = []
        for label, rewrite, rerank in configs:
            print(f"\n=== {label} ===")
            table.append((label, await _run_pass(args.mode, rewrite, rerank, top_k)))
        print(f"\nconfiguration        hit@{top_k}")
        for label, results in table:
            print(f"{label:20s} {_summary(results)}")

    print(f"\ntook {time.perf_counter() - started:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

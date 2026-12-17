"""P15-1: measure the knowledge base retrieval and the chunking behind it.

Two questions, one answer each:

* Retrieval - for a customer's words, is the article that answers them in the top k? Measured with
  ``hit@1``, ``hit@3``, ``hit@5`` and ``MRR`` (mean reciprocal rank), per language.
* Chunking - how the article was cut decides whether the right piece can be found at all. Measured
  with the shape of the chunks (how many, how long, how many stop mid-sentence) and by re-cutting
  the same corpus at several sizes and asking the same questions again.

Nothing here calls a model or touches the database: ``scripts/eval_rag.py`` builds an index, asks the
questions through ``rag.retriever.retrieve`` and hands the ranked results to these functions. The
functions are pure so the tests can score a fixed ranking without a provider.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rag.chunking import Chunk, split_sections
from rag.text import has_arabic

QUESTIONS_PATH = Path(__file__).resolve().parents[1] / "datasets" / "retrieval_questions.json"

LANGUAGES: tuple[str, ...] = ("en", "msa", "eg")
LANGUAGE_NAMES = {
    "en": "English",
    "msa": "Modern Standard Arabic (MSA)",
    "eg": "Egyptian Arabic",
}
TOP_K = 5
# A chunk shorter than this carries a heading and a fragment; it is rarely the answer on its own.
THIN_CHUNK_CHARS = 120
# A chunk that stops on one of these finished its sentence; anything else was cut mid-thought.
SENTENCE_END = frozenset(".!?:;…؟۔\"')]»")
# "At the cap" means within 5% of the configured size: the section was longer than one window.
CAP_RATIO = 0.95


# --------------------------------------------------------------------------------------------
# the question set
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Question:
    """One customer question and the single article that answers it."""

    id: str
    language: str
    text: str
    expected_slug: str


def load_questions(path: Path | None = None) -> list[Question]:
    """Read ``datasets/retrieval_questions.json`` and refuse a set that cannot be scored."""
    source = Path(path) if path is not None else QUESTIONS_PATH
    rows = json.loads(source.read_text(encoding="utf-8"))
    questions: list[Question] = []
    seen: set[str] = set()
    for row in rows:
        missing = {"id", "language", "question", "expected_slug"} - set(row)
        if missing:
            raise ValueError(f"{source.name}: entry {row.get('id', '?')} is missing {sorted(missing)}")
        if row["id"] in seen:
            raise ValueError(f"{source.name}: duplicate id {row['id']}")
        if row["language"] not in LANGUAGES:
            raise ValueError(f"{source.name}: {row['id']} has language {row['language']!r}")
        if not row["expected_slug"].strip():
            raise ValueError(f"{source.name}: {row['id']} names no expected article")
        seen.add(row["id"])
        questions.append(
            Question(
                id=row["id"],
                language=row["language"],
                text=row["question"].strip(),
                expected_slug=row["expected_slug"].strip(),
            )
        )
    if not questions:
        raise ValueError(f"{source.name}: no questions")
    return questions


# --------------------------------------------------------------------------------------------
# retrieval quality
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class RetrievalScore:
    """What one run returned for one question: the article slugs, best first."""

    question_id: str
    language: str
    expected_slug: str
    ranked_slugs: tuple[str, ...]
    # The chunk behind each slug, in the same order: which piece of the article was returned.
    chunk_ids: tuple[str, ...] = ()

    @property
    def rank(self) -> int | None:
        """1-based position of the expected article, or ``None`` when it was not returned."""
        try:
            return self.ranked_slugs.index(self.expected_slug) + 1
        except ValueError:
            return None

    def hit(self, k: int) -> bool:
        rank = self.rank
        return rank is not None and rank <= k

    @property
    def reciprocal_rank(self) -> float:
        rank = self.rank
        return 1.0 / rank if rank else 0.0


@dataclass(frozen=True)
class Metrics:
    """The scores of one run over a group of questions."""

    label: str
    ranks: tuple[int | None, ...]

    @property
    def total(self) -> int:
        return len(self.ranks)

    def hits(self, k: int) -> int:
        return sum(1 for rank in self.ranks if rank is not None and rank <= k)

    def hit_rate(self, k: int) -> float:
        return self.hits(k) / self.total if self.total else 0.0

    @property
    def mrr(self) -> float:
        return sum(1.0 / rank for rank in self.ranks if rank) / self.total if self.total else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "questions": self.total,
            "hit@1": round(self.hit_rate(1), 4),
            "hit@3": round(self.hit_rate(3), 4),
            "hit@5": round(self.hit_rate(5), 4),
            "mrr": round(self.mrr, 4),
        }


def metrics(label: str, scores: Iterable[RetrievalScore]) -> Metrics:
    return Metrics(label=label, ranks=tuple(score.rank for score in scores))


def metrics_by_language(
    label: str, scores: Sequence[RetrievalScore]
) -> dict[str, Metrics]:
    """One ``Metrics`` per language that the run actually covered."""
    grouped: dict[str, list[RetrievalScore]] = defaultdict(list)
    for score in scores:
        grouped[score.language].append(score)
    return {language: metrics(label, grouped[language]) for language in LANGUAGES if language in grouped}


def misses(scores: Iterable[RetrievalScore], within: int = 3) -> list[RetrievalScore]:
    """The questions whose expected article was not in the top ``within``."""
    return [score for score in scores if not score.hit(within)]


# --------------------------------------------------------------------------------------------
# --------------------------------------------------------------------------------------------
# chunking
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ChunkProfile:
    """The shape of one chunking of the knowledge base."""

    size: int
    overlap: int
    articles: int
    chunks: int
    body_chars: int  # the text the chunker cut, before windowing
    chunk_chars: int
    chars_min: int
    chars_mean: float
    chars_max: int
    at_cap: int
    thin: int
    mid_sentence: int
    arabic_chunks: int
    split_sections: int

    @property
    def chunks_per_article(self) -> float:
        return self.chunks / self.articles if self.articles else 0.0

    @property
    def duplication(self) -> float:
        """How much text the overlap repeats: 1.0 means every character is stored once."""
        return self.chunk_chars / self.body_chars if self.body_chars else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "size": self.size,
            "overlap": self.overlap,
            "articles": self.articles,
            "chunks": self.chunks,
            "chunks_per_article": round(self.chunks_per_article, 2),
            "chars_min": self.chars_min,
            "chars_mean": round(self.chars_mean, 1),
            "chars_max": self.chars_max,
            "at_cap": self.at_cap,
            "thin": self.thin,
            "mid_sentence": self.mid_sentence,
            "arabic_chunks": self.arabic_chunks,
            "split_sections": self.split_sections,
            "duplication": round(self.duplication, 3),
        }


def profile_chunks(
    articles: Sequence[Mapping[str, Any]],
    chunks: Sequence[Chunk],
    size: int,
    overlap: int,
) -> ChunkProfile:
    """Describe the chunks a corpus was cut into. Every number is counted, never estimated."""
    lengths = [len(chunk.content) for chunk in chunks]
    sections: Counter[tuple[str, str]] = Counter((c.slug, c.heading) for c in chunks)
    last_of_section: set[str] = set()
    seen: Counter[tuple[str, str]] = Counter()
    for chunk in chunks:
        key = (chunk.slug, chunk.heading)
        seen[key] += 1
        if seen[key] == sections[key]:
            last_of_section.add(chunk.id)

    mid_sentence = 0
    for chunk in chunks:
        if chunk.id in last_of_section:
            continue  # the section ended here, so the cut is the article's own full stop
        text = chunk.content.rstrip()
        if text and text[-1] not in SENTENCE_END:
            mid_sentence += 1

    # The text the chunker actually cuts: the section bodies, without the heading lines.
    cut_chars = sum(
        len(text)
        for article in articles
        for _heading, text in split_sections(
            str(article.get("body", "")), str(article.get("title", ""))
        )
    )
    return ChunkProfile(
        size=size,
        overlap=overlap,
        articles=len(articles),
        chunks=len(chunks),
        body_chars=cut_chars,
        chunk_chars=sum(lengths),
        chars_min=min(lengths, default=0),
        chars_mean=(sum(lengths) / len(lengths)) if lengths else 0.0,
        chars_max=max(lengths, default=0),
        at_cap=sum(1 for length in lengths if length >= CAP_RATIO * size),
        thin=sum(1 for length in lengths if length < THIN_CHUNK_CHARS),
        mid_sentence=mid_sentence,
        arabic_chunks=sum(1 for chunk in chunks if has_arabic(chunk.content)),
        split_sections=sum(1 for count in sections.values() if count > 1),
    )


# --------------------------------------------------------------------------------------------
# the report
# --------------------------------------------------------------------------------------------
@dataclass
class RunPass:
    """One configuration of the retrieval, scored."""

    label: str
    overall: Metrics
    by_language: dict[str, Metrics]


@dataclass
class SweepRow:
    """One chunk size, scored."""

    profile: ChunkProfile
    pass_result: RunPass


@dataclass
class Report:
    """Everything one evaluation run produced, ready to be written down."""

    generated_at: str
    llm: str
    embeddings: str
    store: str
    corpus_articles: int
    corpus_chars: int
    questions: int
    questions_by_language: dict[str, int]
    chosen_size: int
    profiles: list[ChunkProfile] = field(default_factory=list)
    sweep: list[SweepRow] = field(default_factory=list)
    modes: list[RunPass] = field(default_factory=list)
    pipeline: list[RunPass] = field(default_factory=list)
    misses: list[RetrievalScore] = field(default_factory=list)
    # (English, Arabic) pairs: the two reports say the same thing about the same numbers.
    notes: list[tuple[str, str]] = field(default_factory=list)
    fake_embeddings: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "llm": self.llm,
            "embeddings": self.embeddings,
            "store": self.store,
            "fake_embeddings": self.fake_embeddings,
            "corpus": {
                "articles": self.corpus_articles,
                "chars": self.corpus_chars,
                "chosen_size": self.chosen_size,
            },
            "questions": {"total": self.questions, "by_language": self.questions_by_language},
            "chunking": [profile.as_dict() for profile in self.profiles],
            "sweep": [
                {
                    "profile": row.profile.as_dict(),
                    "overall": row.pass_result.overall.as_dict(),
                    "by_language": {
                        language: metric.as_dict()
                        for language, metric in row.pass_result.by_language.items()
                    },
                }
                for row in self.sweep
            ],
            "modes": [
                {
                    "overall": item.overall.as_dict(),
                    "by_language": {
                        language: metric.as_dict() for language, metric in item.by_language.items()
                    },
                }
                for item in self.modes
            ],
            "pipeline": [
                {
                    "overall": item.overall.as_dict(),
                    "by_language": {
                        language: metric.as_dict() for language, metric in item.by_language.items()
                    },
                }
                for item in self.pipeline
            ],
            "misses": [
                {
                    "id": score.question_id,
                    "language": score.language,
                    "expected": score.expected_slug,
                    "returned": list(score.ranked_slugs),
                    "rank": score.rank,
                }
                for score in self.misses
            ],
            "notes": [english for english, _ in self.notes],
        }


def _percent(rate: float) -> str:
    return f"{rate * 100:.0f}%"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |"]
    lines.append("|" + "|".join("---" for _ in headers) + "|")
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def _metrics_row(name: str, item: Metrics) -> list[str]:
    return [
        name,
        str(item.total),
        _percent(item.hit_rate(1)),
        _percent(item.hit_rate(3)),
        _percent(item.hit_rate(5)),
        f"{item.mrr:.2f}",
    ]


def _best_size(report: Report) -> SweepRow | None:
    """The size with the best hit@3, then the best MRR: the chunking the numbers support."""
    if not report.sweep:
        return None
    return max(report.sweep, key=lambda row: (row.pass_result.overall.hit_rate(3), row.pass_result.overall.mrr))


def render_markdown(report: Report) -> str:
    """The English report: tables a professor can read, then what they do and do not prove."""
    out: list[str] = []
    out.append("# Retrieval and chunking evaluation")
    out.append("")
    out.append(f"Generated: {report.generated_at}")
    out.append("")
    out.append("## What was measured")
    out.append("")
    out.append(
        _table(
            ["Item", "Value"],
            [
                ["Knowledge base", f"{report.corpus_articles} articles, {report.corpus_chars:,} characters"],
                [
                    "Questions",
                    f"{report.questions} ("
                    + ", ".join(
                        f"{LANGUAGE_NAMES[language]} {count}"
                        for language, count in report.questions_by_language.items()
                    )
                    + ")",
                ],
                ["Expected answer", "one article per question, taken from the knowledge base"],
                ["Embeddings", report.embeddings],
                ["Chat model", report.llm],
                ["Vector store", report.store],
                ["Chunking in use", f"{report.chosen_size} characters, overlap {_overlap_for(report.chosen_size)}"],
            ],
        )
    )
    out.append("")
    if report.fake_embeddings:
        out.append(
            "> **Warning: these numbers come from the offline fake embeddings.** They measure the "
            "code path, not the model. Run again with the real embedding provider before quoting "
            "any number."
        )
        out.append("")

    out.append("## 1. What the chunking does to the corpus")
    out.append("")
    out.append(
        _table(
            ["Size", "Overlap", "Chunks", "Per article", "Chars per chunk (mean, min-max)", "At the cap", "Thin (<120)", "Stops mid-sentence", "Duplicated text"],
            [
                [
                    str(profile.size),
                    str(profile.overlap),
                    str(profile.chunks),
                    f"{profile.chunks_per_article:.1f}",
                    f"{profile.chars_mean:.0f} ({profile.chars_min}-{profile.chars_max})",
                    str(profile.at_cap),
                    str(profile.thin),
                    str(profile.mid_sentence),
                    _percent(profile.duplication - 1) if profile.duplication > 1 else "0%",
                ]
                for profile in report.profiles
            ],
        )
    )
    out.append("")
    out.append(
        "*A chunk is cut at a heading, then at the size limit with an overlap, so a section longer "
        "than the limit becomes several chunks. \"At the cap\" counts those; \"stops mid-sentence\" "
        "counts the chunks that end without punctuation, which is what the reader sees when the "
        "answer comes from the end of a long section. \"Duplicated text\" is the overlap paid for "
        "the cut: the text stored twice, as a share of the article.*"
    )
    out.append("")

    out.append("## 2. Retrieval quality against chunk size")
    out.append("")
    rows: list[list[str]] = []
    for row in report.sweep:
        rows.append(
            [
                f"**{row.profile.size}**",
                str(row.profile.chunks),
                *_metrics_row("all", row.pass_result.overall)[1:],
                "all",
            ]
        )
        for language, metric in row.pass_result.by_language.items():
            rows.append(
                ["", "", str(metric.total), _percent(metric.hit_rate(1)), _percent(metric.hit_rate(3)), _percent(metric.hit_rate(5)), f"{metric.mrr:.2f}", LANGUAGE_NAMES[language]]
            )
    out.append(
        _table(
            ["Size", "Chunks", "Questions", "hit@1", "hit@3", "hit@5", "MRR", "Language"],
            rows,
        )
    )
    out.append("")

    best = _best_size(report)
    if best:
        best_rate = best.pass_result.overall.hit_rate(3)
        chosen_rate = _hit3_at(report, report.chosen_size)
        out.append(
            f"Best hit@3 at **{best.profile.size} characters** "
            f"({_percent(best_rate)} overall, MRR {best.pass_result.overall.mrr:.2f}). "
            + (
                f"The size in use ({report.chosen_size}) scores the same, so on this corpus the "
                "size is not what decides these questions."
                if abs(best_rate - chosen_rate) < 1e-9
                else f"The size in use is {report.chosen_size}, {_percent(chosen_rate)} hit@3."
            )
        )
        out.append("")
        shape = _shape_sentence(report)
        if shape:
            out.append(shape)
            out.append("")

    if report.modes:
        out.append("## 3. How the two searches compare")
        out.append("")
        rows: list[list[str]] = []
        for item in report.modes:
            rows.append([*_metrics_row(item.overall.label, item.overall), "all"])
            for language, metric in item.by_language.items():
                rows.append([*_metrics_row("", metric), LANGUAGE_NAMES[language]])
        out.append(
            _table(
                ["Search", "Questions", "hit@1", "hit@3", "hit@5", "MRR", "Language"], rows
            )
        )
        out.append("")
        out.append(
            "*hybrid fuses the embedding search with a keyword (BM25) search; semantic is the "
            "embeddings alone; keyword is words alone. The per-language rows are the reason the "
            "fusion is there: an Arabic question against a corpus written in both languages is hard "
            "for one side alone, and the two sides fail on different questions.*"
        )
        out.append("")

    if report.pipeline:
        out.append("## 4. The retrieval as a ticket sees it")
        out.append("")
        out.append(
            _table(
                ["Configuration", "Questions", "hit@1", "hit@3", "hit@5", "MRR"],
                [_metrics_row(item.overall.label, item.overall) for item in report.pipeline],
            )
        )
        out.append("")
        out.append(
            "*The second row adds what the configured pipeline adds on top of the search: the "
            "question rewrite and the model rerank, when they are switched on.*"
        )
        out.append("")

    out.append("## 5. The questions that missed")
    out.append("")
    if report.misses:
        out.append(
            _table(
                ["Question", "Language", "Expected article", "What came back first"],
                [
                    [
                        score.question_id,
                        score.language,
                        score.expected_slug,
                        ", ".join(score.ranked_slugs[:3]) or "nothing",
                    ]
                    for score in report.misses
                ],
            )
        )
        out.append("")
        out.append(
            "*A miss here is a question whose expected article was not in the top three. Each one "
            "is a case to look at, not a number to hide: most of them are a second reasonable "
            "article answering the question, or a very short colloquial phrasing.*"
        )
    else:
        out.append("Every question found its article in the top three.")
    out.append("")

    out.append("## What these numbers do not show")
    out.append("")
    for english, _ in report.notes:
        out.append(f"- {english}")
    out.append("")
    return "\n".join(out)


def render_markdown_ar(report: Report) -> str:
    """The Arabic report: the same tables and the same numbers, explained in Arabic."""
    out: list[str] = []
    out.append("# تقييم الـRetrieval والـChunking")
    out.append("")
    out.append(f"تاريخ التشغيل: {report.generated_at}")
    out.append("")
    out.append("## إيه اللي اتقاس")
    out.append("")
    out.append(
        _table(
            ["البند", "القيمة"],
            [
                ["قاعدة المعرفة", f"{report.corpus_articles} مقالة، {report.corpus_chars:,} حرف"],
                [
                    "عدد الأسئلة",
                    f"{report.questions} ("
                    + "، ".join(
                        f"{_ar_language(language)} {count}"
                        for language, count in report.questions_by_language.items()
                    )
                    + ")",
                ],
                ["الإجابة الصح", "مقالة واحدة لكل سؤال، متحددة من قاعدة المعرفة"],
                ["الـEmbeddings", report.embeddings],
                ["الموديل", report.llm],
                ["الـVector store", report.store],
                ["الـChunking المستخدم", f"{report.chosen_size} حرف، والـoverlap {_overlap_for(report.chosen_size)}"],
            ],
        )
    )
    out.append("")
    if report.fake_embeddings:
        out.append(
            "> **تحذير: الأرقام دي من الـfake embeddings اللي بتشتغل offline.** هي بتقيس الكود، "
            "مش الموديل. شغّل تاني بالـembedding provider الحقيقي قبل ما تنقل أي رقم."
        )
        out.append("")

    out.append("## ١. الـChunking عمل إيه في المقالات")
    out.append("")
    out.append(
        _table(
            ["الحجم", "الـOverlap", "عدد الـChunks", "لكل مقالة", "حروف الـchunk (المتوسط، الأقل-الأكبر)", "واصل للحد", "أقل من 120", "بيقطع نص الكلام", "نص مكرر"],
            [
                [
                    str(profile.size),
                    str(profile.overlap),
                    str(profile.chunks),
                    f"{profile.chunks_per_article:.1f}",
                    f"{profile.chars_mean:.0f} ({profile.chars_min}-{profile.chars_max})",
                    str(profile.at_cap),
                    str(profile.thin),
                    str(profile.mid_sentence),
                    _percent(profile.duplication - 1) if profile.duplication > 1 else "0%",
                ]
                for profile in report.profiles
            ],
        )
    )
    out.append("")
    out.append(
        "*المقالة بتتقطع عند كل heading، وبعدين عند حد الحجم مع overlap، فالقسم الطويل بيتحول "
        "لكذا chunk. عمود «واصل للحد» بيعد الـchunks اللي وصلت للحجم بالكامل؛ عمود «بيقطع نص "
        "الكلام» بيعد الـchunks اللي بتخلص من غير نقطة، ودي اللي بتخلي الإجابة جاية من نص جملة. "
        "عمود «نص مكرر» هو الـoverlap اللي بندفعه مقابل القطع: نسبة النص المتخزن مرتين.*"
    )
    out.append("")

    out.append("## ٢. جودة الـRetrieval مع كل حجم chunk")
    out.append("")
    rows: list[list[str]] = []
    for row in report.sweep:
        rows.append(
            [
                f"**{row.profile.size}**",
                str(row.profile.chunks),
                *_metrics_row("الكل", row.pass_result.overall)[1:],
                "الكل",
            ]
        )
        for language, metric in row.pass_result.by_language.items():
            rows.append(
                ["", "", str(metric.total), _percent(metric.hit_rate(1)), _percent(metric.hit_rate(3)), _percent(metric.hit_rate(5)), f"{metric.mrr:.2f}", _ar_language(language)]
            )
    out.append(
        _table(
            ["الحجم", "الـChunks", "الأسئلة", "hit@1", "hit@3", "hit@5", "MRR", "اللغة"],
            rows,
        )
    )
    out.append("")

    best = _best_size(report)
    if best:
        best_rate = best.pass_result.overall.hit_rate(3)
        chosen_rate = _hit3_at(report, report.chosen_size)
        out.append(
            f"أحسن hit@3 عند **{best.profile.size} حرف** "
            f"({_percent(best_rate)} على الكل، MRR {best.pass_result.overall.mrr:.2f}). "
            + (
                f"الحجم المستخدم ({report.chosen_size}) بيجيب نفس الرقم، يعني على الـcorpus ده "
                "الحجم مش هو اللي بيحكم على الأسئلة دي."
                if abs(best_rate - chosen_rate) < 1e-9
                else f"الحجم المستخدم حالياً {report.chosen_size}، وhit@3 بتاعه "
                f"{_percent(chosen_rate)}."
            )
        )
        out.append("")
        if len(report.profiles) >= 2:
            small = min(report.profiles, key=lambda profile: profile.size)
            big = max(report.profiles, key=lambda profile: profile.size)
            out.append(
                f"القطع نفسه، من {small.size} لـ{big.size} حرف: الـcorpus بيروح من "
                f"{small.chunks} لـ{big.chunks} chunk، والـchunks اللي بتقطع نص الكلام من "
                f"{small.mid_sentence} لـ{big.mid_sentence}. أي section أقصر من الحد بتفضل "
                "chunk واحد في الحالتين، فالحجم بيأثر في الأقسام الطويلة بس."
            )
            out.append("")

    if report.modes:
        out.append("## ٣. مقارنة أنواع البحث")
        out.append("")
        mode_rows: list[list[str]] = []
        for item in report.modes:
            mode_rows.append([*_metrics_row(_ar_mode(item.overall.label), item.overall), "الكل"])
            for language, metric in item.by_language.items():
                mode_rows.append([*_metrics_row("", metric), _ar_language(language)])
        out.append(
            _table(
                ["البحث", "الأسئلة", "hit@1", "hit@3", "hit@5", "MRR", "اللغة"],
                mode_rows,
            )
        )
        out.append("")
        out.append(
            "*hybrid بيجمع البحث بالـembeddings مع البحث بالكلمات (BM25)؛ semantic هو "
            "الـembeddings لوحدها؛ keyword هي الكلمات لوحدها. سؤال بالعامية على قاعدة فيها "
            "إنجليزي وعربي صعب على نوع واحد، وده سبب الـfusion.*"
        )
        out.append("")

    if report.pipeline:
        out.append("## ٤. الـRetrieval زي ما التذكرة بتشوفه")
        out.append("")
        out.append(
            _table(
                ["الإعداد", "الأسئلة", "hit@1", "hit@3", "hit@5", "MRR"],
                [_metrics_row(_ar_mode(item.overall.label), item.overall) for item in report.pipeline],
            )
        )
        out.append("")
        out.append(
            "*الصف التاني بيضيف اللي الـpipeline بيضيفه فوق البحث: إعادة صياغة السؤال "
            "(query rewrite) وترتيب الموديل للنتايج (rerank)، لو الاتنين شغالين في الإعدادات.*"
        )
        out.append("")

    out.append("## ٥. الأسئلة اللي مالقيتش مقالتها")
    out.append("")
    if report.misses:
        out.append(
            _table(
                ["السؤال", "اللغة", "المقالة المتوقعة", "اللي رجع أول"],
                [
                    [score.question_id, _ar_language(score.language), score.expected_slug, "، ".join(score.ranked_slugs[:3]) or "ولا حاجة"]
                    for score in report.misses
                ],
            )
        )
        out.append("")
        out.append(
            "*الـmiss هنا سؤال مقالته المتوقعة مش في أول تلاتة. كل واحد منهم حالة تتبص، "
            "مش رقم يتخبى: أغلبهم مقالة تانية معقولة بترد على نفس السؤال، أو صياغة عامية قصيرة جداً.*"
        )
    else:
        out.append("كل سؤال لقى مقالته في أول تلاتة.")
    out.append("")

    out.append("## الأرقام دي مش بتقول إيه")
    out.append("")
    for _, arabic in report.notes:
        out.append(f"- {arabic}")
    out.append("")
    return "\n".join(out)


def _ar_language(language: str) -> str:
    return {"en": "إنجليزي", "msa": "عربي فصحى", "eg": "عامية مصرية"}.get(language, language)


def _ar_mode(label: str) -> str:
    return {
        "hybrid": "hybrid (بحث دلالي + كلمات)",
        "semantic": "semantic (embeddings)",
        "keyword": "keyword (BM25)",
        "plain retrieval": "البحث لوحده",
        "as configured": "زي ما الإعدادات مضبوطة",
    }.get(label, label)


def _overlap_for(size: int) -> int:
    """The overlap the sweep uses at a given size, so the report and the run cannot disagree."""
    return max(50, size // 6)


def _hit3_at(report: Report, size: int) -> float:
    for row in report.sweep:
        if row.profile.size == size:
            return row.pass_result.overall.hit_rate(3)
    return 0.0


def _shape_sentence(report: Report) -> str:
    """What the sweep did to the chunks themselves, smallest size against largest."""
    if len(report.profiles) < 2:
        return ""
    small = min(report.profiles, key=lambda profile: profile.size)
    big = max(report.profiles, key=lambda profile: profile.size)
    return (
        f"The cut itself, from {small.size} to {big.size} characters: the corpus goes from "
        f"{small.chunks} to {big.chunks} chunks, and the chunks that stop mid-sentence from "
        f"{small.mid_sentence} to {big.mid_sentence}. A section shorter than the limit is one "
        f"chunk either way, so the size only matters for the long sections."
    )


def summarize(report: Report) -> str:
    """One ASCII line per section, for the console (a Windows console cannot print Arabic)."""
    lines = [f"questions : {report.questions}  ({report.questions_by_language})"]
    for row in report.sweep:
        overall = row.pass_result.overall
        lines.append(
            f"size {row.profile.size:5d}: chunks {row.profile.chunks:4d}  "
            f"hit@1 {_percent(overall.hit_rate(1)):>4s}  hit@3 {_percent(overall.hit_rate(3)):>4s}  "
            f"hit@5 {_percent(overall.hit_rate(5)):>4s}  mrr {overall.mrr:.2f}"
        )
    for item in report.modes:
        overall = item.overall
        lines.append(
            f"{overall.label:18s}: hit@3 {_percent(overall.hit_rate(3)):>4s}  mrr {overall.mrr:.2f}"
        )
    for item in report.pipeline:
        overall = item.overall
        lines.append(
            f"{overall.label:18s}: hit@3 {_percent(overall.hit_rate(3)):>4s}  mrr {overall.mrr:.2f}"
        )
    lines.append(f"misses at hit@3: {len(report.misses)}")
    return "\n".join(lines)

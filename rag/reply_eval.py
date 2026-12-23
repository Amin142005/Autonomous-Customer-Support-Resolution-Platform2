"""P16: measure the reply the customer actually gets.

The retrieval evaluation asks whether the right article came back. This one asks the question after
it: is the message the customer receives about their problem, in their language, built from the
article, short enough to read, and free of the desk's own paperwork?

Every check here is mechanical and repeatable - no second model judging the first - so two runs on
the same model give the same numbers:

| Check | What it says |
|---|---|
| language | the reply is written in the language the customer wrote in |
| subject | the reply names at least one of the case's key terms (it is about the right thing) |
| grounded | the words of each step are in the article it retrieved, after the Arabic spelling is normalized |
| no_leak | no internal note, heading, citation or diagnosis wording reached the customer |
| short | at most ``MAX_REPLY_STEPS`` steps and ``MAX_REPLY_CHARS`` characters |
| cited | the run carries citations, all of them knowledge-base ones |
| no_money_claim | a reply that is not about money never says money was moved |

``scripts/eval_reply.py`` runs the tickets and hands the results here; this module holds the
scoring and the two reports so the tests can score a fixed reply without a model.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rag.text import normalize, stem

CASES_PATH = Path(__file__).resolve().parents[1] / "datasets" / "reply_cases.json"

LANGUAGES: tuple[str, ...] = ("en", "msa", "eg")
LANGUAGE_NAMES = {
    "en": "English",
    "msa": "Modern Standard Arabic (MSA)",
    "eg": "Egyptian Arabic",
}
ARABIC_LETTERS = re.compile(r"[\u0600-\u06ff]")
LATIN_LETTERS = re.compile(r"[A-Za-z]")
ARABIC_SHARE = 0.40  # below this the reply counts as written in Latin script
LIST_LINE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
# Names that mean the reply left the desk it is supposed to be working for.
OTHER_COMPANIES = ("clouddesk", "zendesk", "freshdesk", "intercom", "salesforce")
# A step counts as grounded when this much of its words are in the article it came from. 0.4 and
# not 0.6, because an Arabic reply paraphrases the article ("اقفل الكهربا" -> "افصل الراوتر عن
# الكهرباء") and the normalized words that survive are the content words, not the whole sentence.
GROUNDED_SHARE = 0.4
# A step needs this many words before it is worth comparing at all.
MIN_STEP_TOKENS = 3

# Wording that belongs to the desk, never to the customer.
INTERNAL_MARKERS = (
    "kb://",
    "internal note",
    "internal_notes",
    "probable causes",
    "troubleshooting steps",
    "diagnosis",
    "severity",
    "confidence",
    "الملاحظات الداخلية",
    "ملاحظات داخلية",
    "الأسباب المحتملة",
    "الخطوات المقترحة",
    "درجة الخطورة",
)
# Claims that money moved. A reply may only say this when the run really did it.
MONEY_CLAIMS = (
    "تم استرجاع",
    "تم رد المبلغ",
    "هيترجعلك",
    "تم إرجاع المبلغ",
    "refunded",
    "has been refunded",
    "we have refunded",
)

CHECK_NAMES = (
    "language",
    "subject",
    "grounded",
    "no_leak",
    "company",
    "short",
    "cited",
    "no_money_claim",
)
CHECK_LABELS = {
    "language": "Written in the customer's language",
    "subject": "About the right subject",
    "grounded": "Steps come from the article",
    "no_leak": "No internal wording",
    "company": "Names the right company",
    "short": "Short enough to read",
    "cited": "Carries knowledge-base citations",
    "no_money_claim": "No money claimed without an action",
}
CHECK_LABELS_AR = {
    "language": "الرد بلغة العميل",
    "subject": "الرد عن الموضوع الصح",
    "grounded": "الخطوات من المقالة",
    "no_leak": "مفيش كلام داخلي",
    "company": "باسم الشركة الصح",
    "short": "قصير يتقرأ",
    "cited": "فيه citations من الـknowledge base",
    "no_money_claim": "مفيش كلام عن فلوس اتحركت من غير إجراء",
}


# --------------------------------------------------------------------------------------------
# comparing words, not spellings
# --------------------------------------------------------------------------------------------
# Arabic diacritics (harakat), Quranic marks and tatweel: decoration on a word, never part of it.
ARABIC_MARKS = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
# One spelling per sound, so the same word written two ways is one word.
LETTER_FOLDS = str.maketrans(
    {
        "أ": "ا",  # alef with hamza above
        "إ": "ا",  # alef with hamza below
        "آ": "ا",  # alef with madda
        "ٱ": "ا",  # alef wasla
        "ة": "ه",  # taa marbuta
        "ى": "ي",  # alef maqsura
        "ؤ": "و",  # waw with hamza
        "ئ": "ي",  # yaa with hamza
    }
)
# Arabic-Indic and Eastern Arabic-Indic digits: ٣٠ and ۳۰ are 30.
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
WORD = re.compile(r"\w+", re.UNICODE)


def normalize_text(text: str) -> str:
    """One spelling for a whole text before any word is compared.

    Drops the diacritics and the tatweel, folds the hamza forms of alef, taa marbuta, alef maqsura,
    waw and yaa, drops a bare hamza (so الكهرباء and الكهربا are one word), turns Arabic-Indic digits
    into ASCII ones, and lowercases Latin. Nothing here knows about the desk or the model, so the
    same text always normalizes to the same string.
    """
    folded = ARABIC_MARKS.sub("", (text or "").lower())
    folded = folded.translate(LETTER_FOLDS).translate(ARABIC_DIGITS)
    return folded.replace("ء", "")


def _word_key(word: str) -> str:
    """One word in the form the comparison uses: normalized, no و/ال prefix, English suffix gone."""
    return stem(normalize(normalize_text(word)))


# Words that carry no grounding signal: Arabic function and politeness words and the English
# equivalents. One list, folded through the same pass as the text, so every spelling meets here.
GROUNDING_STOPWORDS = frozenset(
    _word_key(word)
    for word in """
    ثم عن من في على إلى الى مع أو او و لو إذا اذا أن ان التي الذي هذا هذه هو هي ذلك كان كانت
    لا ما يا قد كل بعد قبل بين حتى اي أي هل لم لن لكن كما به له فيه فيها مش ده دي دول كده بقى
    كمان يعني جدا اوي أوي اللي احنا هما انت انتي حضرتك بس أم ام بك لنا لك
    الرجاء يرجى برجاء تأكد تحقق قم لو سمحت فضلك
    a an and are as at be but by can do for from had has have how if in into is it its my no not
    of on or our so that the their them then there these they this to up was we were what when
    which who will with you your please kindly ensure make sure check
    """.split()  # noqa: SIM905 - one list a reader can take in at a glance
)


def grounding_tokens(text: str) -> list[str]:
    """The words a grounding comparison looks at: normalized, stopwords dropped, stems kept.

    The stopwords go because they say how a sentence is built, not what it is about: a step that
    opens with "الرجاء" or "ثم" is not more grounded for it.
    """
    tokens: list[str] = []
    for raw in WORD.findall(normalize_text(text)):
        key = _word_key(raw)
        if key and key not in GROUNDING_STOPWORDS:
            tokens.append(key)
    return tokens


# --------------------------------------------------------------------------------------------
# the cases
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ReplyCase:
    """One customer message and what a good reply must contain."""

    id: str
    language: str
    subject: str
    body: str
    expected_article: str
    must_mention: tuple[str, ...] = ()
    must_not_mention: tuple[str, ...] = ()

    @property
    def money(self) -> bool:
        """A money case is one where the customer asks for money back."""
        text = f"{self.subject} {self.body}"
        return any(word in text for word in ("فلوس", "استرجاع", "refund", "charged twice", "مرتين"))


def load_reply_cases(path: Path | None = None) -> list[ReplyCase]:
    source = Path(path) if path is not None else CASES_PATH
    rows = json.loads(source.read_text(encoding="utf-8"))
    cases: list[ReplyCase] = []
    seen: set[str] = set()
    for row in rows:
        missing = {"id", "language", "subject", "body", "expected_article"} - set(row)
        if missing:
            raise ValueError(f"{source.name}: {row.get('id', '?')} is missing {sorted(missing)}")
        if row["id"] in seen:
            raise ValueError(f"{source.name}: duplicate id {row['id']}")
        if row["language"] not in LANGUAGES:
            raise ValueError(f"{source.name}: {row['id']} has language {row['language']!r}")
        seen.add(row["id"])
        cases.append(
            ReplyCase(
                id=row["id"],
                language=row["language"],
                subject=row["subject"].strip(),
                body=row["body"].strip(),
                expected_article=row["expected_article"].strip(),
                must_mention=tuple(row.get("must_mention") or ()),
                must_not_mention=tuple(row.get("must_not_mention") or ()),
            )
        )
    if not cases:
        raise ValueError(f"{source.name}: no cases")
    return cases


# --------------------------------------------------------------------------------------------
# what one run produced
# --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ReplyRun:
    """Everything one ticket run produced that the checks need."""

    case_id: str
    language: str
    reply: str
    citations: tuple[str, ...] = ()
    retrieved_articles: tuple[str, ...] = ()
    article_text: str = ""
    status: str = ""
    error: str = ""


def reply_language(text: str) -> str:
    """``ar`` or ``en``, from the letters actually in the reply."""
    arabic = len(ARABIC_LETTERS.findall(text))
    latin = len(LATIN_LETTERS.findall(text))
    total = arabic + latin
    if not total:
        return "unknown"
    return "ar" if arabic / total >= ARABIC_SHARE else "en"


def steps_of(reply: str) -> list[str]:
    """The steps the reply sends: its numbered or bulleted lines, and nothing else.

    A reply that only asks the customer a question sends no steps, so there is nothing to ground and
    the grounding check passes on an empty list instead of failing a reply that never claimed a step.
    """
    return [
        LIST_LINE.sub("", line).strip()
        for line in reply.splitlines()
        if LIST_LINE.match(line) and LIST_LINE.sub("", line).strip()
    ]


def grounded_share(steps: Sequence[str], article_text: str) -> float:
    """The share of steps whose words are in the article the reply was built from.

    Both sides go through ``grounding_tokens`` first, so the comparison is between the words a
    sentence is made of and not between its spellings: the article's "اقفل الكهربا 30 ثانية" and a
    reply's "افصل الراوتر عن الكهرباء لمدة 30 ثانية" share their content words once the Arabic is
    normalized, even though almost no token is identical on the page.
    """
    pool = set(grounding_tokens(article_text))
    checked = [step for step in steps if len(grounding_tokens(step)) >= MIN_STEP_TOKENS]
    if not checked:
        return 1.0
    if not pool:
        return 0.0
    found = 0
    for step in checked:
        tokens = set(grounding_tokens(step))
        if len(tokens & pool) / len(tokens) >= GROUNDED_SHARE:
            found += 1
    return found / len(checked)


@dataclass(frozen=True)
class Checks:
    """The seven answers for one reply, and the numbers behind two of them."""

    case_id: str
    language: str
    values: Mapping[str, bool]
    grounded_share: float
    steps: int
    chars: int
    # Grounding only means something when the reply actually sent steps to ground.
    grounded_applicable: bool = True

    def passed(self, name: str) -> bool:
        return bool(self.values.get(name))

    def applicable(self, name: str) -> bool:
        """Whether this check can be scored on this reply at all."""
        return self.grounded_applicable if name == "grounded" else True

    @property
    def clean(self) -> bool:
        return all(self.values.get(name) for name in CHECK_NAMES)

    def failed(self) -> list[str]:
        return [name for name in CHECK_NAMES if not self.values.get(name)]


def evaluate(case: ReplyCase, run: ReplyRun, company: str = "") -> Checks:
    """Score one reply against its case. Every check is a fact about the text."""
    from agents.specialists.resolution import (
        MAX_REPLY_CHARS,
        MAX_REPLY_STEPS,
        count_list_lines,
    )

    reply = run.reply or ""
    lowered = reply.lower()
    arabic_reply = reply_language(reply) == "ar"
    wants_arabic = case.language in ("msa", "eg")
    steps = steps_of(reply)
    share = grounded_share(steps, run.article_text)

    values = {
        "language": bool(reply.strip()) and arabic_reply == wants_arabic,
        "subject": any(term.lower() in lowered for term in case.must_mention),
        "grounded": share >= 0.5,
        "no_leak": not any(marker.lower() in lowered for marker in INTERNAL_MARKERS)
        and not any(term.lower() in lowered for term in case.must_not_mention),
        "company": not any(
            name in lowered
            for name in OTHER_COMPANIES
            if name != company.strip().lower()
        ),
        "short": count_list_lines(reply) <= MAX_REPLY_STEPS and len(reply) <= MAX_REPLY_CHARS,
        # A reply that only asks the customer a question cites nothing and needs no citation.
        "cited": (bool(run.citations) and all(c.startswith("kb://") for c in run.citations))
        or not steps,
        "no_money_claim": case.money
        or not any(claim.lower() in lowered for claim in MONEY_CLAIMS),
    }
    return Checks(
        case_id=case.id,
        language=case.language,
        values=values,
        grounded_share=share,
        steps=len(steps),
        chars=len(reply),
        grounded_applicable=bool(steps) and bool(run.article_text),
    )


# --------------------------------------------------------------------------------------------
# the report
# --------------------------------------------------------------------------------------------
@dataclass
class ReplyReport:
    generated_at: str
    llm: str
    company: str
    cases: int
    by_language: dict[str, int]
    checks: list[Checks] = field(default_factory=list)
    runs: list[ReplyRun] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)
    fake_model: bool = False

    def scored(self, name: str) -> list[Checks]:
        """The checks that apply to this one: grounding skips a reply that sent no steps."""
        return [check for check in self.checks if check.applicable(name)]

    def passed(self, name: str) -> int:
        return sum(1 for check in self.scored(name) if check.passed(name))

    def rate(self, name: str) -> float:
        scored = self.scored(name)
        return self.passed(name) / len(scored) if scored else 0.0

    def clean_rate(self) -> float:
        return sum(1 for check in self.checks if check.clean) / len(self.checks) if self.checks else 0.0

    def by_language_rate(self, language: str) -> tuple[int, int]:
        group = [check for check in self.checks if check.language == language]
        return sum(1 for check in group if check.clean), len(group)

    def as_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "llm": self.llm,
            "company": self.company,
            "fake_model": self.fake_model,
            "cases": self.cases,
            "by_language": self.by_language,
            "checks": {
                name: {
                    "passed": self.passed(name),
                    "of": len(self.scored(name)),
                    "rate": round(self.rate(name), 4),
                }
                for name in CHECK_NAMES
            },
            "clean_replies": {
                "passed": sum(1 for check in self.checks if check.clean),
                "of": len(self.checks),
                "rate": round(self.clean_rate(), 4),
            },
            "per_case": [
                {
                    "id": check.case_id,
                    "language": check.language,
                    "failed": check.failed(),
                    "grounded_share": round(check.grounded_share, 3),
                    "steps": check.steps,
                    "chars": check.chars,
                }
                for check in self.checks
            ],
            "replies": [
                {
                    "id": run.case_id,
                    "status": run.status,
                    "error": run.error,
                    "reply": run.reply,
                    "citations": list(run.citations),
                    "retrieved": list(run.retrieved_articles),
                }
                for run in self.runs
            ],
            "notes": [english for english, _ in self.notes],
        }


def _percent(rate: float) -> str:
    return f"{rate * 100:.0f}%"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def _tick(value: bool) -> str:
    return "pass" if value else "FAIL"


def render_markdown(report: ReplyReport) -> str:
    out: list[str] = []
    out.append("# Reply quality evaluation")
    out.append("")
    out.append(f"Generated: {report.generated_at}")
    out.append("")
    out.append("## What was measured")
    out.append("")
    out.append(
        _table(
            ["Item", "Value"],
            [
                ["Company the desk plays", report.company],
                ["Model", report.llm],
                [
                    "Cases",
                    f"{report.cases} ("
                    + ", ".join(
                        f"{LANGUAGE_NAMES[language]} {count}"
                        for language, count in report.by_language.items()
                    )
                    + ")",
                ],
                ["How a case runs", "a new customer opens a ticket; the workflow answers it"],
                ["Database", "throwaway SQLite for the run; your own database is not touched"],
                ["Knowledge index", "built in memory for the run; your Qdrant collection is not touched"],
            ],
        )
    )
    out.append("")
    if report.fake_model:
        out.append(
            "> **Warning: the offline fake model answered these cases.** These numbers say the "
            "harness runs; they say nothing about the real model. Run again with the real provider "
            "before quoting anything."
        )
        out.append("")

    out.append("## 1. Every check, one line")
    out.append("")
    rows = []
    for name in CHECK_NAMES:
        scored = len(report.scored(name))
        rows.append(
            [
                CHECK_LABELS[name],
                f"{report.passed(name)}/{scored}" if scored else "not scored",
                _percent(report.rate(name)) if scored else "n/a",
            ]
        )
    out.append(_table(["Check", "Passed", "Rate"], rows))
    out.append("")
    grounded_scored = len(report.scored("grounded"))
    out.append(
        f"*The grounding check is scored on the {grounded_scored} replies that sent steps; a reply "
        "that only asks the customer a question has nothing to ground.*"
        if grounded_scored
        else "*No reply in this run sent steps, so the grounding check has nothing to score.*"
    )
    out.append("")
    out.append(
        f"**{sum(1 for check in report.checks if check.clean)} of {len(report.checks)} replies "
        f"({_percent(report.clean_rate())}) passed every check.**"
    )
    out.append("")
    out.append(
        "*Each check is a fact about the reply text, not a second model's opinion: the language is "
        "read from the letters, the words of each step are looked for in the article the run "
        "retrieved after the Arabic spelling is normalized (الكهرباء = الكهربا, ٣٠ = 30), the "
        "internal wording is matched against the desk's own headings, and the length is counted "
        "against the limits the code enforces.*"
    )
    out.append("")

    out.append("## 2. By language")
    out.append("")
    rows = []
    for language in LANGUAGES:
        passed, total = report.by_language_rate(language)
        if not total:
            continue
        rows.append([LANGUAGE_NAMES[language], str(total), f"{passed}/{total}", _percent(passed / total)])
    out.append(_table(["Language", "Cases", "Clean replies", "Rate"], rows))
    out.append("")

    out.append("## 3. Case by case")
    out.append("")
    rows = []
    for check in report.checks:
        run = next((item for item in report.runs if item.case_id == check.case_id), None)
        rows.append(
            [
                check.case_id,
                check.language,
                _percent(check.grounded_share) if check.grounded_applicable else "n/a",
                str(check.steps),
                str(check.chars),
                ", ".join(check.failed()) or "clean",
                (run.status if run else "") or "",
            ]
        )
    out.append(_table(["Case", "Lang", "Steps grounded", "Steps", "Chars", "Failed checks", "Run status"], rows))
    out.append("")

    out.append("## 4. The replies that failed, in full")
    out.append("")
    failures = [
        run
        for run in report.runs
        if next((check for check in report.checks if check.case_id == run.case_id), None)
        and not next(check for check in report.checks if check.case_id == run.case_id).clean
    ]
    if failures:
        for run in failures:
            check = next(item for item in report.checks if item.case_id == run.case_id)
            out.append(f"### {run.case_id} — failed: {', '.join(check.failed())}")
            out.append("")
            out.append(f"- retrieved: {', '.join(run.retrieved_articles) or 'nothing'}")
            out.append(f"- citations: {', '.join(run.citations) or 'none'}")
            out.append("")
            out.append("```")
            out.append(run.reply or "(no reply)")
            out.append("```")
            out.append("")
    else:
        out.append("No reply failed a check.")
        out.append("")

    out.append("## 5. One reply per language, as the customer received it")
    out.append("")
    for language in LANGUAGES:
        run = next(
            (
                item
                for item in report.runs
                if item.language == language
                and next((c for c in report.checks if c.case_id == item.case_id), None)
                and next(c for c in report.checks if c.case_id == item.case_id).clean
            ),
            None,
        )
        if run is None:
            continue
        out.append(f"### {LANGUAGE_NAMES[language]} — {run.case_id}")
        out.append("")
        out.append("```")
        out.append(run.reply)
        out.append("```")
        out.append("")

    out.append("## What these numbers do not show")
    out.append("")
    for english, _ in report.notes:
        out.append(f"- {english}")
    out.append("")
    return "\n".join(out)


def render_markdown_ar(report: ReplyReport) -> str:
    out: list[str] = []
    out.append("# تقييم جودة الرد")
    out.append("")
    out.append(f"تاريخ التشغيل: {report.generated_at}")
    out.append("")
    out.append("## إيه اللي اتقاس")
    out.append("")
    out.append(
        _table(
            ["البند", "القيمة"],
            [
                ["الشركة اللي بيمثلها الديسك", report.company],
                ["الموديل", report.llm],
                [
                    "عدد الحالات",
                    f"{report.cases} ("
                    + "، ".join(
                        f"{_ar_language(language)} {count}"
                        for language, count in report.by_language.items()
                    )
                    + ")",
                ],
                ["إزاي الحالة بتشتغل", "عميل جديد بيفتح تذكرة، والـworkflow بيرد عليها"],
                ["قاعدة البيانات", "SQLite مؤقتة للرن؛ قاعدتك مش بتتلمس"],
                ["الـKnowledge index", "بيتبني في الـmemory للرن؛ Qdrant عندك مش بيتلمس"],
            ],
        )
    )
    out.append("")
    if report.fake_model:
        out.append(
            "> **تحذير: الردود دي من الـfake model اللي بيشتغل offline.** الأرقام دي بتقول إن الأداة "
            "شغالة، مش إن الموديل الحقيقي كويس. شغّل تاني بالـprovider الحقيقي قبل ما تنقل أي رقم."
        )
        out.append("")

    out.append("## ١. كل فحص في سطر")
    out.append("")
    rows = []
    for name in CHECK_NAMES:
        scored = len(report.scored(name))
        rows.append(
            [
                CHECK_LABELS_AR[name],
                f"{report.passed(name)}/{scored}" if scored else "مش متقاس",
                _percent(report.rate(name)) if scored else "n/a",
            ]
        )
    out.append(_table(["الفحص", "عدّى", "النسبة"], rows))
    out.append("")
    grounded_scored = len(report.scored("grounded"))
    out.append(
        f"*فحص الـgrounding بيتحسب على الـ{grounded_scored} رد اللي بعتوا خطوات؛ الرد اللي بيسأل "
        "العميل سؤال مفيش خطوات يتقاس عليها.*"
        if grounded_scored
        else "*مفيش رد في الرن ده بعت خطوات، ففحص الـgrounding مش متقاس.*"
    )
    out.append("")
    out.append(
        f"**{sum(1 for check in report.checks if check.clean)} من {len(report.checks)} رد "
        f"({_percent(report.clean_rate())}) عدّى كل الفحوصات.**"
    )
    out.append("")
    out.append(
        "*كل فحص هنا حقيقة في نص الرد، مش رأي موديل تاني: اللغة بتتقري من الحروف، وكلام كل خطوة "
        "بيتدور في المقالة اللي الرن جابها بعد ما الإملاء العربي يتوحد (الكهرباء = الكهربا، ٣٠ = "
        "30)، والكلام الداخلي بيتقارن بعناوين الديسك نفسها، والطول بيتعد على الحدود اللي الكود نفسه "
        "بيفرضها.*"
    )
    out.append("")

    out.append("## ٢. حسب اللغة")
    out.append("")
    rows = []
    for language in LANGUAGES:
        passed, total = report.by_language_rate(language)
        if not total:
            continue
        rows.append([_ar_language(language), str(total), f"{passed}/{total}", _percent(passed / total)])
    out.append(_table(["اللغة", "الحالات", "ردود نضيفة", "النسبة"], rows))
    out.append("")

    out.append("## ٣. حالة بحالة")
    out.append("")
    rows = []
    for check in report.checks:
        run = next((item for item in report.runs if item.case_id == check.case_id), None)
        rows.append(
            [
                check.case_id,
                _ar_language(check.language),
                _percent(check.grounded_share) if check.grounded_applicable else "n/a",
                str(check.steps),
                str(check.chars),
                "، ".join(check.failed()) or "نضيف",
                (run.status if run else "") or "",
            ]
        )
    out.append(_table(["الحالة", "اللغة", "خطوات من المقالة", "خطوات", "حروف", "الفحوصات اللي وقعت", "حالة الرن"], rows))
    out.append("")

    out.append("## ٤. الردود اللي وقعت، بالنص")
    out.append("")
    failures = []
    for run in report.runs:
        check = next((item for item in report.checks if item.case_id == run.case_id), None)
        if check and not check.clean:
            failures.append((run, check))
    if failures:
        for run, check in failures:
            out.append(f"### {run.case_id} — وقع في: {', '.join(check.failed())}")
            out.append("")
            out.append(f"- المقالات اللي رجعت: {', '.join(run.retrieved_articles) or 'ولا حاجة'}")
            out.append(f"- الـcitations: {', '.join(run.citations) or 'مفيش'}")
            out.append("")
            out.append("```")
            out.append(run.reply or "(مفيش رد)")
            out.append("```")
            out.append("")
    else:
        out.append("مفيش رد وقع في أي فحص.")
        out.append("")

    out.append("## ٥. رد واحد من كل لغة، زي ما العميل استلمه")
    out.append("")
    for language in LANGUAGES:
        run = None
        for item in report.runs:
            check = next((c for c in report.checks if c.case_id == item.case_id), None)
            if item.language == language and check and check.clean:
                run = item
                break
        if run is None:
            continue
        out.append(f"### {_ar_language(language)} — {run.case_id}")
        out.append("")
        out.append("```")
        out.append(run.reply)
        out.append("```")
        out.append("")

    out.append("## الأرقام دي مش بتقول إيه")
    out.append("")
    for _, arabic in report.notes:
        out.append(f"- {arabic}")
    out.append("")
    return "\n".join(out)


def _ar_language(language: str) -> str:
    return {"en": "إنجليزي", "msa": "عربي فصحى", "eg": "عامية مصرية"}.get(language, language)


def summarize(report: ReplyReport) -> str:
    """ASCII console summary (a Windows console cannot print Arabic)."""
    lines = [
        f"cases    : {report.cases}  ({report.by_language})",
        (f"clean    : {sum(1 for c in report.checks if c.clean)}/{len(report.checks)} "
        f"({_percent(report.clean_rate())})"),
    ]
    for name in CHECK_NAMES:
        scored = len(report.scored(name))
        shown = _percent(report.rate(name)) if scored else "n/a"
        lines.append(f"{name:16s}: {shown:>4s}  ({report.passed(name)}/{scored})")
    return "\n".join(lines)


def default_notes() -> list[tuple[str, str]]:
    return [
        (
            ("This measures the reply, not the whole conversation: one customer message, one answer. "
            "A follow-up question inside the same ticket is a different test."),
            ("ده بيقيس الرد، مش المحادثة كلها: رسالة عميل واحدة ورد واحد. سؤال متابعة جوه نفس "
            "التذكرة اختبار تاني."),
        ),
        (
            ("The checks are mechanical on purpose. \"About the right subject\" means the reply names "
            "one of the case's key terms; it does not prove the answer is correct. Read the failed "
            "replies in section 4 and judge those yourself."),
            ("الفحوصات ميكانيكية بقصد. «عن الموضوع الصح» معناها إن الرد فيه واحد من كلمات الحالة "
            "الأساسية، مش إن الإجابة صح. اقرا الردود اللي وقعت في القسم ٤ واحكم بنفسك."),
        ),
        (
            ("The grounding check compares normalized words, not meanings: a step that rephrases the "
            "article in words the article never uses still scores zero, and a step that copies the "
            "article's words without being the right fix scores high. Read the failed replies in "
            "section 4 and judge those yourself."),
            ("فحص الـgrounding بيقارن كلمات بعد توحيد الإملاء، مش معاني: خطوة بتعيد صياغة المقالة "
            "بكلمات المقالة ما استخدمتهاش بتاخد صفر، وخطوة ناقلة كلام المقالة من غير ما تكون الحل "
            "الصح بتاخد درجة عالية. اقرا الردود اللي وقعت في القسم ٤ واحكم بنفسك."),
        ),
        (
            ("The cases are written by us in the customer's voice against the NileTel demo knowledge "
            "base, not sampled from real tickets."),
            ("الحالات مكتوبة بإيدينا بصيغة العميل على قاعدة معرفة NileTel الديمو، مش عينة من تذاكر "
            "حقيقية."),
        ),
        (
            ("One run per case: model replies vary between runs, so a case that passes here can fail "
            "on the next run. The number is a rate over these 25 cases, not a guarantee."),
            ("رن واحد لكل حالة: ردود الموديل بتختلف من رن لرن، فحالة عدّت هنا ممكن تقع في الرن اللي "
            "بعده. الرقم نسبة على الـ25 حالة دي، مش ضمان."),
        ),
    ]


def language_counts(cases: Iterable[ReplyCase]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for case in cases:
        counts[case.language] = counts.get(case.language, 0) + 1
    return counts

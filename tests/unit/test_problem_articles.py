"""0062: the knowledge base speaks in problems, and every problem has the same four parts.

A problem article answers four questions: what the customer says, what probably caused it, what to
do step by step, and when a person has to take over. Both languages carry all four, because a
customer who writes in English has to find the same article.
"""

import re
from pathlib import Path

KB = Path(__file__).resolve().parents[2] / "sample_data_niletel" / "knowledge_base"

EN_HEADINGS = [
    "## The problem (what the customer says)",
    "## Likely causes",
    "## Fix, step by step",
    "## When to escalate",
]
AR_HEADINGS = [
    "### المشكلة (بصياغة العميل)",
    "### الأسباب المحتملة",
    "### خطوات الحل بالترتيب",
    "### إمتى يتصعّد لموظف",
]

PROBLEM_FILES = sorted(KB.glob("problem-*.md"))


def test_there_are_ten_problem_articles():
    assert len(PROBLEM_FILES) == 10


def test_every_problem_article_has_the_four_parts_in_both_languages():
    for path in PROBLEM_FILES:
        text = path.read_text(encoding="utf-8")
        for heading in EN_HEADINGS + AR_HEADINGS:
            assert heading in text, f"{path.name} is missing {heading}"


def test_every_problem_article_quotes_the_customer_in_both_languages():
    """Symptom lines in the customer's own words, at least three per language."""
    for path in PROBLEM_FILES:
        text = path.read_text(encoding="utf-8")
        english = text.split("## The problem (what the customer says)")[1].split("## Likely causes")[0]
        arabic = text.split("### المشكلة (بصياغة العميل)")[1].split("### الأسباب المحتملة")[0]
        assert len([line for line in english.splitlines() if line.startswith("- ")]) >= 3, path.name
        assert len([line for line in arabic.splitlines() if line.startswith("- ")]) >= 3, path.name


def test_every_problem_article_has_numbered_steps_in_both_languages():
    for path in PROBLEM_FILES:
        text = path.read_text(encoding="utf-8")
        for heading in ("## Fix, step by step", "### خطوات الحل بالترتيب"):
            section = text.split(heading)[1]
            section = re.split(r"\n## |\n### ", section)[0]
            assert len(re.findall(r"^\d+\. ", section, flags=re.MULTILINE)) >= 3, f"{path.name}: {heading}"


def test_the_problem_articles_are_marked_as_problems():
    for path in PROBLEM_FILES:
        text = path.read_text(encoding="utf-8")
        assert "problem]" in text or "problem," in text, f"{path.name} has no problem tag"

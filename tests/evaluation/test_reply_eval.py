"""P16: the reply evaluation - the cases, the seven checks, and the two reports.

The checks are pure functions over a reply, so the whole scoring side is tested here without a
model. The runner (``scripts/eval_reply.py``) is exercised by hand against the offline model; what
the tests pin down is that a good reply passes, each bad habit fails its own check, and the report
says what happened.
"""

import pathlib

import pytest
from app.services.seed_service import load_article_files

from rag.reply_eval import (
    CHECK_LABELS,
    CHECK_NAMES,
    GROUNDED_SHARE,
    ReplyCase,
    ReplyReport,
    ReplyRun,
    default_notes,
    evaluate,
    grounded_share,
    grounding_tokens,
    language_counts,
    load_reply_cases,
    normalize_text,
    render_markdown,
    render_markdown_ar,
    reply_language,
    steps_of,
    summarize,
)

NILETEL = pathlib.Path(__file__).resolve().parents[2] / "sample_data_niletel"


@pytest.fixture(scope="module")
def articles() -> list[dict]:
    return load_article_files(NILETEL)


GOOD_AR = """أهلاً بيك. الخطوة الأولى إنك تفصل الراوتر من الكهربا وتستنى دقيقة.

- افصل كابل التليفون من الراوتر وشوف اللمبة بتعمل إيه
- راجع التوصيلات في العلبة اللي عند الباب
"""


def _case(**overrides) -> ReplyCase:
    base = {
        "id": "eg-x01",
        "language": "eg",
        "subject": "النت قاطع",
        "body": "النت قاطع من الصبح",
        "expected_article": "problem-no-internet",
        "must_mention": ("الراوتر", "الكابل", "الخط"),
        "must_not_mention": (),
    }
    base.update(overrides)
    return ReplyCase(**base)


def _run(reply: str, **overrides) -> ReplyRun:
    base = {
        "case_id": "eg-x01",
        "language": "eg",
        "reply": reply,
        "citations": ("kb://internet-outage-checks#arabic",),
        "retrieved_articles": ("problem-no-internet",),
        "article_text": (
            "افصل الراوتر من الكهربا واستنى دقيقة. "
            "افصل كابل التليفون من الراوتر وشوف اللمبة. "
            "راجع التوصيلات في العلبة اللي عند الباب."
        ),
        "status": "completed",
    }
    base.update(overrides)
    return ReplyRun(**base)


# --------------------------------------------------------------------------------------------
# the cases
# --------------------------------------------------------------------------------------------
def test_every_case_names_an_article_that_exists(articles):
    slugs = {article["slug"] for article in articles}
    cases = load_reply_cases()
    assert len(cases) >= 20
    for case in cases:
        assert case.expected_article in slugs, case.id


def test_the_cases_cover_the_three_languages_and_every_case_has_key_terms():
    cases = load_reply_cases()
    counts = language_counts(cases)
    assert counts["en"] >= 6 and counts["msa"] >= 6 and counts["eg"] >= 8, counts
    assert all(case.must_mention for case in cases)
    assert any(case.money for case in cases), "the money path must be exercised"


# --------------------------------------------------------------------------------------------
# reading the reply
# --------------------------------------------------------------------------------------------
def test_the_language_is_read_from_the_letters():
    assert reply_language("الراوتر محتاج ريستارت") == "ar"
    assert reply_language("Please restart your router") == "en"
    # An English template with the customer's Arabic sentence echoed in it is still English.
    assert reply_language("Hi, thanks for getting in touch about: النت بيقطع") == "en"
    assert reply_language("") == "unknown"


def test_steps_are_the_list_lines_and_nothing_else():
    assert len(steps_of(GOOD_AR)) == 2
    assert steps_of("مفيش خطوات هنا، بس سؤال: من امتى المشكلة؟") == []


def test_grounding_counts_the_steps_that_come_from_the_article():
    steps = steps_of(GOOD_AR)
    assert grounded_share(steps, _run(GOOD_AR).article_text) == 1.0
    invented = ["اتصل بخط ساخن 19999 واطلب رقم شكوى", "غيّر الباسورد من التطبيق"]
    assert grounded_share(invented, _run(GOOD_AR).article_text) == 0.0
    assert grounded_share([], "أي نص") == 1.0, "a reply with no steps has nothing to ground"


# --------------------------------------------------------------------------------------------
# the same words, written differently
# --------------------------------------------------------------------------------------------
# The article says "اقفل الكهربا 30 ثانية، شغّلها"; a real reply said the same instruction as
# "افصل الراوتر عن الكهرباء لمدة 30 ثانية ثم أعد تشغيله". Two spellings, one instruction, and the
# comparison has to see that or it scores a grounded reply at zero.
ROUTER_STEP = "افصل الراوتر عن الكهرباء لمدة 30 ثانية ثم أعد تشغيله."


@pytest.fixture(scope="module")
def router_article(articles) -> str:
    return next(
        article["body"] for article in articles if article["slug"] == "problem-red-light-on-router"
    )


def test_the_arabic_spelling_is_normalized_before_anything_is_compared():
    assert normalize_text("تأكّـد") == "تاكد", "diacritic and tatweel are decoration"
    assert normalize_text("الكهرباء") == "الكهربا", "a bare hamza is spelling"
    assert normalize_text("٣٠ ثانية ۳۰") == "30 ثانيه 30", "Arabic-Indic digits are 0-9"
    assert normalize_text("إعادة الأب إلى البيت") == "اعاده الاب الي البيت"
    assert normalize_text("Restart THE Router") == "restart the router"


def test_politeness_and_function_words_never_count_as_grounding():
    assert grounding_tokens("الرجاء ثم عن من في على إلى مع أو و إذا أن الذي هذا") == []
    assert grounding_tokens("please kindly make sure you then check the router") == ["router"]
    # A content word must survive the same pass, or a step loses its evidence.
    assert grounding_tokens("الكهرباء") == ["كهربا"]


def test_arabic_digits_read_as_the_same_number():
    assert grounding_tokens("٣٠ ثانية") == grounding_tokens("30 ثانية") == ["30", "ثانيه"]


def test_an_arabic_paraphrase_of_the_article_counts_as_grounded(router_article):
    assert grounded_share([ROUTER_STEP], router_article) == 1.0
    check = evaluate(
        _case(),
        _run(
            f"1. {ROUTER_STEP}",
            article_text=router_article,
            retrieved_articles=("problem-red-light-on-router",),
            citations=("kb://router-restart-and-setup#arabic",),
        ),
        company="NileTel",
    )
    assert check.passed("grounded"), check.grounded_share


def test_an_invented_step_is_still_not_grounded(router_article):
    invented = ["هنبعتلك فني بكرة", "هنعملك خصم على الفاتورة الجاية"]
    assert grounded_share(invented, router_article) == 0.0
    check = evaluate(
        _case(),
        _run(
            "1. هنبعتلك فني بكرة",
            article_text=router_article,
            retrieved_articles=("problem-red-light-on-router",),
            citations=("kb://router-restart-and-setup#arabic",),
        ),
        company="NileTel",
    )
    assert not check.passed("grounded")


def test_the_grounding_share_is_the_documented_one():
    assert GROUNDED_SHARE == 0.4


# --------------------------------------------------------------------------------------------
# the checks
# --------------------------------------------------------------------------------------------
def test_a_good_arabic_reply_passes_every_check():
    check = evaluate(_case(), _run(GOOD_AR), company="NileTel")
    assert check.clean, check.failed()


def test_an_english_reply_to_an_arabic_customer_fails_the_language_check():
    check = evaluate(
        _case(), _run("Please restart your router and check the cables."), company="NileTel"
    )
    assert "language" in check.failed()


def test_a_reply_about_something_else_fails_the_subject_check():
    reply = "أهلاً بيك. عرض الإنترنت الجديد متاح دلوقتي بسعر مميز."
    check = evaluate(_case(), _run(reply, citations=()), company="NileTel")
    assert "subject" in check.failed()


def test_internal_wording_never_reaches_the_customer():
    reply = GOOD_AR + "\nالخطوات المقترحة: تحويل للتذاكر\n"
    check = evaluate(_case(), _run(reply), company="NileTel")
    assert "no_leak" in check.failed()


def test_the_wrong_company_name_fails_the_company_check():
    reply = GOOD_AR + "\nمع تحيات CloudDesk Support\n"
    check = evaluate(_case(), _run(reply), company="NileTel")
    assert "company" in check.failed()


def test_a_long_reply_fails_the_short_check():
    reply = "أهلاً بيك.\n" + "\n".join(f"- خطوة رقم {number} في الراوتر" for number in range(1, 6))
    check = evaluate(_case(), _run(reply), company="NileTel")
    assert "short" in check.failed()


def test_an_uncited_reply_with_steps_fails_the_citation_check():
    check = evaluate(_case(), _run(GOOD_AR, citations=()), company="NileTel")
    assert "cited" in check.failed()


def test_a_clarifying_question_needs_no_citation():
    reply = "قول لي الخط بيعمل إيه: مفيش خدمة خالص ولا بيفصل؟"
    check = evaluate(_case(), _run(reply, citations=()), company="NileTel")
    assert "cited" not in check.failed()


def test_claiming_money_moved_without_an_action_fails():
    reply = GOOD_AR + "\nتم استرجاع المبلغ لحسابك.\n"
    check = evaluate(_case(), _run(reply), company="NileTel")
    assert "no_money_claim" in check.failed()


def test_a_money_case_may_talk_about_the_refund():
    case = _case(id="eg-x02", body="اتخصمت مرتين وعايز فلوسي ترجع", must_mention=("المبلغ",))
    reply = "المبلغ اللي اتخصم مرتين محتاج موافقة من فريق الفواتير قبل ما يترجع."
    check = evaluate(case, _run(reply), company="NileTel")
    assert "no_money_claim" not in check.failed()


# --------------------------------------------------------------------------------------------
# the report
# --------------------------------------------------------------------------------------------
def _report() -> ReplyReport:
    good = evaluate(_case(), _run(GOOD_AR), company="NileTel")
    bad = evaluate(
        _case(id="en-x01", language="en"),
        _run("Please restart your router.\n\nمع تحيات CloudDesk", case_id="en-x01", language="en"),
        company="NileTel",
    )
    return ReplyReport(
        generated_at="2026-12-17 10:00",
        llm="openai / test-model",
        company="NileTel",
        cases=2,
        by_language={"eg": 1, "en": 1},
        checks=[good, bad],
        runs=[
            _run(GOOD_AR),
            _run(
                "Please restart your router.\n\nمع تحيات CloudDesk",
                case_id="en-x01",
                language="en",
            ),
        ],
        notes=default_notes(),
    )


def test_the_english_report_has_every_check_and_names_the_failures():
    text = render_markdown(_report())
    assert "# Reply quality evaluation" in text
    assert "openai / test-model" in text
    for name in CHECK_NAMES:
        assert CHECK_LABELS[name] in text
    assert "en-x01" in text and "failed" in text
    assert "CloudDesk" in text, "the failed reply is shown in full, not just counted"
    assert "normalized" in text, "the grounding check is word overlap after normalization"


def test_the_arabic_report_says_the_same_thing_in_arabic():
    text = render_markdown_ar(_report())
    assert "تقييم جودة الرد" in text
    assert "الفحص" in text
    assert "en-x01" in text


def test_a_fake_model_run_is_stamped_with_a_warning():
    report = _report()
    report.fake_model = True
    assert "offline fake model" in render_markdown(report)
    assert "fake model" in render_markdown_ar(report)


def test_the_console_summary_is_ascii_and_shows_every_check():
    text = summarize(_report())
    text.encode("ascii")  # a Windows console cannot print Arabic
    for name in CHECK_NAMES:
        assert name in text

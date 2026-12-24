"""0048: ask one question when the ticket does not carry what we need to act.

A portal ticket that said only "عندي مشكلة في الفلوس" (I have a money problem) was answered with a
declined card and an insufficient balance, and the customer was told to pay another way. Nothing in
that reply came from the customer: retrieval returns an article for the category, the diagnosis is
built from it, and the reply from the diagnosis. The same shape applies to every category, not just
money: a one-line complaint about the internet gets a diagnosis of whichever fault article came back
first.

This module asks the customer instead. The model reads the message and says whether it carries what
we need; the per-category rules are the floor, so a message with no detail at all is asked about
even when the model waves it through. The question is the model's when it passes the checks below,
and ours when it does not, always in the customer's language. Nothing here names a cause, gives a
step, or promises a hand-over: those would be the guess we are trying to avoid.

0052: asking is the last resort, not the first move. A message that names the thing the retrieved
article is about ("نقل الرقم من شركة تانية", "لا أستطيع تسجيل الدخول إلى التطبيق", "أريد تركيب خط
جديد") is answered from that article, because the article is the detail we were missing. The line is
drawn on the customer's own words: two words that only name a topic ("عندي مشكلة في الفلوس",
"النت وحش") still get the question, because they do not say which article fits, and a message whose
words do match an article does not get one.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.core.llm import LLMError, call_structured
from app.schemas.common import Category
from app.schemas.workflow import EvidenceItem
from pydantic import BaseModel

from agents import rules
from agents.prompts import build_system, build_user
from rag.text import has_arabic, tokenize

DETAIL_PROMPT = (
    "Task: decide whether the customer's message says enough about what happened for the support "
    "desk to act, and if not, ask for it. Answer with enough_detail and, when it is false, one "
    "question. enough_detail is true when the message names the symptom: what broke, what was "
    "charged, which error, what they tried, since when. It is false when the message only names a "
    "topic (money, the internet, my account, a problem) without saying what actually happened, or "
    "asks us to guess. When it is false, write one short question in the customer's language that "
    "would give you what you need, offering the two or three things it could be so a one-word "
    "answer is enough. Never name a cause, never give a step, never mention an article, never "
    "promise a person will call back, never suggest a payment method, and never ask for a password, "
    "a card number or any credential. Do not repeat the customer's message back to them. A message "
    "that names what it is about - porting a number, installing a new line, signing in to the app, "
    "reading a bill - is enough: the article covers it, so answer from it instead of asking."
)

#: The question we ask when the model's own wording cannot be used: (English, Arabic).
QUESTIONS: dict[Category, tuple[str, str]] = {
    Category.BILLING: (
        (
            "I want to get this right, so tell me what happened: was a payment declined, were you "
            "charged more than you expected, or is something on your invoice unclear?"
        ),
        (
            "عايز أظبط الموضوع صح، فقول لي إيه اللي حصل بالظبط: الدفع اترفض؟ اتخصم منك مبلغ زيادة؟ "
            "ولا فيه حاجة في الفاتورة مش واضحة؟"
        ),
    ),
    Category.LOGIN_ISSUE: (
        (
            "Tell me what happens when you try to sign in: an error message, a password that is "
            "rejected, or a code that never arrives?"
        ),
        (
            "قول لي إيه اللي بيحصل لما تحاول تدخل: رسالة خطأ معينة، ولا الباسورد مرفوض، ولا الكود "
            "مش واصل؟"
        ),
    ),
    Category.API_FAILURE: (
        "What error do you get, and when does it happen: which call, and what comes back?",
        "إيه الخطأ اللي بيظهرلك، وبيحصل إمتى: أنهي نداء، والرد بيرجع إيه؟",
    ),
    Category.WORKSPACE_PERMISSIONS: (
        "Who needs access to what, and what do they see when they try?",
        "مين محتاج يدخل إيه، وبيظهرله إيه لما يحاول؟",
    ),
    Category.STORAGE_QUOTA: (
        (
            "What does it say about the space, and when did it start: a warning, a failed upload, "
            "or something else?"
        ),
        "بيقول إيه عن المساحة، وبدأ إمتى: تحذير، ولا رفع فشل، ولا حاجة تانية؟",
    ),
    Category.INTEGRATION: (
        "Which service are you connecting, and what happens when you try?",
        "بتحاول توصل أنهي خدمة، وبيحصل إيه لما تجرب؟",
    ),
    Category.FEATURE_REQUEST: (
        "What exactly would you like to do, and what for?",
        "عايز تعمل إيه بالظبط، وليه؟",
    ),
    Category.ACCOUNT: (
        "What do you need to do on the account, and what happens when you try?",
        "محتاج تعمل إيه في الحساب، وبيحصل إيه لما تجرب؟",
    ),
    Category.OTHER: (
        (
            "Tell me exactly what happens, and since when: an error, something that stopped "
            "working, or something that looks wrong?"
        ),
        "قول لي بيحصل إيه بالظبط ومن امتى: رسالة خطأ، ولا حاجة بقت مش شغالة، ولا حاجة شكلها غلط؟",
    ),
}

#: The line has a question of its own, because "the internet is bad" is a topic we can ask about
#: properly. It is not a ``Category``: the classifier files a line complaint under ``OTHER``.
NETWORK_QUESTION = (
    (
        "Tell me what the line is doing: no service at all, slow, or dropping and coming back? "
        "And since when?"
    ),
    "قول لي الخط بيعمل إيه: مفيش خدمة خالص، ولا بطيء، ولا بيفصل ويرجع؟ ومن امتى؟",
)

#: Which question fits when the classifier has no firm category: the message's own nouns say it.
#: Money first, then the line, then the account. Matching is on the stems, English and Arabic.
_TOPIC_QUESTIONS: tuple[tuple[re.Pattern[str], tuple[str, str]], ...] = (
    (
        re.compile(
            r"bill|invoic|payment|paid|charge|refund|money|card|balance|receipt|price|fee"
            r"|subscri|فاتور|فلوس|مبلغ|رصيد|كارت|كرت|دفع|استرجاع",
            re.IGNORECASE,
        ),
        QUESTIONS[Category.BILLING],
    ),
    (
        re.compile(
            r"internet|network|connection|wifi|signal|router|speed|outage|\bline\b"
            r"|النت|انترنت|شبكه|راوتر|واي فاي|تغطيه|\bالخط\b",
            re.IGNORECASE,
        ),
        NETWORK_QUESTION,
    ),
    (
        re.compile(
            r"account|profile|login|password|sign in|حساب|باسورد|دخول|بروفايل", re.IGNORECASE
        ),
        QUESTIONS[Category.LOGIN_ISSUE],
    ),
)

#: A question of ours must stay a question: no cause, no step, no promise, no credential.
_BANNED_IN_QUESTION = re.compile(
    r"فريق|موظف|تصعيد|هحوّل|هنحوّل|محفظه|محفظة|طريقه تانيه|طريقة تانية|فوري|كلمه السر|كلمة السر"
    r"|باسورد|رقم الكارت|\bteam\b|\bcolleague\b|escalat|hand (?:it |this )?over|wallet|fawry"
    r"|another (?:way|method)|password|card number|\bcvv\b|\botp\b",
    re.IGNORECASE,
)
MAX_QUESTION_CHARS = 300


class DetailRead(BaseModel):
    """What the model says about the newest customer message."""

    enough_detail: bool = True
    question: str = ""


#: A message must share at least this many content words with an article to count as covered by it.
#: Two words that only name a topic ("مشكلة", "فلوس") can never reach this, which is the point: they
#: do not say which article fits. Measured on the demo data: every vague probe shares one word at
#: most, and the three cases that were questioned by mistake share two or three.
MIN_SHARED_TOKENS = 2
MIN_COVER_RATIO = 0.35


def article_covers(text: str, evidence: Sequence[EvidenceItem]) -> bool:
    """True when the customer's own words are about what a retrieved article is about.

    Deterministic and lexical on purpose: the retrieval score is a rank fusion (about 1/60), not a
    similarity, so a threshold on it would mean nothing, and it would move with the embedding
    provider. Word overlap with the article's title and snippet says the article is on the subject
    the customer wrote about, which is what makes answering it not a guess.
    """
    terms = set(tokenize(text))
    if len(terms) < MIN_SHARED_TOKENS:
        return False
    for item in list(evidence)[:3]:
        article = set(tokenize(f"{item.title} {item.snippet}"))
        shared = terms & article
        if len(shared) >= MIN_SHARED_TOKENS and len(shared) / len(terms) >= MIN_COVER_RATIO:
            return True
    return False


#: The sign-off and everything under it ("Best regards," and the company line). DOTALL on purpose:
#: the block runs to the end of the reply, and leaving the company line behind made a question look
#: like it had a statement in it.
_SIGNATURE = re.compile(
    r"(?ism)^[ \t]*(?:(?:best|kind|warm)[ \t]+)?regards\b.*$|^[ \t]*sincerely\b.*$"
    r"|^[ \t]*مع تحياتنا.*$|^[ \t]*تحياتي.*$|^[ \t]*فريق[ \t].*$"
)
_GREETING = re.compile(r"(?im)^\s*(?:hi|hello|hey|dear)\b.*$|^\s*(?:أهلاً|أهلا|مرحبا|عزيزي)\b.*$")
_NUMBERED = re.compile(r"(?m)^\s*(?:\d+[.)]|[-*•])\s+\S")
_BOILERPLATE = re.compile(
    r"thanks for getting in touch|we can see you contacted|شكرا لتواصلك|شكراً لتواصلك|بنشكرك على تواصلك",
    re.IGNORECASE,
)


def asks_only(reply: str) -> bool:
    """True when the reply is a question and nothing else: no step, no statement.

    A reply that asks and also answers is left alone; a reply whose whole content is "هل تريد
    معرفة الإجراءات، مدة الانتقال، أم التكلفة؟" is the question we are trying to stop sending.
    """
    body = _SIGNATURE.sub("", reply or "")
    body = _GREETING.sub("", body)
    if _NUMBERED.search(body):
        return False
    parts = [part.strip() for part in re.split(r"(?<=[.!?؟])\s+", " ".join(body.split())) if part.strip()]
    substantive = [part for part in parts if not _BOILERPLATE.search(part)]
    if not substantive:
        return False
    return all(part.rstrip().endswith(("?", "؟")) for part in substantive)


def fixed_question(category: Category, *, arabic: bool = False) -> str:
    """Our own question for this category, in the customer's language."""
    english, arabic_text = QUESTIONS.get(category, QUESTIONS[Category.OTHER])
    return arabic_text if arabic else english


def question_for(category: Category, text: str, *, arabic: bool) -> str:
    """The question to ask, chosen by the topic when the classifier has no firm category.

    "I have a problem with my bill" is filed as ``OTHER`` without a model, and the generic
    question would read wrong for a bill. The nouns in the message pick the question instead.
    """
    if category is not Category.OTHER:
        return fixed_question(category, arabic=arabic)
    for pattern, (english, arabic_text) in _TOPIC_QUESTIONS:
        if pattern.search(text):
            return arabic_text if arabic else english
    return fixed_question(category, arabic=arabic)


def _arabic(subject: str, text: str) -> bool:
    """The question follows the language of the customer's newest message, like the hand-over does.

    The subject is only a fallback: a ticket opened with an Arabic subject can be carried on in
    English, and the question must then be English (0046, and the same reasoning here).
    """
    if has_arabic(text):
        return True
    if re.search(r"[A-Za-z]", text):
        return False
    return has_arabic(subject)


def usable_question(text: str) -> str:
    """The model's question when it is safe to send, otherwise an empty string."""
    clean = " ".join((text or "").split()).strip()
    if not clean or len(clean) > MAX_QUESTION_CHARS:
        return ""
    if _BANNED_IN_QUESTION.search(clean):
        return ""
    return clean


async def read_detail(
    *,
    subject: str,
    text: str,
    category: Category,
    first_name: str | None = None,
    evidence: Sequence[EvidenceItem] = (),
) -> tuple[bool, str]:
    """(enough_detail, question). The question is ready to send when enough_detail is false.

    Skipped entirely in three cases: a security case, which is escalated rather than questioned; a
    message that asks us something, which is answered rather than questioned; and a message the
    retrieved article covers, because then the article is the detail we were missing and the reply
    answers from it (0052).
    """
    ruled_on = f"{subject}\n{text}"
    if category is Category.SECURITY or rules.asks_an_answerable_question(ruled_on):
        return True, ""
    if evidence and article_covers(ruled_on, evidence):
        return True, ""
    arabic = _arabic(subject, text)
    fallback = question_for(category, ruled_on, arabic=arabic)
    has_symptom = rules.names_a_symptom(ruled_on)

    def offline() -> DetailRead:
        return DetailRead(enough_detail=has_symptom, question=fallback)

    who = f"Customer first name: {first_name}. " if first_name else ""
    facts = (
        f"{who}Category: {category.value}. "
        f"Reply language: {'Arabic' if arabic else 'English'}. "
        "The customer's own words follow."
    )
    try:
        result = await call_structured(
            DetailRead,
            system=build_system(DETAIL_PROMPT),
            user=build_user(subject, text, facts),
            offline=offline,
            agent="clarify",
        )
    except LLMError:  # a model that cannot answer must not become a 500 for the customer
        verdict = offline()
    else:
        verdict = result.output

    if not verdict.enough_detail:
        return False, usable_question(verdict.question) or fallback
    if not has_symptom:
        # The floor: whatever the model said, a message with no symptom at all is asked about.
        return False, fallback
    return True, ""

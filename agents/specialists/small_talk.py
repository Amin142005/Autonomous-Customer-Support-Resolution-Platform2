"""A follow-up that is not a new problem: a greeting, a thank you, or a question about us.

Running the whole diagnosis for "شكراً" or "انت اسمك ايه" answers the old problem again, because
every step of the pipeline is built from the ticket's issue. ``small_talk_kind`` recognises those
short messages and ``small_talk_reply`` writes the short answer in the customer's language, so the
workflow is not started for them at all.

A message that carries any request is never small talk, even when it also says "thanks": the
problem words are checked first, and a long message is never small talk.
"""

from __future__ import annotations

import re

from rag.text import has_arabic

#: Longer than this and it is a real message, whatever it starts with.
MAX_CHARS = 140

#: Something is broken, slow or not there. A question that names one of these is a problem; a
#: question about a plan or a bill is only a question (0039).
_FAULT = re.compile(
    r"\b(?:not working|doesn't work|does not work|stopped working|error|problem|issue|broken"
    r"|slow|down|offline|disconnected|no internet|fault)\b"
    r"|مش شغال|مش بيفتح|مش بيوصل|مش بترد|مش عارف|مشكلة|مشكله|عطل|فاصل|بيفصل|بطيء|بطي|واقف|باظ"
    r"|مقطوع|انقطاع",
    re.IGNORECASE,
)

#: Any of these means the customer is still asking for something. Checked first, so a message
#: that says "thanks, but the bill is still wrong" is a fault report, not a thank you.
_PROBLEM = re.compile(
    r"\b(?:not working|doesn't work|does not work|stopped working|error|problem|issue|broken"
    r"|slow|down|offline|disconnected|no internet|bill|billing|invoice|charged|charge|refund"
    r"|payment|pay|money|cost|price|credit|password|login|account|locked|blocked|stolen|fraud"
    r"|cancel|upgrade|downgrade|change|install|activate|transfer|move|complaint|complain"
    r"|help|fix|wrong|why|how|when|again)\b"
    r"|مش شغال|مش بيفتح|مش بيوصل|مش بترد|مش عارف|مشكلة|مشكله|عطل|فاصل|بيفصل|بطيء|بطي|واقف|غلط|باظ"
    r"|مقطوع|انقطاع"
    r"|عايز|عاوز|محتاج|محتاجه|استرجاع|استرداد|فاتورة|فاتوره|دفعت|دفع|فلوس|شحنت|شحن|رصيد"
    r"|باقة|باقه|الغاء|الغي|ألغي|اتلغى|الشبكة|النت|واي فاي|سرعة|مكالمات|رسايل|حسابي|اتقفل"
    r"|مسروق|اتسرق|نصب|شكوى|ازاي|إزاي|ليه|امتى|إمتى|بكام|امتى"
)

#: Order matters: "who are you" also contains no greeting, but "thanks, who are you" is identity.
_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "identity",
        re.compile(
            r"who are you|are you (?:a )?(?:bot|human|robot|person)|what(?:'s| is) your name"
            r"|who am i (?:talking|speaking) (?:to|with)"
            r"|اسمك|انت مين|أنت مين|إنت مين|مين انت|مين أنت|بوت|روبوت|بكلم مين|بتكلم مين"
            r"|من بتكلم|من بكلم|مين معايا"
        ),
    ),
    (
        "thanks",
        re.compile(r"\b(?:thanks|thank you|thx|appreciate it)\b|شكرا|شكراً|متشكر|تسلم|ميرسي"),
    ),
    (
        "greeting",
        re.compile(
            r"^(?:hi|hello|hey|good (?:morning|afternoon|evening)|السلام عليكم|اهلا|أهلا|مرحبا|هاي"
            r"|صباح الخير|مساء الخير)\b"
        ),
    ),
    (
        "closing",
        re.compile(
            r"^(?:bye|goodbye|see you|ok|okay|fine|all good|سلام|مع السلامة|تمام|ماشي|خلاص|تحت امرك)\b"
        ),
    ),
)

_IDENTITY = (
    (
        "I'm the support assistant: I read your ticket and suggest the steps that usually fix it. "
        "Anything that moves money is checked by a person."
    ),
    (
        "أنا مساعد الدعم الآلي: بقرا تيكتك وبقترح الخطوات اللي عادةً بتحل المشكلة، وأي حاجة بتصرف "
        "فلوس بتراجعها موظف بشري قبل ما تحصل."
    ),
)
_THANKS = (
    "You're welcome, {name}. I'm here whenever you need anything else.",
    "العفو {name}، أنا موجود لو احتجت أي حاجة تانية.",
)
_GREETING = (
    "Hello {name}, I'm the support assistant. Tell me what's happening and I'll take it from there.",
    "أهلاً {name}، أنا مساعد الدعم. اكتب لي المشكلة وأنا أتابعها معاك.",
)
_CLOSING = (
    "Any time, {name}. Open a new message here whenever something comes up.",
    "تحت أمرك {name}. ابعت رسالة هنا في أي وقت لو حصلت حاجة.",
)

_REPLIES: dict[str, tuple[str, str]] = {
    "identity": _IDENTITY,
    "thanks": _THANKS,
    "greeting": _GREETING,
    "closing": _CLOSING,
}


def mentions_a_problem(text: str) -> bool:
    """True when the message carries a fault, a money/account request or a request verb."""
    return bool(_PROBLEM.search(" ".join((text or "").split()).lower()))


def mentions_a_fault(text: str) -> bool:
    """True when something is broken, slow or not there - as opposed to a plan or a bill."""
    return bool(_FAULT.search(" ".join((text or "").split())))


def small_talk_kind(text: str) -> str | None:
    """The kind of small talk, or ``None`` when the message asks for something."""
    clean = " ".join((text or "").split()).strip(" .!?؟,،")
    if not clean or len(clean) > MAX_CHARS:
        return None
    if mentions_a_problem(clean):
        return None
    lowered = clean.lower()
    for kind, pattern in _KINDS:
        if pattern.search(lowered):
            return kind
    return None


def small_talk_reply(text: str, first_name: str | None = None) -> str | None:
    """A short answer in the message's own language, or ``None`` when this is not small talk."""
    kind = small_talk_kind(text)
    if kind is None:
        return None
    english, arabic = _REPLIES[kind]
    reply = arabic if has_arabic(text) else english
    return reply.format(name=(first_name or "").strip() or ("حضرتك" if has_arabic(text) else "there"))

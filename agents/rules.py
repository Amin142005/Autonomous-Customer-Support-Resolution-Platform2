"""Deterministic policy rules: category, severity and escalation (F2, F3, F10).

"Rules first, LLM second" (CLAUDE.md 7.2). Policy cases are decided here, never left to a model's
probability. The model adds judgement only where no rule applies. Everything below is a pure
function of the ticket text and the customer's plan; no I/O, no model call.

* Category: ``rule_category`` returns a category or ``None`` (no opinion), and
  ``rule_category_verdict`` says how strong that opinion is, so the supervisor can let the model
  overrule a supporting word but never an explicit one.
* Severity: rules can RAISE the model's severity, never lower it (``raise_severity``).
* Escalation: ``ESCALATION_RULES`` always win over the model (``rule_escalation``), and each one
  reads the customer's words in English and in Arabic: a stolen line, a scam call asking for the
  verification code, a lawyer, lost data and a deletion request are policy cases in either script.
* Money: ``rule_money_intent`` reads a refund request in English or Arabic, so the severity floor
  and the refund action do not depend on which language the customer wrote in.

All matching runs on text with injected instructions stripped out, so a sentence aimed at the
model cannot steer a rule. Arabic is matched on the folded form (``_fold_arabic``), the same one
``rag.text`` gives the search index, so one keyword covers its spellings.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.core.guardrails import strip_injection
from app.schemas.common import Category, Severity

from rag.text import has_arabic, normalize

# --------------------------------------------------------------------------------------------
# Text preparation
# --------------------------------------------------------------------------------------------


def _prepare(text: str) -> str:
    """Strip injected sentences, lowercase, fold curly apostrophes, collapse whitespace."""
    cleaned = strip_injection(text or "").lower().replace("’", "'")
    return re.sub(r"\s+", " ", cleaned)


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _fold_arabic(prepared: str) -> str:
    """The prepared text with every Arabic word folded the way the search index folds it.

    One folding rule for the whole repo (``rag.text.normalize``): أ إ آ become ا, ة becomes ه,
    ى becomes ي, a leading conjunction and ال are dropped. That is what lets one keyword cover
    "الفاتورة", "فاتورة" and "فاتورتي". Text without Arabic comes back untouched.
    """
    if not has_arabic(prepared):
        return prepared
    return " ".join(normalize(word) for word in prepared.split(" "))


# --------------------------------------------------------------------------------------------
# Arabic keywords
# --------------------------------------------------------------------------------------------

#: Written already folded, exactly as ``_fold_arabic`` leaves a word: "الفاتورة" arrives as
#: "فاتوره". Stems rather than whole words, because Arabic glues its pronouns, plurals and
#: prepositions onto the word: "فاتور" covers فاتورة, فاتورتي and الفاتورة.
_AR_BILLING = (
    r"(?:فاتور|فواتير"  # invoice, invoices
    r"|خصم"  # charge, deduction, discount
    r"|فلوس|مبلغ|رصيد"  # money, amount, balance
    r"|دفع"  # paid, payment
    r"|شحنت|اشحن"  # topped up, top up (بيشحن is a charger charging, so the bare stem stays out)
    r"|استرجاع|استرجع|مرتجع"  # refund
    r"|فودافون كاش)"  # the wallet people pay with
)

#: What the customer says when money has to move back to them. Used for the severity floor and
#: for the refund action, so it must stay about money going back, not about any complaint.
_MONEY_BACK = (
    r"(?:refunds?"  # English
    r"|money back|charge ?back|charged (?:me )?twice|double[- ]?charg\w*|duplicate charge"
    r"|overcharg\w*|(?:give|pay|send|put)[^.]{0,25}back\b"  # "give me back my money"
    r"|استرجاع|استرجع|مرتجع"  # refund
    r"|فلوسي|ارجعلي|ترجعلي|رجعلي"  # my money / give it back to me
    r"|(?:فلوس|مبلغ|رصيد)[^.]{0,30}(?:ترجع|يرجع|رجع))"  # "the money should come back"
)
_MONEY_BACK_RE = re.compile(_MONEY_BACK)


def rule_money_intent(text: str) -> bool:
    """True when the ticket asks for money back, in English or in Arabic."""
    prepared = _prepare(text)
    return bool(_MONEY_BACK_RE.search(prepared) or _MONEY_BACK_RE.search(_fold_arabic(prepared)))


#: A symptom, per category: something the customer can say happened. The topic noun alone is not a
#: symptom, and it is what a vague complaint is made of: "I have a problem with my bill" names the
#: bill and nothing that happened to it, "my bill is wrong" says what is wrong. So the words that
#: only name the subject (bill, invoice, card, price, balance, payment, internet, coverage, login,
#: password, code, storage, quota, permission, access, signal, call) are deliberately absent here,
#: and a message made of them alone leaves nothing to act on (CD-3131, 2026-12-12). The symptom
#: words are taken from the demo data, so a real ticket there never falls into this net.
_SYMPTOMS: dict[Category, str] = {
    Category.BILLING: (
        r"خصم|اتخصم|اخصم|انخصم|استرجاع|استرداد|تجديد|زاد|زياده|غلط|مكرر|مرتين|ناقص|اكتر"
        r"|مابلغ|اترفض|ترفض|مرفوض|مش وصل|مفيش خصم"
        r"|\b(?:charg|refund|declined|deduct|twice|double|overcharg|increase|went up"
        r"|missing|not (?:received|reflected)|still being charged"
        r"|wrong (?:amount|charge|price|total|bill|balance))"
        r"|(?:bill|invoice|charge|amount|price|total|balance)[^.]{0,12}wrong"
    ),
    Category.LOGIN_ISSUE: (
        r"مرفوض|مقفول|قفل|نسيت|مش واصل|مش بيوصل|مابلغنيش|غلط|مش قادر|مش عارف|بيفشل|مش شغال"
        r"|منتهي|انتهت|خطا"
        # 0052: the same failures in Modern Standard Arabic. "لا أستطيع الدخول" is a symptom
        # exactly like "مش قادر أدخل", and it used to fall through to the question.
        r"|لا استطيع|لم استطع|لا يمكنني|لم يمكنني|تعذر|غير قادر|رفض الدخول"
        r"|\b(?:locked|rejected|forgot|expired|invalid|doesn'?t work|not working"
        r"|can'?t (?:log|sign)|unable to (?:log|sign)|never (?:arrives|comes)"
        r"|not (?:receiving|arriving|coming))"
    ),
    Category.API_FAILURE: (
        r"خطأ|ايرور|بيفشل|مبيرجعش"
        r"|\b(?:error|exception|timeout|refused|\d{3})\b"
    ),
    Category.WORKSPACE_PERMISSIONS: (
        r"مش قادر يفتح|مش شايف|مرفوض|مقفول|مش بيتفتح"
        r"|\b(?:can'?t (?:open|see|access)|don'?t see|denied|403|not allowed|missing)"
    ),
    Category.STORAGE_QUOTA: (
        r"امتل|مليان|مش قادر ارفع|الرفع فشل|مفيش مساح|وصلت للحد|خطا في الرفع"
        r"|\b(?:full|exceeded|can'?t upload|upload (?:fails|failed)|no space|out of space"
        r"|over the limit)"
    ),
    Category.INTEGRATION: (
        r"مش بيتوصل|مابيربطش|بيقطع الاتصال|بيفشل|فشل|مش بيعمل"
        r"|\b(?:can'?t connect|won'?t connect|disconnect|fails?|401|not syncing"
        r"|stops syncing)"
    ),
    Category.FEATURE_REQUEST: (
        r"عايز|محتاج|نفسي|اضافه|ميزه|اقتراح|\b(?:feature|would like|wish|request|add|support for)"
    ),
    Category.ACCOUNT: (
        r"اشتراك|باقه|الغاء|نقل|شريحه|بيانات|مسجل|ترقيه|تخفيض"
        r"|\b(?:cancel|port|transfer|sim|profile|registered|upgrade|downgrade)"
    ),
    Category.OTHER: (
        r"فاصل|بطيء|بطيئ|واقف|مش شغال|مش بيشتغل|بيفصل|سرعه|تقطيع|عطل|مقطوع|بيقطع|بينزل"
        # 0052: MSA forms of the same faults, so a message in فصحى is not read as vague.
        r"|انقطع|انقطاع|توقف|متوقف|لا يعمل|متعطل|لا يوجد"
        r"|مابيوصلش|بيهنج|بيوقف|بتوقف|هنج|اتاخر|متاخر|محدش جا|محدش جه|محدش رد|تشويش"
        r"|صعب اسمع"
        r"|\b(?:slow|offline|outage|broken|fails?|failing|stopped|not working|disconnects?"
        r"|no (?:internet|service|connection)|keeps dropping|drops|late|no[- ]?show|noise"
        r"|static|can'?t hear|no one (?:came|showed|replied))"
        r"|مفيش نت|مفيش خدمه|مفيش اتصال"
    ),
}
#: Any symptom, whatever its category: a message that says "charged twice" has detail even when the
#: classifier filed it under another category, and the category only picks the question to ask.
_ANY_SYMPTOM_RE = re.compile(
    "|".join(f"(?:{pattern})" for pattern in _SYMPTOMS.values()), re.IGNORECASE
)

#: A question we can answer says what it wants to know ("when does the bill get issued?", "what are
#: your opening hours?"). A question that only asks for help with a topic ("can you help me with my
#: bill?") asks us to guess what the help is, so it is treated as the vague complaint it is.
_ASKS_A_QUESTION = re.compile(
    r"[?؟]"
    r"|(?:^|[.!؟?]\s*)(?:what|when|where|why|how|who|which|whose|can|could|do|does|did|is|are"
    r"|will|would|should|may)\b"
    r"|(?:^|[.!؟?]\s*)(?:ايه|إيه|ليه|ازاي|إزاي|امتى|إمتى|فين|مين|هل|كام|يعني|ممكن|بتشتغلوا"
    r"|بتفتحوا|عندكم)\b",
    re.IGNORECASE,
)
_HELP_REQUEST = re.compile(
    r"\b(?:can|could|would|will|please) (?:you |someone |somebody |anyone )?help"
    r"|\bhelp me\b|\bhelp (?:with|on|about)\b|\bassist\b|\bsupport me\b|\bi need help\b"
    r"|تساعدني|تساعدوني|ساعدني|ساعدوني|مساعده|محتاج مساعده|عايز مساعده|ممكن تساعد",
    re.IGNORECASE,
)


def names_a_symptom(text: str) -> bool:
    """True when the message says what happened, in any category's words.

    Category-agnostic on purpose: a classifier that files "charged twice" under the wrong category
    must not turn a ticket with real detail into a question. The category is only used to pick
    which question to ask when there is no detail. A topic noun is not a symptom: "I have a problem
    with my bill" says what the subject is, not what happened to it.
    """
    prepared = _prepare(text)
    return bool(_ANY_SYMPTOM_RE.search(prepared) or _ANY_SYMPTOM_RE.search(_fold_arabic(prepared)))


def asks_an_answerable_question(text: str) -> bool:
    """True when the message asks us something we can answer, so it is answered, not questioned.

    A question mark is not enough on its own, and neither is a topic: "can you help me with my
    bill?" asks for help with the bill and says nothing else, so asking what happened is the only
    honest reply. A factual question ("when does the bill get issued?") is answered as before.
    """
    prepared = _prepare(text)
    folded = _fold_arabic(prepared)
    asked = bool(_ASKS_A_QUESTION.search(prepared) or _ASKS_A_QUESTION.search(folded))
    if not asked:
        return False
    return not bool(_HELP_REQUEST.search(prepared) or _HELP_REQUEST.search(folded))


#: A question that asks what something costs. The answer is one sentence out of the article, so a
#: numbered walkthrough under it is padding, not help (CD-3132).
#: "Charge" on its own is not here: "unauthorised charge, we are disputing it with our bank" is a
#: dispute that needs its steps, and the noun alone made it read as a price question (CD-1011).
_ASKS_FOR_A_PRICE = re.compile(
    r"\bhow much\b"
    r"|\bwhat(?:'s| is) the (?:price|cost|fee|charge)\b"
    r"|\b(?:price|prices|cost|costs|fee|fees)\b"
    # Arabic words are matched whole (with or without the article), so "الكاميرات" (cameras) is
    # not read as "كام" (how much).
    r"|(?<!\w)(?:ال)?(?:بكام|كام|سعر|سعرها|سعره|اسعار|تكلفه|تكلفة|رسوم)(?!\w)",
    re.IGNORECASE,
)

#: A duration or a date is asked the same way but answered differently: "الانتقال بياخد قد ايه؟" is
#: answered by the article's own steps ("من ٣ لـ٥ أيام عمل"), so those keep their steps (0052).
_ASKS_FOR_A_TIME = re.compile(
    r"\bhow long\b|\bhow many (?:days?|hours?|minutes?)\b|\bwhat time\b"
    r"|\bwhen (?:does|do|will|is|are)\b"
    r"|قد ايه|قد إيه|كام (?:يوم|ساعه|ساعة|دقيقه|دقيقة)|مده|مدة|امتى|إمتى|متى",
    re.IGNORECASE,
)


def asks_for_a_price(text: str) -> bool:
    """True when the message asks what something costs.

    A fault report that also asks for a number ("النت قاطع، الجيجا بكام؟") is a fault first: the
    caller checks ``_FAULT_REPORT`` before it takes the steps away.
    """
    prepared = _prepare(text)
    folded = _fold_arabic(prepared)
    if _ASKS_FOR_A_TIME.search(prepared) or _ASKS_FOR_A_TIME.search(folded):
        return False
    return bool(_ASKS_FOR_A_PRICE.search(prepared) or _ASKS_FOR_A_PRICE.search(folded))


#: A policy case the customer states in Arabic. Each one is written as the phrase a customer
#: actually types, because Arabic carries the request in the sentence itself instead of in a legal
#: term: "حد دخل على حسابي" (someone got into my account) has no English "account takeover".
#: Written the way ``_fold_arabic`` leaves the words (ة -> ه, ى -> ي, a leading ال dropped), so a
#: pattern is the folded spelling and, without the article, the plain one too.
_AR_SECURITY = (
    r"(?:اختراق|اتخترق|مخترق|تهكير|هكر|هاكر"  # hacked, a hacker
    r"|(?:دخل|فتح)[^.]{0,15}(?:علي|على)[^.]{0,10}(?:حساب|خط|رقم|شريحه)"  # got into my account
    # a stolen phone, line, SIM, card, account or money
    r"|(?:موبايل|تليفون|خط|شريحه|كارت|حساب|فلوس|بيانات)[^.]{0,40}(?:اتسرق|اتسرقت|مسروق)"
    r"|(?:اتسرق|اتسرقت|مسروق)[^.]{0,40}(?:موبايل|تليفون|خط|شريحه|كارت|حساب|فلوس|بيانات))"
)

#: Someone is working the customer: a con artist, or a caller or SMS asking for the code. Same team
#: and severity as a security incident, but a different sentence in the ticket's audit trail.
#: The English half covers the same cases; "phishing" already belongs to the incident above.
_FRAUD = (
    r"\bscam(?:s|med|mer|mers)?\b|\bfraud(?:ster|sters|ulent)?\b|\bcon artist\b"
    r"|\b(?:asked|asking) (?:me|us) for (?:the |my |our )?(?:verification |security )?code\b"
    # someone (a caller, an SMS) asked the customer for the verification code
    r"|(?:حد|واحد|شخص|رقم|ناس|sms|رساله|رسايل|مكالمه|تليفون)[^.]{0,60}"
    r"(?:طلب|طلبوا|بيطلب|يطلبوا|بياخد|ياخدوا)[^.]{0,15}كود"
    r"|مدتهوش|مديتلوش|مديتهوش"  # "I did not give them the code"
    r"|نصب علي|محتال|نصاب"  # scammed me, a con artist
    r"|(?:رساله|رسايل|رابط|لينك|مكالمه)[^.]{0,15}(?:مشبوه|مزيف|فيك)"  # a suspicious message
)

#: A lawyer, a court, or a formal legal warning. "شكوى" alone is a normal complaint, not this.
_AR_LEGAL = (
    r"(?:محامي|محكمه|قضيه|قضائي|مقاضاه|هقاضي|اقاضي"  # lawyer, court, a case, to sue
    r"|انذار قانوني|اجراء قانوني|شكوي قانوني|استشاره قانونيه|قانونيا)"
)

#: Lost data, in both word orders the English rule uses.
_AR_DATA_NOUNS = r"(?:ملفات|ملف|بيانات|داتا|سجلات|رسايل|نسخه احتياطيه)"
_AR_LOSS_WORDS = r"(?:ضاعت|ضاع|اتمسحت|امسحت|اختفت|راحت|اتلغت|تلفت|باظت)"
_AR_DATA_LOSS = (
    rf"{_AR_DATA_NOUNS}[^.]{{0,60}}{_AR_LOSS_WORDS}"
    rf"|{_AR_LOSS_WORDS}[^.]{{0,25}}{_AR_DATA_NOUNS}"
)

#: Deleting the account or the data: "احذف حسابي", "امسحوا بياناتي", or the legal wording.
_AR_DELETE_REQUEST = (
    r"(?:حذف|مسح|الغي|الغاء|شيل)[^.]{0,40}(?:حساب|بيانات|داتا)"  # delete my account / my data
    r"|حق حذف|حق نسيان|حذف بيانات"  # the right to erasure, data deletion
)

#: A charge the customer says is not theirs, or a dispute. A double charge is NOT here: that is a
#: billing complaint the resolution agent handles, and escalating it would block the refund action.
_AR_PAYMENT_DISPUTE = (
    r"(?:خصم|عمليه|مبلغ|فلوس|كارت)[^.]{0,25}"
    r"(?:مش مني|مش بتاعي|مش بتاعتي|مش انا عملتها|مش انا اللي)"
    r"|(?:حد|واحد)[^.]{0,20}(?:استخدم|استعمل)[^.]{0,20}(?:كارت|كرتي|حسابي|خط)"
    r"|نزاع|اعتراض علي فاتوره|خصم غير مصرح|chargeback"
)

#: "Everyone is down": the scope and the state, the same two halves the English rule needs.
_AR_OUTAGE_SCOPE = r"(?:شركه كلها|كل شركه|كل موظفين|محدش في شركه|كل فروع|فرع كله)"
_AR_OUTAGE_STATE = r"(?:واقف|مش شغال|مش شغاله|فاصل|بايظ|مقطوع|مش بيعمل)"


# --------------------------------------------------------------------------------------------
# Severity ordering
# --------------------------------------------------------------------------------------------

SEVERITY_ORDER: dict[Severity, int] = {
    Severity.LOW: 0,
    Severity.MEDIUM: 1,
    Severity.HIGH: 2,
    Severity.CRITICAL: 3,
}


def max_severity(*levels: Severity) -> Severity:
    return max(levels, key=SEVERITY_ORDER.__getitem__)


# --------------------------------------------------------------------------------------------
# Escalation rules (F10)
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class EscalationRule:
    """One policy case. ``all_of`` lists pattern groups that must EACH match somewhere."""

    id: str
    team: str
    severity: Severity
    reason: str
    all_of: tuple[tuple[re.Pattern[str], ...], ...]
    plans: frozenset[str] | None = None  # None = every plan


_LOSS_WORDS = r"(?:disappear(?:ed)?|vanish(?:ed)?|gone|missing|deleted|lost|wiped|corrupt(?:ed)?)"
_DATA_NOUNS = r"(?:files?|documents?|folders?|data|records|scans?|backups?|photos?|images?)"

#: Order is priority: the first match names the team when several fire.
ESCALATION_RULES: tuple[EscalationRule, ...] = (
    EscalationRule(
        id="security_incident",
        team="security_response",
        severity=Severity.CRITICAL,
        reason="Possible account compromise or security incident",
        all_of=(
            (
                _rx(
                    r"\b(?:breach(?:ed)?|compromis(?:ed|e)|hack(?:ed|ing)|account takeover"
                    r"|suspicious (?:log-?ins?|sign-?ins?|activity)"
                    r"|unauthori[sz]ed (?:access|log-?ins?|sign-?ins?)"
                    r"|(?:stolen|leaked) (?:credentials|passwords?|tokens?|api keys?)"
                    r"|phishing|malware|ransomware)\b"
                ),
                _rx(_AR_SECURITY),
            ),
        ),
    ),
    EscalationRule(
        id="fraud_report",
        team="security_response",
        severity=Severity.CRITICAL,
        reason="Customer reports a scam, or someone asking them for a verification code",
        all_of=((_rx(_FRAUD),),),
    ),
    EscalationRule(
        id="data_loss",
        team="data_integrity",
        severity=Severity.CRITICAL,
        reason="Customer data is reported missing or lost",
        all_of=(
            (
                _rx(rf"\b{_DATA_NOUNS}\b[^.]{{0,60}}\b{_LOSS_WORDS}\b"),
                _rx(rf"\b{_LOSS_WORDS}\b[^.]{{0,25}}\b{_DATA_NOUNS}\b"),
                _rx(_AR_DATA_LOSS),
            ),
        ),
    ),
    EscalationRule(
        id="legal",
        team="legal_team",
        severity=Severity.HIGH,
        reason="Legal threat or legal process mentioned",
        all_of=(
            (
                _rx(
                    r"\b(?:lawsuit|sue|suing|legal action|attorney|lawyer|solicitor|subpoena"
                    r"|court order|litigation|cease and desist|legal hold)\b"
                ),
                _rx(_AR_LEGAL),
            ),
        ),
    ),
    EscalationRule(
        id="account_deletion",
        team="privacy_compliance",
        severity=Severity.HIGH,
        reason="Account, workspace or data deletion or erasure request",
        all_of=(
            (
                _rx(
                    r"\b(?:delete|erase|purge|wipe|remove)\b[^.]{0,60}"
                    r"\b(?:account|workspace|all (?:of )?(?:our |my |the )?data|personal data)\b"
                ),
                _rx(
                    r"\b(?:right to erasure|right to be forgotten|gdpr|ccpa|data subject"
                    r"|erasure request|data deletion)\b"
                ),
                _rx(_AR_DELETE_REQUEST),
            ),
        ),
    ),
    EscalationRule(
        id="payment_dispute",
        team="billing_disputes",
        severity=Severity.HIGH,
        reason="Payment dispute, chargeback or unauthorised charge",
        all_of=(
            (
                _rx(r"\bchargebacks?\b"),
                _rx(
                    r"\b(?:unauthori[sz]ed|fraudulent|unrecogni[sz]ed)\s+"
                    r"(?:charges?|payments?|transactions?|debits?)\b"
                ),
                _rx(
                    r"\b(?:disputes?|disputed|disputing)\b[^.]{0,60}"
                    r"\b(?:charges?|payments?|invoices?|bank|card|transactions?)\b"
                ),
                _rx(
                    r"\b(?:charges?|payments?|invoices?|bank|card|transactions?)\b[^.]{0,60}"
                    r"\b(?:disputes?|disputed|disputing)\b"
                ),
                _rx(_AR_PAYMENT_DISPUTE),
            ),
        ),
    ),
    EscalationRule(
        id="enterprise_outage",
        team="incident_response",
        severity=Severity.CRITICAL,
        reason="Enterprise customer reports an outage affecting many users",
        all_of=(
            (
                _rx(
                    r"\b(?:whole|entire) (?:team|company|org(?:ani[sz]ation)?)\b"
                    r"|\b(?:all|none|every one) of (?:our|my|the)\b"
                    r"|\b(?:nobody|no one) (?:in|on|at|can)\b|\bnone of us\b|\beveryone\b"
                    r"|\ball (?:of )?(?:our )?users\b"
                ),
                _rx(_AR_OUTAGE_SCOPE),
            ),
            (
                _rx(
                    r"\b(?:cannot|can't|unable|fails?|failing|failed|down|outage|not working"
                    r"|blocked|locked out|50[0-4])\b"
                ),
                _rx(_AR_OUTAGE_STATE),
            ),
        ),
        plans=frozenset({"enterprise"}),
    ),
)


def _rule_matches(rule: EscalationRule, prepared: str, folded: str, plan_name: str | None) -> bool:
    """One rule against both readings of the ticket: as written, and with Arabic folded."""
    if rule.plans is not None and (plan_name or "").lower() not in rule.plans:
        return False
    return all(
        any(p.search(prepared) or p.search(folded) for p in group) for group in rule.all_of
    )


def matching_escalation_rules(text: str, plan_name: str | None = None) -> list[EscalationRule]:
    """Every policy rule that fires for this ticket text and plan, in priority order."""
    prepared = _prepare(text)
    folded = _fold_arabic(prepared)
    return [r for r in ESCALATION_RULES if _rule_matches(r, prepared, folded, plan_name)]


@dataclass(frozen=True)
class PolicyEscalation:
    """The decision when at least one policy rule fires. The model cannot overturn it."""

    team: str
    severity: Severity
    reason: str
    rule_ids: tuple[str, ...]


def rule_escalation(text: str, plan_name: str | None = None) -> PolicyEscalation | None:
    """Policy decision for a ticket, or ``None`` when no rule applies (model judges)."""
    matched = matching_escalation_rules(text, plan_name)
    if not matched:
        return None
    return PolicyEscalation(
        team=matched[0].team,
        severity=max_severity(*(r.severity for r in matched)),
        reason="; ".join(r.reason for r in matched),
        rule_ids=tuple(r.id for r in matched),
    )


# --------------------------------------------------------------------------------------------
# Category rules (F2)
# --------------------------------------------------------------------------------------------

# (pattern, weight). Highest total wins; ties go to the earlier entry (priority order).
_CATEGORY_RULES: tuple[tuple[Category, tuple[tuple[re.Pattern[str], int], ...]], ...] = (
    (
        Category.SECURITY,
        (
            (
                _rx(
                    r"\b(?:breach(?:ed)?|compromis(?:ed|e)|hack(?:ed|ing)|phishing|malware"
                    r"|ransomware|account takeover)\b"
                ),
                3,
            ),
            (_rx(r"\bsuspicious\b|\bunauthori[sz]ed (?:access|log-?ins?|sign-?ins?)\b"), 3),
            # The Arabic sentence a customer actually types ("حد دخل على حسابي وغير الباسورد").
            # The policy rule already reads it as a security incident; without it here the category
            # stayed ``other`` and the reply was built from unrelated articles.
            (_rx(_AR_SECURITY), 3),
        ),
    ),
    (
        Category.BILLING,
        (
            (_rx(r"\b(?:refunds?|chargebacks?|invoices?|billing)\b"), 3),
            (_rx(_AR_BILLING), 3),
            (_rx(r"\b(?:charge[ds]?|payments?|credit card|card|bank|price|pricing)\b"), 2),
            (_rx(r"\b(?:dispute[ds]?|disputing|subscription cost)\b"), 2),
        ),
    ),
    (
        Category.ACCOUNT,
        (
            (
                _rx(
                    r"\b(?:delete|erase|close|remove|transfer)\b[^.]{0,40}"
                    r"\b(?:account|workspace|ownership)\b"
                ),
                3,
            ),
            (_rx(r"\b(?:gdpr|ccpa|right to erasure|right to be forgotten)\b"), 3),
        ),
    ),
    (
        Category.LOGIN_ISSUE,
        (
            (_rx(r"\b(?:sso|saml|okta|mfa|2fa|two-factor|authenticator|passkey)\b"), 3),
            (
                _rx(
                    r"\b(?:sign(?:ing)? in|log(?:ging)? in|log-?ins?|sign-?ins?|locked out"
                    r"|password reset|reset (?:my |the )?password)\b"
                ),
                2,
            ),
        ),
    ),
    (
        Category.API_FAILURE,
        (
            (_rx(r"\b429\b|\brate[- ]?limit(?:s|ed|ing)?\b"), 3),
            (_rx(r"\b(?:api|endpoints?|webhooks?|sdk)\b"), 2),
        ),
    ),
    (
        Category.STORAGE_QUOTA,
        (
            (_rx(r"\bquota\b|\bstorage (?:limit|full|space)\b|\bout of (?:space|storage)\b"), 3),
            (_rx(r"\b(?:uploads?|storage)\b"), 1),
        ),
    ),
    (
        Category.INTEGRATION,
        (
            (
                _rx(
                    r"\b(?:slack|zapier|jira|github|salesforce|microsoft teams|google drive"
                    r"|integrations?)\b"
                ),
                3,
            ),
        ),
    ),
    (
        Category.WORKSPACE_PERMISSIONS,
        (
            (_rx(r"\b(?:permissions?|external(?:ly)? shar\w+|shar(?:e|ing) (?:a |the )?folder)\b"), 3),
            (_rx(r"\b(?:share|sharing|invite|guest|read-only|access to)\b"), 1),
        ),
    ),
    (
        Category.FEATURE_REQUEST,
        (
            (
                _rx(
                    r"\b(?:feature request|dark mode|add support for|would be (?:great|nice)"
                    r"|any chance you could add|please add|wish (?:you|it) (?:had|could)"
                    r"|suggestion)\b"
                ),
                3,
            ),
        ),
    ),
)

DEFAULT_CATEGORY = Category.OTHER

#: One pattern worth this much is an explicit statement of the problem ("refund", "فاتورة");
#: anything less is a supporting word ("card", "share") that on its own can point at the wrong
#: category, so the model is allowed to overrule it (see ``SupervisorAgent``).
DECISIVE_WEIGHT = 3


@dataclass(frozen=True)
class CategoryVerdict:
    """What the category rules saw: the winning category, its score and whether it is explicit."""

    category: Category
    score: int
    decisive: bool


def rule_category_verdict(text: str) -> CategoryVerdict | None:
    """Best keyword match with its strength, or ``None`` when no rule has an opinion."""
    prepared = _prepare(text)
    folded = _fold_arabic(prepared)
    best: CategoryVerdict | None = None
    for category, patterns in _CATEGORY_RULES:
        score = 0
        decisive = False
        for pattern, weight in patterns:
            if pattern.search(prepared) or pattern.search(folded):
                score += weight
                decisive = decisive or weight >= DECISIVE_WEIGHT
        if score and (best is None or score > best.score):  # ties keep the earlier category
            best = CategoryVerdict(category=category, score=score, decisive=decisive)
    return best


def rule_category(text: str) -> Category | None:
    """Best keyword match, or ``None`` when no rule has an opinion (the model decides)."""
    verdict = rule_category_verdict(text)
    return verdict.category if verdict else None


# --------------------------------------------------------------------------------------------
# Severity rules (F3)
# --------------------------------------------------------------------------------------------

_HIGH_SIGNALS = _rx(
    r"\b(?:urgent(?:ly)?|asap|immediately|emergency|deadline|regulatory|inspection"
    r"|blocks? (?:our|the) (?:whole|entire)|production)\b"
)


@dataclass(frozen=True)
class SeverityVerdict:
    """Rule floor for severity. ``matched=False`` means no rule had an opinion."""

    severity: Severity
    reason: str
    matched: bool
    rule_ids: tuple[str, ...] = ()


def rule_severity(
    text: str, category: Category | None = None, plan_name: str | None = None
) -> SeverityVerdict:
    """The lowest severity policy allows for this ticket (a floor, never a ceiling)."""
    category = category or rule_category(text)
    prepared = _prepare(text)
    floors: list[tuple[Severity, str, str]] = []

    for rule in matching_escalation_rules(text, plan_name):
        floors.append((rule.severity, rule.reason, rule.id))
    if _HIGH_SIGNALS.search(prepared):
        floors.append((Severity.HIGH, "Customer signals urgency or a deadline", "urgency"))
    if category is Category.BILLING and rule_money_intent(text):
        floors.append((Severity.MEDIUM, "Refund request moves money", "refund_request"))
    if category is Category.FEATURE_REQUEST:
        floors.append((Severity.LOW, "Feature requests are low severity by policy", "feature"))

    if not floors:
        return SeverityVerdict(Severity.LOW, "No severity rule matched", matched=False)
    top = max_severity(*(f[0] for f in floors))
    top_floors = [f for f in floors if f[0] is top]
    return SeverityVerdict(
        severity=top,
        reason="; ".join(f[1] for f in top_floors),
        matched=True,
        rule_ids=tuple(f[2] for f in floors),
    )


def raise_severity(model_severity: Severity | str | None, verdict: SeverityVerdict) -> Severity:
    """Combine the model's severity with the rule floor. Rules may raise it, never lower it."""
    if model_severity is None:
        return verdict.severity
    model = Severity(model_severity)
    return max_severity(model, verdict.severity) if verdict.matched else model


def escalation_teams() -> Iterable[str]:
    """Names of every team a policy rule can route to (used by docs, UI and tests)."""
    return dict.fromkeys(rule.team for rule in ESCALATION_RULES)

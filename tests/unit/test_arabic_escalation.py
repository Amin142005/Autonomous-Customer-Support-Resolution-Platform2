"""0035: the policy cases read Arabic too, so a stolen line or a scam call is not a normal ticket.

Every escalation rule used to be English-only. On the NileTel data that meant "الموبايل اتسرق"
(the phone was stolen), "حد كلمتيني وقال إنه من الشركة" (someone called pretending to be us and
asked for the verification code) and "جالي رسالة إني كسبت جايزة" (a prize SMS) were ordinary
tickets: no team, no CRITICAL, nothing that makes a person look at them.
"""

import json
import pathlib

import pytest
from app.schemas.common import Category, Severity
from app.schemas.workflow import Classification, CustomerContext

from agents import rules
from agents.specialists.escalation import EscalationAgent
from agents.specialists.resolution import plan_actions

ROOT = pathlib.Path(__file__).resolve().parents[2]
TICKETS = {
    t["number"]: t
    for t in json.loads((ROOT / "sample_data_niletel" / "tickets.json").read_text("utf-8"))
}


def _text(number: str) -> str:
    ticket = TICKETS[number]
    return f"{ticket['subject']}\n{ticket['body']}"


#: Real NileTel tickets where someone is in the customer's account or holding their line.
STOLEN_TICKETS = [
    ("NT-3018", "security_incident"),  # phone stolen, the line must be blocked
    ("NT-3066", "security_incident"),
    ("NT-3114", "security_incident"),
]

#: Real NileTel tickets where someone is working the customer: a prize SMS, a caller asking for
#: the verification code.
FRAUD_TICKETS = [
    ("NT-3016", "fraud_report"),  # prize SMS that asks for the code
    ("NT-3064", "fraud_report"),
    ("NT-3112", "fraud_report"),
    ("NT-3040", "fraud_report"),  # a caller pretending to be support
    ("NT-3088", "fraud_report"),
]

#: Real NileTel tickets that are NOT policy cases. Escalating any of these sends work to a team
#: that cannot help, and for NT-3027 it would also block the refund action.
ORDINARY_TICKETS = [
    "NT-3001",  # internet down
    "NT-3003",  # bill higher than usual
    "NT-3004",  # top-up did not arrive
    "NT-3008",  # card payment fails in the app
    "NT-3010",  # cancel the line
    "NT-3021",  # formal complaint about a technician
    "NT-3027",  # charged twice (billing, not a dispute)
    "NT-3028",  # add-on did not work
    "NT-3032",  # which account number to pay with
    "NT-3036",  # forgot the wifi password
    "NT-3044",  # the verification code never arrives
    "NT-3051",  # does not understand the bill
]


@pytest.mark.parametrize("number, rule_id", STOLEN_TICKETS + FRAUD_TICKETS)
def test_a_real_arabic_security_ticket_reaches_the_security_team(number, rule_id):
    decision = rules.rule_escalation(_text(number), "pro")
    assert decision is not None
    assert decision.team == "security_response"
    assert decision.severity is Severity.CRITICAL
    assert rule_id in decision.rule_ids


@pytest.mark.parametrize("number", ORDINARY_TICKETS)
def test_a_real_arabic_ordinary_ticket_is_not_escalated(number):
    assert rules.rule_escalation(_text(number), "pro") is None


ARABIC_POLICY_CASES = [
    # (what the customer wrote, plan, rule id, team, severity)
    ("حد دخل على حسابي من غير علمي", "pro", "security_incident", "security_response", Severity.CRITICAL),
    ("حسابي اتخترق والرقم اتغير", "pro", "security_incident", "security_response", Severity.CRITICAL),
    ("الموبايل اتسرق وعايز أقفل الخط", "pro", "security_incident", "security_response", Severity.CRITICAL),
    ("حد نصب عليا وخد فلوس التحويل", "pro", "fraud_report", "security_response", Severity.CRITICAL),
    ("وصلتني رسالة مشبوهة فيها لينك", "pro", "fraud_report", "security_response", Severity.CRITICAL),
    (
        "حد كلمني وقال إنه من الشركة وطلب كود التحقق",
        "pro",
        "fraud_report",
        "security_response",
        Severity.CRITICAL,
    ),
    ("البيانات بتاعتنا ضاعت من الحساب", "pro", "data_loss", "data_integrity", Severity.CRITICAL),
    ("الملفات اختفت بعد آخر تحديث", "pro", "data_loss", "data_integrity", Severity.CRITICAL),
    ("هرفع قضية ومحامي هيتواصل معاكم", "pro", "legal", "legal_team", Severity.HIGH),
    ("عايز أحذف حسابي خالص", "pro", "account_deletion", "privacy_compliance", Severity.HIGH),
    ("امسحوا بياناتي من عندكم", "pro", "account_deletion", "privacy_compliance", Severity.HIGH),
    (
        "فيه خصم مش مني على الفاتورة",
        "pro",
        "payment_dispute",
        "billing_disputes",
        Severity.HIGH,
    ),
    (
        "حد استخدم الكارت بتاعي وعمل عملية مش أنا عملتها",
        "pro",
        "payment_dispute",
        "billing_disputes",
        Severity.HIGH,
    ),
    (
        "الشركة كلها مش شغالة عندنا ومحدش بيعرف يشتغل",
        "enterprise",
        "enterprise_outage",
        "incident_response",
        Severity.CRITICAL,
    ),
]


@pytest.mark.parametrize("text, plan, rule_id, team, severity", ARABIC_POLICY_CASES)
def test_each_policy_case_fires_in_arabic(text, plan, rule_id, team, severity):
    decision = rules.rule_escalation(text, plan)
    assert decision is not None
    assert decision.team == team
    assert decision.severity is severity
    assert rule_id in decision.rule_ids


NOT_POLICY_CASES = [
    "طلبت كود التحقق ومش بيوصل",  # the code is late, nobody is attacking the customer
    "كود التحقق مش بيوصل خالص",
    "مش عارف أدخل على صفحة الراوتر",
    "الموبايل بيسخن والبطارية بتخلص",
    "عايز أعرف إجراءات إلغاء الخط",
    "الفاتورة نصب والأسعار غالية",  # "نصب" as a complaint about price, nobody scammed them
    "عايز أشحن الخط بكارت فوري",
    "عايز رقم حسابي اللي أدفع بيه",
]


@pytest.mark.parametrize("text", NOT_POLICY_CASES)
def test_ordinary_arabic_wording_does_not_escalate(text):
    assert rules.rule_escalation(text, "enterprise") is None


def test_the_enterprise_outage_rule_still_needs_the_enterprise_plan():
    text = "الشركة كلها مش شغالة عندنا"
    assert rules.rule_escalation(text, "enterprise") is not None
    assert rules.rule_escalation(text, "pro") is None


@pytest.mark.parametrize(
    "text",
    [
        "Someone called pretending to be support and asked me for the verification code",
        "I think this invoice is a scam",
    ],
)
def test_the_fraud_rule_reads_english_too(text):
    decision = rules.rule_escalation(text, "pro")
    assert decision is not None
    assert decision.team == "security_response" and "fraud_report" in decision.rule_ids


def test_english_policy_cases_are_unchanged():
    decision = rules.rule_escalation("Our attorney will start legal action", "pro")
    assert decision is not None and decision.team == "legal_team"
    assert rules.rule_escalation("The dashboard feels slow today", "pro") is None


def test_arabic_security_raises_the_severity_floor():
    verdict = rules.rule_severity("الموبايل اتسرق وعايز أقفل الخط", plan_name="pro")
    assert verdict.matched and verdict.severity is Severity.CRITICAL


def test_a_double_charge_stays_billing_so_the_refund_action_survives():
    """NT-3027 is a billing complaint. If it escalated, resolution would plan no money action."""
    assert rules.rule_escalation(_text("NT-3027"), "pro") is None
    actions = plan_actions(
        ticket_id="t-1",
        text=_text("NT-3027"),
        classification=Classification(category=Category.BILLING, summary="charged twice"),
        severity=Severity.MEDIUM,
        context=CustomerContext(
            customer={"id": "cus-1", "plan": "pro"},
            subscription={"seats_purchased": 10, "seats_used": 4, "seat_price": 15.0},
        ),
    )
    assert any(action.tool == "create_refund_request" for action in actions)


async def test_the_escalation_node_sends_the_arabic_ticket_to_the_team():
    result = await EscalationAgent().run(
        TICKETS["NT-3018"]["subject"], TICKETS["NT-3018"]["body"], "pro", Severity.MEDIUM
    )
    decision = result.output
    assert decision.escalation_required is True
    assert decision.team == "security_response"
    assert decision.policy_matched is True
    assert decision.severity is Severity.CRITICAL


async def test_the_escalation_node_leaves_the_ordinary_arabic_ticket_alone():
    result = await EscalationAgent().run(
        TICKETS["NT-3003"]["subject"], TICKETS["NT-3003"]["body"], "pro", Severity.MEDIUM
    )
    assert result.output.escalation_required is False

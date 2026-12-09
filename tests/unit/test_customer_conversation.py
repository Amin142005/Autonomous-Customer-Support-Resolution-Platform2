"""The customer's conversation, and what we remember about them, reach the agents (0036).

Two gaps these tests pin down:

1. Every agent read only the message the ticket was opened with. The customer's later messages
   were stored on the ticket and never read, so a follow-up got the first answer again
   ("انت اسمك ايه" was answered with the same outage reply).
2. Long-term memory was written after each ticket and read at the start of the next one, but it
   never reached a prompt: ``memory_notes`` and ``previous_tickets`` sat in the context unread.
"""

from types import SimpleNamespace

from app.schemas.workflow import CustomerContext
from app.services.workflow_service import (
    MAX_CONVERSATION_CHARS,
    MAX_CONVERSATION_MESSAGES,
    conversation_of,
)

from agents.nodes.common import ticket_body
from agents.prompts import (
    MAX_MEMORY_NOTES,
    MAX_PREVIOUS_TICKETS,
    UNTRUSTED_TAG,
    build_user,
    memory_facts,
    ticket_history,
)
from agents.specialists.resolution import _past_issue
from agents.specialists.small_talk import MAX_CHARS, small_talk_kind, small_talk_reply

OPENING = "النت فاصل عندي من الصبح ومش بيرجع."
QUESTION = "انت اسمك ايه"


def _message(body: str, sender: str = "customer", internal: bool = False, name: str = "أمين"):
    return SimpleNamespace(is_internal=internal, sender_type=sender, sender_name=name, body=body)


def _state(conversation=None, body: str = OPENING):
    return {"body": body, "conversation": conversation or []}


# --------------------------------------------------------------- the conversation in the state
def test_the_ticket_body_carries_the_follow_ups():
    """What every agent reads is the conversation, not only the message that opened the ticket."""
    text = ticket_body(
        _state(
            [
                {"sender": "customer", "name": "أمين", "body": QUESTION},
                {"sender": "system", "name": "CloudDesk AI", "body": "بنعتذر عن الانقطاع."},
            ]
        )
    )
    assert OPENING in text
    assert "[Customer follow-up]\n" + QUESTION in text
    assert "[Our reply]\n" in text
    # oldest first: the opening message, then what the customer said, then what we answered
    assert text.index(OPENING) < text.index(QUESTION) < text.index("[Our reply]")


def test_a_ticket_with_no_follow_ups_reads_as_the_opening_message():
    assert ticket_body(_state()) == OPENING


def test_an_empty_follow_up_does_not_leave_an_empty_block():
    text = ticket_body(_state([{"sender": "customer", "name": "أمين", "body": ""}]))
    assert text == OPENING


def test_the_opening_message_is_not_read_twice():
    """The opening message is stored on the ticket and as its first message: one reading."""
    messages = [
        _message(OPENING),
        _message(QUESTION),
    ]
    conversation = conversation_of(messages, OPENING)
    assert [m["body"] for m in conversation] == [QUESTION]


def test_internal_notes_never_reach_the_agents():
    messages = [
        _message(OPENING),
        _message("VIP customer, escalate fast", sender="agent", internal=True),
        _message(QUESTION),
    ]
    conversation = conversation_of(messages, OPENING)
    assert [m["body"] for m in conversation] == [QUESTION]


def test_the_last_few_messages_are_kept_oldest_first():
    messages = [_message(OPENING)] + [_message(f"رسالة {n}") for n in range(10)]
    conversation = conversation_of(messages, OPENING)
    assert len(conversation) == MAX_CONVERSATION_MESSAGES
    assert conversation[-1]["body"] == "رسالة 9"


def test_a_very_long_message_is_cut():
    messages = [_message(OPENING), _message("ط" * (MAX_CONVERSATION_CHARS + 500))]
    conversation = conversation_of(messages, OPENING)
    assert len(conversation[0]["body"]) == MAX_CONVERSATION_CHARS


def test_each_message_keeps_who_said_it():
    messages = [_message(OPENING), _message("بنعتذر", sender="system", name="CloudDesk AI")]
    conversation = conversation_of(messages, OPENING)
    assert conversation[0] == {"sender": "system", "name": "CloudDesk AI", "body": "بنعتذر"}


# --------------------------------------------------------------- memory reaching the prompts
def _context(**overrides) -> CustomerContext:
    base = {
        "customer": {"id": "cus-1", "name": "أمين شريف", "plan": "pro"},
        "memory_notes": ["past_issue: النت فاصل", "note: Resolution: فني اتبعت"],
        "memory": [
            {"kind": "past_issue", "content": "النت فاصل من الصبح", "ticket": "ticket-old"},
            {"kind": "troubleshooting", "content": "فصل الراوتر ٣٠ ثانية", "ticket": "ticket-old"},
        ],
        "previous_tickets": [
            {
                "number": "NT-3001",
                "status": "resolved",
                "category": "other",
                "subject": "النت فاصل من الصبح",
            }
        ],
    }
    base.update(overrides)
    return CustomerContext(**base)


def test_memory_becomes_trusted_facts_for_the_prompt():
    facts = memory_facts(_context())
    assert "past_issue: النت فاصل من الصبح" in facts
    assert "troubleshooting: فصل الراوتر ٣٠ ثانية" in facts
    assert UNTRUSTED_TAG not in facts  # our own notes, not the customer's words


def test_memory_notes_still_work_when_only_the_old_field_is_filled():
    facts = memory_facts(_context(memory=[]))
    assert "past_issue: النت فاصل" in facts


def test_no_memory_means_no_empty_block():
    assert memory_facts(_context(memory=[], memory_notes=[])) == ""


def test_at_most_a_handful_of_notes_go_in():
    notes = [{"kind": "note", "content": f"ملاحظة {n}", "ticket": "ticket-old"} for n in range(12)]
    facts = memory_facts(_context(memory=notes))
    assert facts.count("- note:") == MAX_MEMORY_NOTES


def test_earlier_tickets_become_history():
    history = ticket_history(_context())
    assert "NT-3001" in history
    assert "النت فاصل من الصبح" in history


def test_at_most_a_handful_of_earlier_tickets_go_in():
    rows = [
        {"number": f"NT-{n}", "status": "resolved", "category": "other", "subject": "s"}
        for n in range(8)
    ]
    assert ticket_history(_context(previous_tickets=rows)).count("- NT-") == MAX_PREVIOUS_TICKETS


def test_history_is_wrapped_as_the_customers_words():
    """Earlier subjects are the customer's text, so they go in the untrusted block, not the facts."""
    user = build_user("النت فاصل", OPENING, "Category: other.", history=ticket_history(_context()))
    history_at = user.index("Earlier tickets from this customer")
    opening_tag = user.index(f'<{UNTRUSTED_TAG} source="history"')
    closing_tag = user.index(f"</{UNTRUSTED_TAG}>", history_at)
    assert opening_tag < history_at < closing_tag
    # our facts stay outside that block
    assert user.index("Category: other.") < opening_tag


def test_the_ticket_itself_is_still_the_last_thing_read():
    user = build_user(
        "النت فاصل", OPENING, "", history="Earlier tickets from this customer:\n- NT-1"
    )
    assert user.index("Earlier tickets") < user.index(f'<{UNTRUSTED_TAG} source="ticket"')


def test_no_history_leaves_the_message_as_it_was():
    assert build_user("النت فاصل", OPENING, "") == build_user("النت فاصل", OPENING)


# --------------------------------------------------------------- the reply remembers too
def test_the_reply_can_name_the_earlier_issue():
    assert _past_issue(_context(), "ticket-now") == "النت فاصل من الصبح"


def test_the_reply_never_calls_this_ticket_an_earlier_issue():
    """The note this run is about to write must not be quoted back as history."""
    context = _context(
        memory=[{"kind": "past_issue", "content": "نفس المشكلة", "ticket": "ticket-now"}]
    )
    assert _past_issue(context, "ticket-now") is None


def test_no_memory_means_no_earlier_issue():
    assert _past_issue(_context(memory=[]), "ticket-now") is None


# --------------------------------------------------------------- a question is not a fault
def test_a_question_about_who_we_are_is_recognised():
    assert small_talk_kind("انت اسمك ايه") == "identity"
    assert small_talk_kind("who are you?") == "identity"
    assert small_talk_kind("what is your name") == "identity"


def test_the_identity_answer_is_short_and_names_no_person():
    reply = small_talk_reply(QUESTION, "أمين")
    assert "مساعد الدعم" in reply
    assert "أمين" not in reply  # no invented name, and not the customer's either
    assert len(reply) <= MAX_CHARS


def test_the_answer_is_in_the_language_the_customer_wrote_in():
    assert "مساعد الدعم" in small_talk_reply("انت اسمك ايه", "أمين")
    english = small_talk_reply("who are you", "Amin")
    assert "support assistant" in english
    assert "مساعد" not in english


def test_a_thank_you_and_a_greeting_get_a_short_answer():
    assert small_talk_kind("شكراً") == "thanks"
    assert "العفو" in small_talk_reply("شكراً", "أمين")
    assert small_talk_kind("hello") == "greeting"
    assert small_talk_kind("تمام") == "closing"


def test_a_real_problem_is_never_small_talk():
    for message in (
        "النت لسه فاصل عندي",
        "شكراً، بس النت لسه فاصل",
        "عايز ألغي الخط",
        "the internet is down again",
        "thanks, but the bill is wrong",
        "ازاي أعمل باقة جديدة",
    ):
        assert small_talk_kind(message) is None, message


def test_a_long_message_is_never_small_talk():
    assert small_talk_kind("شكراً " + "على المجهود " * 20) is None


def test_nothing_to_answer_is_not_small_talk():
    assert small_talk_kind("") is None
    assert small_talk_kind("   ") is None

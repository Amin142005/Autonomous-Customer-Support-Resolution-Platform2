"""The customer reply is a message, not an article: it is short, and the code enforces it.

The model is asked for 3-4 sentences and at most 3 steps, but a model that pastes the help article
still must not reach the customer with it, so ``shorten_reply`` caps the text that is actually sent.
"""

import pytest

from agents.specialists import resolution as resolution_module
from agents.specialists.resolution import (
    MAX_REPLY_CHARS,
    MAX_REPLY_STEPS,
    cap_steps,
    count_list_lines,
    customer_safe_steps,
    shorten_reply,
)

ARTICLE = (
    "Fair usage policy. Our fair usage policy exists so that every customer gets a usable speed. "
    "When your monthly quota is used up, the speed is reduced for the rest of the month. "
    "The reduction is applied automatically and is lifted when the new month starts. "
    "You can buy an extra data bundle at any time from the app, and the bundle is added at once. "
    "Bundles do not expire while your line is active, and unused data carries over for one month. "
    "If you think the reduction is wrong, send us the usage page from the app and we will check it. "
) * 3


def test_a_short_reply_is_left_alone():
    reply = (
        "Hi Ahmed,\n\n- Power cycle the router for 30 seconds\n\nBest regards,\nCloudDesk Support"
    )
    assert shorten_reply(reply) == reply


def test_a_pasted_article_is_cut_to_the_limit():
    reply = f"Hi Ahmed,\n\n{ARTICLE}\n\nBest regards,\nCloudDesk Support"
    assert len(reply) > MAX_REPLY_CHARS
    trimmed = shorten_reply(reply)
    assert len(trimmed) <= MAX_REPLY_CHARS
    assert trimmed.startswith("Hi Ahmed,")
    assert trimmed.rstrip().endswith((".", "!", "?")), "the cut lands on a sentence, not mid-word"


def test_at_most_three_steps_survive():
    steps = "\n".join(f"{index}. Step number {index}" for index in range(1, 7))
    trimmed = shorten_reply(f"Hi,\n\nHere is what we suggest:\n{steps}")
    assert count_list_lines(trimmed) == MAX_REPLY_STEPS
    assert "Step number 3" in trimmed and "Step number 4" not in trimmed


def test_cap_steps_keeps_the_order_and_the_rest_of_the_text():
    text = "Hi,\n\n- one\n- two\n- three\n- four\n\nBye"
    capped = cap_steps(text)
    assert capped.startswith("Hi,") and capped.endswith("Bye")
    assert [line for line in capped.splitlines() if line.startswith("- ")] == [
        "- one",
        "- two",
        "- three",
    ]


def test_a_long_playbook_gives_a_short_reply_with_no_staff_steps():
    playbook = [
        "Compare what the customer was charged with their plan and the latest invoice",
        "Submit any refund for human approval",
        "Confirm the outcome to the customer",
        "Hand over to the billing team",
        "Power cycle the router for 30 seconds",
        "Share the incident status with the customer",
        "Send us the usage page from the app",
    ]
    intended = customer_safe_steps(playbook)[:MAX_REPLY_STEPS]
    draft = "Hi Ahmed,\n\nThanks for reaching out.\n\n" + ARTICLE
    grounded = resolution_module._ground_response(draft, intended)
    reply = shorten_reply(grounded)
    assert len(reply) <= MAX_REPLY_CHARS
    assert count_list_lines(reply) <= MAX_REPLY_STEPS
    for staff_step in ("human approval", "Confirm the outcome", "billing team", "incident status"):
        assert staff_step.lower() not in reply.lower()
    assert "Power cycle the router" in reply or "usage page" in reply


@pytest.mark.parametrize("existing", [3, 4])
def test_no_dangling_heading_when_the_reply_already_has_a_full_list(existing):
    lines = "\n".join(f"{index}. Existing step {index}" for index in range(1, existing + 1))
    reply = f"Hi,\n\n{lines}"
    grounded = resolution_module._ground_response(reply, ["A missing step"])
    assert grounded == reply
    assert "Steps to try" not in grounded


ARABIC_ARTICLE = (
    "سياسة الاستخدام العادل موجودة عشان كل عميل ياخد سرعة مناسبة. "
    "لما الباقة الشهرية تخلص، السرعة بتتخفض لباقي الشهر. "
    "التخفيض بيتم أوتوماتيك وبيرجع مع بداية الشهر الجديد. "
    "تقدر تشتري باقة إضافية من التطبيق في أي وقت. "
    "الباقات مش بتنتهي طول ما الخط شغال، والباقي بيتنقل شهر واحد. "
) * 3


def test_an_arabic_reply_is_shortened_and_keeps_three_steps():
    steps = "\n".join(f"{index}. خطوة رقم {index}" for index in range(1, 6))
    reply = f"أهلا أحمد،\n\n{ARABIC_ARTICLE}\n\nالخطوات المقترحة:\n{steps}\n\nمع تحياتنا"
    trimmed = shorten_reply(reply)
    assert len(trimmed) <= MAX_REPLY_CHARS
    assert count_list_lines(trimmed) == MAX_REPLY_STEPS
    assert "خطوة رقم 1" in trimmed and "خطوة رقم 4" not in trimmed
    assert trimmed.startswith("أهلا أحمد")
    tail = trimmed.rstrip().splitlines()[-1]
    assert tail.endswith((".", "!", "?", "؟")) or tail.startswith(("1.", "2.", "3.")), tail

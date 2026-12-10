"""Run the four demo scenarios against the real model and write a plain-text report.

What it does
------------
Starts the app in this process, seeds the demo data from your ``SAMPLE_DATA_DIR`` into a
throwaway SQLite database in your temp folder, then drives four scenarios through the same HTTP
routes the console and the portal use, and writes every model answer verbatim to a text file.

What it touches
---------------
* Your ``sample_data_niletel`` files: read only.
* Your real database: not touched. Every write lands in the throwaway SQLite file, which is
  deleted when the script ends.
* Your Qdrant collection: not touched. The knowledge index is built in memory for this run.
* Your model and embedding keys from ``.env``: used as they are. That means real API calls and
  real tokens on your account, roughly five workflow runs.

Usage
-----
    uv run python scripts/real_model_run.py

Then send back the report file it prints at the end.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# --- the run's own sandbox: set BEFORE anything from the app is imported ---------------------
_RUN_DIR = Path(tempfile.mkdtemp(prefix="clouddesk-real-run-"))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{(_RUN_DIR / 'run.db').as_posix()}"
os.environ["CHECKPOINT_DB_PATH"] = (_RUN_DIR / "checkpoints.db").as_posix()
os.environ["DEMO_MODE"] = "true"  # the throwaway database needs the demo data seeded
os.environ["VECTOR_STORE"] = "memory"  # never write vectors into the real collection
os.environ["USE_FAKE_REDIS"] = "true"
os.environ["REDIS_URL"] = ""
os.environ.setdefault("JWT_SECRET", "real-model-run-local-only-32-characters")

sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.core.config import get_settings
from app.core.database import session_scope
from app.core.passwords import hash_password
from app.main import app
from app.repositories.people import CustomerRepository
from fastapi.testclient import TestClient

YASMIN_EMAIL = "yasmin.rashed34@example.com"
YASMIN_PASSWORD = "demo-password-123"
DOUBLE_CHARGE = "اتخصمت مني 500 جنيه مرتين على نفس الفاتورة، وعايز فلوسي ترجع"
COMPANY_QUESTION = "what is the name of this company"
NETWORK_QUESTION = "النت فاصل من الصبح عندي، أعمل إيه؟"
SECURITY_COMPLAINT = "حد دخل على حسابي وغير الباسورد، وأنا مش عارف أعمل إيه"

LINES: list[str] = []
FAILURES: list[str] = []


def say(text: str = "") -> None:
    """Console progress. ASCII only, so a Windows console never trips over Arabic."""
    print(text, flush=True)


def record(text: str = "") -> None:
    LINES.append(text)


def section(title: str) -> None:
    record("")
    record("=" * 78)
    record(title)
    record("=" * 78)


def field(name: str, value: Any) -> None:
    record(f"{name}: {value}")


def block(name: str, text: str | None) -> None:
    record(f"{name}:")
    record("    " + (text or "(empty)").replace("\n", "\n    "))


# --------------------------------------------------------------------------------------------
# helpers over the API
# --------------------------------------------------------------------------------------------
def auth_headers(client: TestClient, role: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/demo-login", json={"role": role})
    if response.status_code != 200:
        raise RuntimeError(f"demo login as {role} failed: {response.status_code} {response.text}")
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def register_customer(client: TestClient, email: str, name: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "demo-password-123", "name": name},
    )
    if response.status_code != 201:
        raise RuntimeError(f"register {email} failed: {response.status_code} {response.text}")
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def workflow(client: TestClient, agent: dict[str, str], ticket_id: str) -> dict[str, Any] | None:
    response = client.get(f"/api/v1/tickets/{ticket_id}/workflow", headers=agent)
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise RuntimeError(f"workflow read failed: {response.status_code} {response.text}")
    return response.json()


def workflow_id(client: TestClient, agent: dict[str, str], ticket_id: str) -> str | None:
    view = workflow(client, agent, ticket_id)
    return view["workflow_id"] if view else None


def portal_messages(client: TestClient, customer: dict[str, str], ticket_id: str) -> list[dict]:
    response = client.get(f"/api/v1/portal/tickets/{ticket_id}", headers=customer)
    if response.status_code != 200:
        raise RuntimeError(f"portal ticket read failed: {response.status_code} {response.text}")
    return response.json()["messages"]


def last_assistant_message(messages: list[dict]) -> str | None:
    for message in reversed(messages):
        if message.get("sender") == "system":
            return message.get("body")
    return None


def drafted_reply(view: dict[str, Any] | None) -> str | None:
    """The reply the run wrote. Before approval it lives in the plan, after it in final_response."""
    view = view or {}
    plan = view.get("resolution_plan") or {}
    return view.get("final_response") or plan.get("customer_response")


def describe_run(view: dict[str, Any] | None) -> None:
    if not view:
        field("workflow", "(no run)")
        return
    field("workflow status", view.get("status"))
    classification = view.get("classification") or {}
    field(
        "classification",
        f"{classification.get('category')} - {classification.get('summary')} "
        f"(confidence {classification.get('confidence')})",
    )
    field("severity", f"{view.get('severity')} - {view.get('severity_reason')}")
    diagnosis = view.get("diagnosis") or {}
    field("probable causes", diagnosis.get("probable_causes"))
    field("troubleshooting steps", diagnosis.get("troubleshooting_steps"))
    field("retrieved articles", [doc.get("title") for doc in view.get("retrieved_docs") or []])
    field("escalation", f"{view.get('escalation_required')} - {view.get('escalation_reason')}")
    field("approval status", view.get("approval_status"))
    for action in view.get("actions") or []:
        field(
            "action",
            f"{action.get('tool')} status={action.get('status')} "
            f"args={action.get('arguments')} result={action.get('result')}",
        )
    field("errors", view.get("errors"))
    usage = view.get("token_usage") or {}
    field("tokens", f"in={usage.get('prompt_tokens')} out={usage.get('completion_tokens')}")


def pending_approval(client: TestClient, agent: dict[str, str], workflow_id_value: str) -> dict:
    response = client.get("/api/v1/approvals", params={"status": "pending"}, headers=agent)
    if response.status_code != 200:
        raise RuntimeError(f"approvals read failed: {response.status_code} {response.text}")
    for approval in response.json():
        if approval.get("workflow_id") == workflow_id_value:
            return approval
    raise RuntimeError(f"no pending approval for workflow {workflow_id_value}")


# --------------------------------------------------------------------------------------------
# the four scenarios
# --------------------------------------------------------------------------------------------
def scenario_1_double_charge(client: TestClient, agent: dict[str, str], customer: dict) -> None:
    section("SCENARIO 1 - double charge, full run, approval, reply after approval")
    field("ticket", "NT-3027 (Yasmin Rashed, two 500.00 EGP charges for 2026-11)")
    field("customer message (the ticket's own text)", "اتخصم مني مرتين")

    response = client.post("/api/v1/tickets/NT-3027/run", headers=agent)
    field("POST /tickets/NT-3027/run", response.status_code)
    if response.status_code != 202:
        raise RuntimeError(f"run failed: {response.status_code} {response.text}")

    view = workflow(client, agent, "NT-3027")
    describe_run(view)
    block("reply drafted before approval", drafted_reply(view))

    approval = pending_approval(client, agent, view["workflow_id"])
    field("approval", f"{approval.get('id')} status={approval.get('status')}")

    decision = client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=agent, json={})
    field("POST approve", decision.status_code)
    if decision.status_code != 200:
        raise RuntimeError(f"approve failed: {decision.status_code} {decision.text}")

    after = workflow(client, agent, "NT-3027")
    record("")
    record("-- after approval --")
    describe_run(after)
    reply = last_assistant_message(portal_messages(client, customer, "NT-3027"))
    block("REPLY THE CUSTOMER RECEIVED", reply)
    field(
        "reply names both charge ids",
        bool(reply and "ch_yr_2611a" in reply and "ch_yr_2611b" in reply),
    )
    field("reply names the amount", bool(reply and "500" in reply))


def scenario_2_question_in_the_same_ticket(
    client: TestClient, agent: dict[str, str], customer: dict
) -> None:
    section("SCENARIO 2 - a question inside the same ticket")
    field("customer message", COMPANY_QUESTION)
    before = workflow_id(client, agent, "NT-3027")

    response = client.post(
        "/api/v1/portal/tickets/NT-3027/messages",
        headers=customer,
        json={"body": COMPANY_QUESTION},
    )
    field("POST portal message", response.status_code)
    if response.status_code != 201:
        raise RuntimeError(f"message failed: {response.status_code} {response.text}")

    after = workflow_id(client, agent, "NT-3027")
    field("workflow before / after", f"{before} / {after}")
    field("a second run started", before != after)
    block(
        "REPLY THE CUSTOMER RECEIVED",
        last_assistant_message(portal_messages(client, customer, "NT-3027")),
    )


def scenario_3_network_question_in_a_money_ticket(
    client: TestClient, agent: dict[str, str], customer: dict
) -> None:
    section("SCENARIO 3 - a network question inside a ticket that opened as a money complaint")
    field("ticket opened with", DOUBLE_CHARGE)

    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer,
        json={"subject": "اتخصمت مرتين", "body": DOUBLE_CHARGE},
    )
    if created.status_code != 201:
        raise RuntimeError(f"ticket create failed: {created.status_code} {created.text}")
    ticket = created.json()
    field("ticket", f"{ticket['ticket_number']} ({ticket['id']})")

    view = workflow(client, agent, ticket["id"])
    record("")
    record("-- the money complaint, first run --")
    describe_run(view)
    block("reply drafted for the money complaint", drafted_reply(view))
    first_reply = last_assistant_message(portal_messages(client, customer, ticket["id"]))
    block("reply actually sent", first_reply or "(nothing sent: the run was escalated or paused)")

    record("")
    field("follow-up customer message", NETWORK_QUESTION)
    before = workflow_id(client, agent, ticket["id"])
    response = client.post(
        f"/api/v1/portal/tickets/{ticket['id']}/messages",
        headers=customer,
        json={"body": NETWORK_QUESTION},
    )
    field("POST portal message", response.status_code)
    if response.status_code != 201:
        raise RuntimeError(f"message failed: {response.status_code} {response.text}")
    after = workflow_id(client, agent, ticket["id"])
    field("a new run started", before != after)

    record("")
    record("-- the network question --")
    describe_run(workflow(client, agent, ticket["id"]))
    block(
        "reply drafted for the network question",
        drafted_reply(workflow(client, agent, ticket["id"])),
    )
    block(
        "REPLY THE CUSTOMER RECEIVED",
        last_assistant_message(portal_messages(client, customer, ticket["id"])),
    )


def scenario_4_security(client: TestClient, agent: dict[str, str], customer: dict) -> None:
    section("SCENARIO 4 - a security complaint")
    field("customer message", SECURITY_COMPLAINT)

    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer,
        json={"subject": "حد دخل على حسابي", "body": SECURITY_COMPLAINT},
    )
    if created.status_code != 201:
        raise RuntimeError(f"ticket create failed: {created.status_code} {created.text}")
    ticket = created.json()
    field("ticket", f"{ticket['ticket_number']} ({ticket['id']})")

    view = workflow(client, agent, ticket["id"])
    describe_run(view)
    block("reply drafted", drafted_reply(view))
    block(
        "REPLY THE CUSTOMER RECEIVED",
        last_assistant_message(portal_messages(client, customer, ticket["id"])),
    )


# --------------------------------------------------------------------------------------------
def main() -> int:
    settings = get_settings()
    if settings.llm_provider.strip().lower() in {"", "fake"}:
        say("STOP: your .env has LLM_PROVIDER=fake, so there is no real model to test.")
        say("Set the real provider and model in .env first (see docs/REAL_LLM.md), then run again.")
        return 2

    started = datetime.now()
    say(f"provider={settings.llm_provider} model={settings.llm_model or '(default)'}")
    say(f"sample data={settings.sample_data_dir}  database=(throwaway) {_RUN_DIR / 'run.db'}")
    say("starting the app and seeding the demo data (this can take a minute)...")

    with TestClient(app) as client:
        asyncio.run(_set_customer_password())
        agent = auth_headers(client, "agent")
        customer = _login(client, YASMIN_EMAIL, YASMIN_PASSWORD)

        record("CloudDesk - real model run")
        record(f"started: {started:%Y-%m-%d %H:%M:%S}")
        record(f"provider: {settings.llm_provider}   model: {settings.llm_model or '(default)'}")
        record(
            f"embedding: {settings.embedding_provider} / {settings.embedding_model or '(default)'}"
        )
        record(f"sample data: {settings.sample_data_dir}")
        record(f"company name: {settings.company_name}")
        record("")
        record("What this run touched:")
        record("  - the sample data files: read only")
        record(
            "  - the database: a throwaway SQLite file, deleted after the run; your real one untouched"
        )
        record("  - Qdrant: untouched, the knowledge index was built in memory for this run")
        record("  - your model keys from .env: used as they are, real tokens spent")

        scenarios = [
            ("1", lambda: scenario_1_double_charge(client, agent, customer)),
            ("2", lambda: scenario_2_question_in_the_same_ticket(client, agent, customer)),
            (
                "3",
                lambda: scenario_3_network_question_in_a_money_ticket(
                    client, agent, register_customer(client, _fresh_email("scenario3"), "سارة")
                ),
            ),
            (
                "4",
                lambda: scenario_4_security(
                    client, agent, register_customer(client, _fresh_email("scenario4"), "محمود")
                ),
            ),
        ]
        for number, scenario in scenarios:
            say(f"running scenario {number} (real model calls, please wait)...")
            try:
                scenario()
                say(f"scenario {number} done")
            except Exception as error:  # noqa: BLE001 - every failure must land in the report
                FAILURES.append(f"scenario {number}: {type(error).__name__}: {error}")
                section(f"SCENARIO {number} FAILED")
                record(f"{type(error).__name__}: {error}")
                record(traceback.format_exc())
                say(f"scenario {number} FAILED: {type(error).__name__}: {error}")

    finished = datetime.now()
    report = Path("reports") / f"real-model-run-{started:%Y%m%d-%H%M}.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    header = [
        f"finished: {finished:%Y-%m-%d %H:%M:%S}  ({int((finished - started).total_seconds())}s)",
        f"scenarios: 4   failed: {len(FAILURES)}",
    ]
    if FAILURES:
        header.append("failures:")
        header.extend(f"  - {failure}" for failure in FAILURES)
    report.write_text("\n".join(header + LINES) + "\n", encoding="utf-8")

    say("")
    say(f"report written to: {report.resolve()}")
    if FAILURES:
        say(f"{len(FAILURES)} of 4 scenarios failed - the report says which and why.")
        return 1
    say("all 4 scenarios ran. Send that file back.")
    return 0


def _fresh_email(tag: str) -> str:
    return f"{tag}-{datetime.now():%H%M%S}@example.com"


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    if response.status_code != 200:
        raise RuntimeError(f"customer login failed: {response.status_code} {response.text}")
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _set_customer_password() -> None:
    """Give the seeded demo customer a password for this throwaway database only."""
    async with session_scope() as session:
        customer = await CustomerRepository(session).get_by_email(YASMIN_EMAIL)
        if customer is None:
            raise RuntimeError(f"{YASMIN_EMAIL} is not in {get_settings().sample_data_dir}")
        customer.password_hash = hash_password(YASMIN_PASSWORD)
        await session.commit()


if __name__ == "__main__":
    sys.exit(main())

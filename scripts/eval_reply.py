"""Measure the reply the customer actually gets, case by case, on the real model.

What it does
------------
1. Starts the app in this process with a throwaway SQLite database, seeded from ``SAMPLE_DATA_DIR``.
   Your own database is not touched, and the knowledge index is built in memory for the run, so the
   Qdrant collection is not touched either.
2. Opens one ticket per case from a brand-new customer, so no case inherits another case's history,
   and lets the workflow answer it the way a portal customer would get it.
3. If the run stops for a human approval, it approves and reads the reply the customer received.
4. Scores every reply with the seven checks in ``rag/reply_eval.py`` and writes
   ``reports/eval-reply-<stamp>.md`` (English), ``-ar.md`` (Arabic) and ``.json``.

The cases live in ``datasets/reply_cases.json``: 25 customer messages, English, Modern Standard
Arabic and Egyptian colloquial, each naming the article that should answer it and the key terms a
reply about it has to contain.

Usage
-----
    uv run python scripts/eval_reply.py                 # every case, real provider from .env
    uv run python scripts/eval_reply.py --limit 5       # a quick look
    uv run python scripts/eval_reply.py --language eg   # the Arabic cases only
    uv run python scripts/eval_reply.py --no-approve    # leave approval runs paused

Cost: one workflow run per case, about four model calls each, so 25 cases is roughly a hundred
calls and ten to twenty minutes on a free tier. ``--limit`` first if you want to see it work.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# --- the run's own sandbox: set BEFORE anything from the app is imported ---------------------
_RUN_DIR = Path(tempfile.mkdtemp(prefix="clouddesk-eval-reply-"))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{(_RUN_DIR / 'run.db').as_posix()}"
os.environ["CHECKPOINT_DB_PATH"] = (_RUN_DIR / "checkpoints.db").as_posix()
os.environ["DEMO_MODE"] = "true"  # the throwaway database needs the demo data seeded
os.environ["VECTOR_STORE"] = "memory"  # never write vectors into the real collection
os.environ["USE_FAKE_REDIS"] = "true"
os.environ["REDIS_URL"] = ""
os.environ.setdefault("JWT_SECRET", "eval-reply-local-only-32-characters-x")

sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from app.core.config import get_settings
from app.core.database import session_scope
from app.core.logging import setup_logging
from app.main import app
from app.repositories.workflows import WorkflowRunRepository
from app.services.seed_service import load_article_files, resolve_data_dir
from fastapi.testclient import TestClient

from rag.reply_eval import (
    ReplyCase,
    ReplyReport,
    ReplyRun,
    default_notes,
    evaluate,
    language_counts,
    load_reply_cases,
    render_markdown,
    render_markdown_ar,
    summarize,
)

# The app logs every request and every model call at INFO. This run prints its own progress, so the
# JSON log lines would bury it.
setup_logging(logging.WARNING)

DONE = {"completed", "escalated", "failed"}
POLL_SECONDS = 300
FAKE = "fake"


def say(text: str = "") -> None:
    """Console progress. ASCII only, so a Windows console never trips over Arabic."""
    print(text, flush=True)


# --------------------------------------------------------------------------------------------
# talking to the app
# --------------------------------------------------------------------------------------------
def agent_headers(client: TestClient) -> dict[str, str]:
    response = client.post("/api/v1/auth/demo-login", json={"role": "agent"})
    if response.status_code != 200:
        raise RuntimeError(f"staff login failed: {response.status_code} {response.text}")
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def new_customer(client: TestClient, case_id: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"eval-{case_id}-{datetime.now():%H%M%S}@example.com",
            "password": "demo-password-123",
            "name": "عميل تجربة",
        },
    )
    if response.status_code != 201:
        raise RuntimeError(f"register failed: {response.status_code} {response.text}")
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def workflow(client: TestClient, agent: dict[str, str], ticket_id: str) -> dict | None:
    response = client.get(f"/api/v1/tickets/{ticket_id}/workflow", headers=agent)
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise RuntimeError(f"workflow read failed: {response.status_code} {response.text}")
    return response.json()


def wait_for_end(client: TestClient, agent: dict[str, str], ticket_id: str) -> dict | None:
    """Poll until the run stops moving. A background run may still be going when the call returns."""
    deadline = time.time() + POLL_SECONDS
    view = workflow(client, agent, ticket_id)
    while time.time() < deadline:
        status = (view or {}).get("status")
        if status in DONE or status == "waiting_for_approval":
            return view
        time.sleep(2)
        view = workflow(client, agent, ticket_id)
    return view


def approve_if_waiting(client: TestClient, agent: dict[str, str], view: dict | None) -> bool:
    if not view or view.get("status") != "waiting_for_approval":
        return False
    response = client.get("/api/v1/approvals", params={"status": "pending"}, headers=agent)
    if response.status_code != 200:
        raise RuntimeError(f"approvals read failed: {response.status_code} {response.text}")
    for approval in response.json():
        if approval.get("workflow_id") == view.get("workflow_id"):
            decided = client.post(f"/api/v1/approvals/{approval['id']}/approve", headers=agent, json={})
            if decided.status_code != 200:
                raise RuntimeError(f"approve failed: {decided.status_code} {decided.text}")
            return True
    return False


def portal_reply(client: TestClient, customer: dict[str, str], ticket_id: str) -> str:
    response = client.get(f"/api/v1/portal/tickets/{ticket_id}", headers=customer)
    if response.status_code != 200:
        return ""
    for message in reversed(response.json()["messages"]):
        if message.get("sender") == "system":
            return message.get("body") or ""
    return ""


async def run_state(workflow_id: str | None) -> dict:
    if not workflow_id:
        return {}
    async with session_scope() as session:
        run = await WorkflowRunRepository(session).get(workflow_id)
        return dict(run.state or {}) if run else {}


def retrieved_slugs(view: dict | None) -> list[str]:
    slugs = []
    for doc in (view or {}).get("retrieved_docs") or []:
        slug = str(doc.get("source", "")).split("#")[0].removeprefix("kb://")
        if slug and slug not in slugs:
            slugs.append(slug)
    return slugs


# --------------------------------------------------------------------------------------------
# one case
# --------------------------------------------------------------------------------------------
def run_case(
    client: TestClient,
    agent: dict[str, str],
    case: ReplyCase,
    articles: dict[str, dict],
    approve: bool,
) -> ReplyRun:
    customer = new_customer(client, case.id)
    created = client.post(
        "/api/v1/portal/tickets",
        headers=customer,
        json={"subject": case.subject, "body": case.body},
    )
    if created.status_code != 201:
        return ReplyRun(
            case_id=case.id,
            language=case.language,
            reply="",
            status="create_failed",
            error=f"{created.status_code}: {created.text[:200]}",
        )
    ticket_id = created.json()["id"]
    view = wait_for_end(client, agent, ticket_id)
    if approve and approve_if_waiting(client, agent, view):
        view = wait_for_end(client, agent, ticket_id)

    state = asyncio.run(run_state((view or {}).get("workflow_id")))
    plan = state.get("resolution_plan") or {}
    reply = (
        portal_reply(client, customer, ticket_id)
        or state.get("final_response")
        or plan.get("customer_reply")
        or ""
    )
    slugs = retrieved_slugs(view)
    article_text = "\n\n".join(
        str(articles[slug].get("body", "")) for slug in slugs if slug in articles
    )
    return ReplyRun(
        case_id=case.id,
        language=case.language,
        reply=reply,
        citations=tuple(plan.get("citations") or ()),
        retrieved_articles=tuple(slugs),
        article_text=article_text,
        status=str((view or {}).get("status", "")),
        error=", ".join(str(e) for e in ((view or {}).get("errors") or []))[:300],
    )


# --------------------------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0, help="use only the first N cases")
    parser.add_argument("--language", default="", choices=("", "en", "msa", "eg"))
    parser.add_argument("--cases", default="", help="a different case file (JSON)")
    parser.add_argument("--out", default="reports", help="where the reports go (default reports/)")
    parser.add_argument(
        "--no-approve",
        action="store_true",
        help="leave a run that waits for a human approval paused instead of approving it",
    )
    args = parser.parse_args()

    settings = get_settings()
    cases = load_reply_cases(Path(args.cases) if args.cases else None)
    if args.language:
        cases = [case for case in cases if case.language == args.language]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        say("No cases selected.")
        return 2

    fake = settings.llm_provider.strip().lower() in {"", FAKE}
    say("=== CloudDesk reply quality evaluation ===")
    say(f"company    : {settings.company_name}")
    say(f"model      : {settings.llm_provider} / {settings.llm_model or '(model not set)'}")
    say(f"embeddings : {settings.embedding_provider} / {settings.embedding_model or '(default)'}")
    say(f"cases      : {len(cases)}  ({language_counts(cases)})")
    say(f"database   : throwaway {_RUN_DIR / 'run.db'}")
    say(f"data       : {resolve_data_dir()}")
    if fake:
        say("")
        say("WARNING: LLM_PROVIDER=fake. The replies will be the offline stand-in, not the model.")
        say("         These numbers say the harness runs. Do not quote them.")
    say("")

    articles = {str(article["slug"]): article for article in load_article_files(resolve_data_dir())}
    runs: list[ReplyRun] = []
    started = time.perf_counter()

    with TestClient(app) as client:
        agent = agent_headers(client)
        for index, case in enumerate(cases, start=1):
            say(f"[{index}/{len(cases)}] {case.id} ({case.language}) ...")
            try:
                run = run_case(client, agent, case, articles, approve=not args.no_approve)
            except Exception as error:  # noqa: BLE001 - one case must not end the run
                run = ReplyRun(
                    case_id=case.id,
                    language=case.language,
                    reply="",
                    status="error",
                    error=f"{type(error).__name__}: {error}"[:300],
                )
                say(f"    ERROR {run.error}")
            runs.append(run)
            if run.reply:
                say(f"    {run.status}  {len(run.reply)} chars  reply captured")
            else:
                say(f"    {run.status}  no reply  {run.error}")

    checks = [
        evaluate(case, run, company=settings.company_name)
        for case, run in zip(cases, runs, strict=True)
    ]
    report = ReplyReport(
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        llm=f"{settings.llm_provider} / {settings.llm_model or '(model not set)'}",
        company=settings.company_name,
        cases=len(cases),
        by_language=language_counts(cases),
        checks=checks,
        runs=runs,
        notes=default_notes(),
        fake_model=fake,
    )
    written = _write(report, Path(args.out))
    say("")
    say(summarize(report))
    say("")
    say(f"took {time.perf_counter() - started:.0f}s")
    for path in written:
        say(f"written: {path}")
    return 0


def _write(report: ReplyReport, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    english = out_dir / f"eval-reply-{stamp}.md"
    arabic = out_dir / f"eval-reply-{stamp}-ar.md"
    payload = out_dir / f"eval-reply-{stamp}.json"
    english.write_text(render_markdown(report), encoding="utf-8")
    arabic.write_text(render_markdown_ar(report), encoding="utf-8")
    payload.write_text(json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return [english, arabic, payload]


if __name__ == "__main__":
    raise SystemExit(main())

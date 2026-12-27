"""Read-only tools. None of them writes anything and none needs approval."""

from typing import Any

from langchain_core.tools import tool

from app.repositories import (
    CustomerRepository,
    IncidentRepository,
    SubscriptionRepository,
    TicketRepository,
)
from app.tools.base import tool_session
from integrations.factory import get_billing
from rag.relevance import keep_relevant
from rag.retriever import Evidence, retrieve
from rag.text import has_arabic
from rag.vector_store import get_vector_store


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


@tool
async def get_customer(customer_id: str) -> dict[str, Any]:
    """Look up a customer by id or email: name, company, plan, status and timezone."""
    async with tool_session() as session:
        repo = CustomerRepository(session)
        customer = await repo.get(customer_id) or await repo.get_by_email(customer_id)
        if customer is None:
            raise LookupError(f"customer not found: {customer_id}")
        return {
            "id": customer.id,
            "name": customer.name,
            "email": customer.email,
            "company": customer.company,
            "plan": customer.plan,
            "status": customer.status,
            "timezone": customer.timezone,
        }


@tool
async def get_subscription(customer_id: str) -> dict[str, Any]:
    """Get the customer's current subscription: plan, seats, price, storage and API limits."""
    async with tool_session() as session:
        sub = await SubscriptionRepository(session).get_for_customer(customer_id)
        if sub is None:
            raise LookupError(f"no subscription for customer: {customer_id}")
        return {
            "id": sub.id,
            "plan": sub.plan,
            "status": sub.status,
            "billing_cycle": sub.billing_cycle,
            "seats_purchased": sub.seats_purchased,
            "seats_used": sub.seats_used,
            "seat_price": sub.seat_price,
            "currency": sub.currency,
            "storage_limit_gb": sub.storage_limit_gb,
            "storage_used_gb": sub.storage_used_gb,
            "api_rate_limit_per_minute": sub.api_rate_limit_per_minute,
            "renews_at": _iso(sub.renews_at),
        }


@tool
async def get_ticket_history(
    customer_id: str, exclude_ticket_id: str | None = None, limit: int = 10
) -> dict[str, Any]:
    """List the customer's most recent tickets (newest first), optionally skipping one ticket."""
    async with tool_session() as session:
        tickets = await TicketRepository(session).history_for_customer(
            customer_id, exclude_ticket_id=exclude_ticket_id, limit=max(1, min(limit, 25))
        )
        return {
            "tickets": [
                {
                    "id": t.id,
                    "number": t.number,
                    "subject": t.subject,
                    "status": t.status,
                    "category": t.category,
                    "severity": t.severity,
                }
                for t in tickets
            ]
        }


@tool
async def list_recent_charges(
    customer_id: str, since: str | None = None, until: str | None = None
) -> dict[str, Any]:
    """List what billing charged this customer (newest first): amount, currency, period, status.

    The customer is looked up first: billing knows the billing account, not the support id.
    """
    async with tool_session() as session:
        customer = await CustomerRepository(session).get(customer_id)
        if customer is None:
            raise LookupError(f"customer not found: {customer_id}")
        account = customer.email
    charges = await get_billing().list_charges(account=account, since=since, until=until)
    return {"charges": charges}


#: How many sections of the best article travel with it. The articles are short (the longest
#: section in the demo knowledge base is 425 characters), so a whole article is a few hundred
#: characters, not a page.
MAX_ARTICLE_SECTIONS = 6


async def _whole_best_article(
    evidence: list[Evidence], store: Any | None = None
) -> list[Evidence]:
    """The best article in full, then the best chunk of every other article.

    Retrieval ranks one chunk per article, and a chunk is one section. A troubleshooting article
    keeps its steps in a section of their own ("خطوات الحل بالترتيب"), so the ranked chunk can be
    the problem statement with the fix left behind: the customer got "لا تتوفر لدينا تفاصيل محددة"
    for a porting ticket whose article listed the five steps to fix it. The best article therefore
    travels whole; the runners-up stay one chunk each, so a second article can still answer but
    cannot push the steps out of the prompt.
    """
    if not evidence:
        return evidence
    best = evidence[0]
    try:
        chunks = await (store or get_vector_store()).list_chunks()
    except Exception:  # a store that cannot list chunks must not fail the search
        return evidence
    siblings = sorted(
        (chunk for chunk in chunks if chunk.article_id == best.article_id),
        key=lambda chunk: chunk.ordinal,
    )
    if len(siblings) <= 1:
        return evidence
    # One language per prompt: an Arabic question gets the Arabic sections, not both scripts.
    arabic = has_arabic(best.snippet)
    same_language = [chunk for chunk in siblings if has_arabic(chunk.content) == arabic]
    chosen = (same_language or siblings)[:MAX_ARTICLE_SECTIONS]
    return [
        *(
            Evidence(
                id=chunk.id,
                title=chunk.title,
                source=chunk.source,
                snippet=chunk.content,
                score=best.score,
                url=best.url,
                article_id=chunk.article_id,
                heading=chunk.heading,
            )
            for chunk in chosen
        ),
        *evidence[1:],
    ]


@tool
async def search_docs(query: str, category: str | None = None, top_k: int = 3) -> dict[str, Any]:
    """Search the knowledge base (semantic plus keyword) and return cited evidence."""
    evidence = await retrieve(query, category_hint=category, top_k=max(1, min(top_k, 10)))
    # An article that is not about what the customer wrote is not evidence: the reply would be built
    # on it (CD-3131: a question about the plans came back with steps from the sign-in article).
    # Word overlap first, one small model call only when that says nothing.
    evidence = await keep_relevant(query, evidence)
    # The article that survives is returned whole: its steps are a section of their own, and
    # retrieval ranks one section per article (0066).
    return {"evidence": [item.to_dict() for item in await _whole_best_article(evidence)]}


@tool
async def check_service_status(service: str | None = None) -> dict[str, Any]:
    """Report active incidents, optionally for one service (for example sso, api, storage)."""
    async with tool_session() as session:
        incidents = await IncidentRepository(session).active(service)
        return {
            "service": service,
            "operational": not incidents,
            "incidents": [
                {
                    "id": i.id,
                    "title": i.title,
                    "service": i.service,
                    "severity": i.severity,
                    "started_at": _iso(i.started_at),
                }
                for i in incidents
            ],
        }


READ_ONLY_TOOLS = [
    get_customer,
    get_subscription,
    get_ticket_history,
    list_recent_charges,
    search_docs,
    check_service_status,
]

"""``/portal`` routes: the customer-facing API.

Every endpoint requires a customer token (exact role match - the staff role ladder does not
apply here). A customer only ever sees their own tickets, and never internal staff notes.
Creating a ticket or sending a follow-up starts the AI workflow in the background, so the
customer gets an answer without any staff member touching the ticket.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from agents.specialists.followup import (
    KIND_PROBLEM,
    KIND_QUESTION,
    QuestionAgent,
    canned_reply,
    read_newest_message,
)
from app.core.config import get_settings
from app.core.database import get_session
from app.core.security import AuthUser, get_current_user
from app.repositories.people import CustomerRepository
from app.repositories.tickets import TicketMessageRepository, TicketRepository
from app.schemas.common import Role, SenderType, TicketStatus
from app.schemas.portal import (
    PortalMessageCreate,
    PortalMessageOut,
    PortalTicketCreate,
    PortalTicketDetail,
)
from app.schemas.tickets import TicketCreate, TicketOut, TicketPage
from app.services import ticket_service, workflow_service

router = APIRouter(prefix="/portal", tags=["portal"])


def require_customer(user: AuthUser = Depends(get_current_user)) -> AuthUser:
    if user.role != Role.CUSTOMER.value:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Customer account required")
    return user


CUSTOMER = Depends(require_customer)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Ticket not found")


async def _own_ticket(session: AsyncSession, ticket_ref: str, caller: AuthUser):
    """Find the ticket and prove it belongs to this customer. 404 either way: no existence leak."""
    try:
        ticket = await ticket_service.find_ticket(session, ticket_ref)
    except ticket_service.TicketNotFoundError as exc:
        raise _not_found() from exc
    if ticket.customer_id != caller.id:
        raise _not_found()
    return ticket


async def _start_ai(session: AsyncSession, background: BackgroundTasks, ticket_id: str) -> None:
    run = await workflow_service.create_run(session, ticket_id)
    background.add_task(workflow_service.start_workflow, run.id)


@router.get("/tickets", response_model=TicketPage)
async def my_tickets(
    page: int = 1,
    page_size: int = 20,
    caller: AuthUser = CUSTOMER,
    session: AsyncSession = Depends(get_session),
) -> TicketPage:
    tickets, total = await TicketRepository(session).page(
        customer_id=caller.id, limit=page_size, offset=(page - 1) * page_size
    )
    return TicketPage(
        items=await ticket_service.summaries(session, tickets),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/tickets", response_model=TicketOut, status_code=status.HTTP_201_CREATED)
async def create_my_ticket(
    body: PortalTicketCreate,
    background: BackgroundTasks,
    caller: AuthUser = CUSTOMER,
    session: AsyncSession = Depends(get_session),
) -> TicketOut:
    out = await ticket_service.create_ticket(
        session,
        TicketCreate(customer_id=caller.id, subject=body.subject, body=body.body),
    )
    await _start_ai(session, background, out.id)
    return out


@router.get("/tickets/{ticket_id}", response_model=PortalTicketDetail)
async def my_ticket(
    ticket_id: str,
    caller: AuthUser = CUSTOMER,
    session: AsyncSession = Depends(get_session),
) -> PortalTicketDetail:
    ticket = await _own_ticket(session, ticket_id, caller)
    messages = await TicketMessageRepository(session).list_for_ticket(ticket.id)
    return PortalTicketDetail(
        id=ticket.id,
        ticket_number=ticket.number,
        subject=ticket.subject,
        status=ticket.status,
        created_at=ticket.created_at,
        messages=[
            PortalMessageOut(
                id=m.id,
                sender=m.sender_type,
                sender_name=m.sender_name,
                body=m.body,
                created_at=m.created_at,
            )
            for m in messages
            if not m.is_internal
        ],
    )


async def _recent_conversation(session: AsyncSession, ticket_id: str, limit: int = 6) -> str:
    """The last few customer-visible messages, oldest first: what a follow-up question is about."""
    messages = await TicketMessageRepository(session).list_for_ticket(ticket_id)
    visible = [message for message in messages if not message.is_internal][-limit:]
    return "\n".join(f"{message.sender_name}: {message.body}" for message in visible)


@router.post(
    "/tickets/{ticket_id}/messages",
    response_model=PortalMessageOut,
    status_code=status.HTTP_201_CREATED,
)
async def send_my_message(
    ticket_id: str,
    body: PortalMessageCreate,
    background: BackgroundTasks,
    caller: AuthUser = CUSTOMER,
    session: AsyncSession = Depends(get_session),
) -> PortalMessageOut:
    ticket = await _own_ticket(session, ticket_id, caller)
    if ticket.status == TicketStatus.CLOSED.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Ticket is closed")
    customer = await CustomerRepository(session).get(caller.id)
    message = await TicketMessageRepository(session).add(
        ticket_id=ticket.id,
        sender_type=SenderType.CUSTOMER.value,
        sender_name=customer.name if customer else caller.email,
        body=body.body,
    )
    if ticket.status in (TicketStatus.RESOLVED.value, TicketStatus.WAITING_ON_CUSTOMER.value):
        await TicketRepository(session).set_status(ticket, TicketStatus.IN_PROGRESS)
    # A follow-up is read on its own before anything runs. Since 0042 the MODEL reads the newest
    # message and says what it is; the keyword rules are a safety net that can only push a message
    # into the pipeline (money, security, legal, the customer's own service, "still the same"),
    # never talk a problem out of it. A message that describes no problem is answered here, in its
    # own language; a message that does keeps the old behaviour and the workflow runs.
    first_name = customer.name.split()[0] if customer and customer.name else None
    kind = KIND_PROBLEM
    if get_settings().auto_send_replies:
        kind = await read_newest_message(
            subject=ticket.subject, text=body.body, first_name=first_name
        )
    short = canned_reply(kind, text=body.body, first_name=first_name)
    if short is not None and get_settings().auto_send_replies:
        await session.commit()  # the message must be on the ticket before the reply is posted
        await workflow_service.post_ai_message(ticket.id, short)
    elif kind == KIND_QUESTION and get_settings().auto_send_replies:
        await session.commit()
        answer = await QuestionAgent().answer(
            subject=ticket.subject,
            question=body.body,
            first_name=(customer.name.split()[0] if customer and customer.name else None),
            plan=customer.plan if customer else None,
            conversation=await _recent_conversation(session, ticket.id),
        )
        await workflow_service.post_ai_message(ticket.id, answer)
    else:
        try:
            await _start_ai(session, background, ticket.id)
        except workflow_service.WorkflowConflictError:
            pass  # a run is already in flight for this ticket
    return PortalMessageOut(
        id=message.id,
        sender=message.sender_type,
        sender_name=message.sender_name,
        body=message.body,
        created_at=message.created_at,
    )

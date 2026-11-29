"""Customer-portal request and response shapes. Separate from the staff schemas on purpose:
the portal never exposes internal notes, assignees, CRM data or workflow internals."""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class PortalTicketCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=500)
    body: str = Field(min_length=1, max_length=20000)

    @field_validator("subject", "body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class PortalMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20000)

    @field_validator("body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class PortalMessageOut(BaseModel):
    id: str
    sender: str  # "customer", "agent" or "system"
    sender_name: str
    body: str
    created_at: datetime


class PortalTicketDetail(BaseModel):
    id: str
    ticket_number: str
    subject: str
    status: str
    created_at: datetime
    messages: list[PortalMessageOut]

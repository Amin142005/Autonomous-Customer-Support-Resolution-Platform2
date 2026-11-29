"""Demo-only helpers, registered only when DEMO_MODE is on.

``GET /dev/outbox`` lists the emails the file backend captured, so the demo can show the mail
CloudDesk "sent" without a real mail server.
"""

from email import policy
from email.parser import Parser
from pathlib import Path

from fastapi import APIRouter, Depends

from app.core.config import get_settings
from app.core.security import AuthUser, Role, require_role

router = APIRouter(prefix="/dev", tags=["dev"])

VIEWER = Depends(require_role(Role.VIEWER))


@router.get("/outbox")
async def outbox(user: AuthUser = VIEWER) -> list[dict[str, str]]:
    """List captured emails, oldest first. Empty unless EMAIL_BACKEND=file has written any."""
    directory = Path(get_settings().email_outbox_dir)
    if not directory.is_dir():
        return []
    messages: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.eml")):
        headers = Parser(policy=policy.default).parsestr(path.read_text(encoding="utf-8"))
        messages.append(
            {
                "file": path.name,
                "to": str(headers["To"] or ""),
                "subject": str(headers["Subject"] or ""),
                "date": str(headers["Date"] or ""),
            }
        )
    return messages

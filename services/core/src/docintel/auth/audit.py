"""Append-only audit log: IDs and action names only, never document text, emails or secrets.
The app role has no UPDATE or DELETE on audit_log."""

import ipaddress
from uuid import UUID

from docintel.db.models import AuditLog
from docintel.db.session import session_scope


def audit_row(
    user_id: UUID | None,
    action: str,
    object_type: str | None,
    object_id: UUID | None,
    ip: str | None,
) -> AuditLog:
    """The row, for a caller that commits it in its own transaction."""
    try:
        ip = str(ipaddress.ip_address(ip)) if ip else None
    except ValueError:
        ip = None  # a non-IP peer (e.g. a unix socket) has no address to record
    return AuditLog(
        user_id=user_id, action=action, object_type=object_type, object_id=object_id, ip=ip
    )


async def audit(
    user_id: UUID | None,
    action: str,
    object_type: str | None,
    object_id: UUID | None,
    ip: str | None,
) -> None:
    async with session_scope() as s:
        s.add(audit_row(user_id, action, object_type, object_id, ip))

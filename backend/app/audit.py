"""Audit log: one row for every Pi control attempt (accepted, refused or failed)."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models import utcnow


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_user_created", "user_id", "created_at", "id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # SET NULL: deleting a user must not erase the record of what was done with their account.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # accepted | rejected | failed | denied | rate_limited | unavailable
    outcome: Mapped[str] = mapped_column(String(32))
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


async def record(
    db: AsyncSession,
    *,
    user_id: uuid.UUID | None,
    action: str,
    outcome: str,
    target: str | None = None,
    detail: str | None = None,
    ip: str | None = None,
) -> AuditLog:
    """Write and commit one audit entry. Free-form values are truncated to fit their columns."""
    entry = AuditLog(
        user_id=user_id,
        action=action[:64],
        target=target[:128] if target is not None else None,
        outcome=outcome[:32],
        detail=detail[:500] if detail is not None else None,
        ip=ip[:64] if ip is not None else None,
        created_at=utcnow(),
    )
    db.add(entry)
    await db.commit()
    return entry

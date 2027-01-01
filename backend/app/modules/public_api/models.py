import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models import BaseModel, TenantMixin


class APIKey(BaseModel, TenantMixin):
    """API key for external integrations."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint("scope IN ('full', 'skills:read')", name="ck_api_keys_scope"),
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    prefix: Mapped[str] = mapped_column(
        String(10), nullable=False
    )  # For identification: the first 8 chars, 10 of a ``skills:read`` key
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    # HRP-1364: ``full`` - the public API as a whole; ``skills:read`` - the
    # skill library, read only.
    scope: Mapped[str] = mapped_column(
        String(20), nullable=False, default="full", server_default="full"
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

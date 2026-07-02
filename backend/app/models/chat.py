from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class ChatConversation(Base):
    __tablename__ = "ChatConversations"

    conversation_id: Mapped[str] = mapped_column("ConversationId", String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column("UserId", String(256), nullable=False, index=True)
    row_id: Mapped[UUID | None] = mapped_column("RowId", Uuid, nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column("CreatedAtUtc", DateTime, nullable=False, default=datetime.utcnow)
    updated_at_utc: Mapped[datetime] = mapped_column("UpdatedAtUtc", DateTime, nullable=False, default=datetime.utcnow)

    messages: Mapped[list["ChatMessage"]] = relationship(back_populates="conversation", cascade="all, delete-orphan")


class ChatMessage(Base):
    __tablename__ = "ChatMessages"
    __table_args__ = (
        Index("IX_ChatMessages_ConversationId", "ConversationId", "Id"),
        Index("IX_ChatMessages_UserId", "UserId"),
    )

    id: Mapped[int] = mapped_column("Id", primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        "ConversationId",
        String(128),
        ForeignKey("ChatConversations.ConversationId"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column("UserId", String(256), nullable=False)
    row_id: Mapped[UUID | None] = mapped_column("RowId", Uuid, nullable=True)
    role: Mapped[str] = mapped_column("Role", String(16), nullable=False)
    message_text: Mapped[str] = mapped_column("MessageText", Text, nullable=False)
    payload_json: Mapped[str | None] = mapped_column("PayloadJson", Text, nullable=True)
    created_at_utc: Mapped[datetime] = mapped_column("CreatedAtUtc", DateTime, nullable=False, default=datetime.utcnow)

    conversation: Mapped[ChatConversation] = relationship(back_populates="messages")

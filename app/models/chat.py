"""Real-time chat (used by #2 Recyclables Marketplace, owner: Neha)

Class diagram:
    ChatRoom {abstract} <|-- NegotiationChat   (TeamChat for #17 Community Challenges comes later)
    ChatRoom 1 ◆---- * ChatMessage * ---- 1 User (sender)
    PurchaseOffer 1 ---- 0..1 NegotiationChat

ChatRoom is abstract: shared columns in `chat_rooms`, each kind adds its own table.
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.marketplace import PurchaseOffer
from app.models.user import User

MAX_MESSAGE_LENGTH = 1000


class ChatRoom(Base):
    __tablename__ = "chat_rooms"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    # Composition: messages belong to the room.
    messages: Mapped[list["ChatMessage"]] = relationship(
        back_populates="room", cascade="all, delete-orphan", order_by="ChatMessage.id"
    )

    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_abstract": True}

    def send_message(self, user: User, text: str) -> "ChatMessage":
        message = ChatMessage(sender=user, content=text, sent_at=datetime.now(), is_read=False)
        self.messages.append(message)
        return message

    def get_messages(self) -> list["ChatMessage"]:
        return list(self.messages)


class NegotiationChat(ChatRoom):
    __tablename__ = "negotiation_chats"

    id: Mapped[int] = mapped_column(ForeignKey("chat_rooms.id", ondelete="CASCADE"), primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("purchase_offers.id", ondelete="CASCADE"), unique=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)

    offer: Mapped[PurchaseOffer] = relationship(back_populates="chat")

    __mapper_args__ = {"polymorphic_identity": "negotiation"}

    def close(self) -> None:
        self.is_closed = True


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("chat_rooms.id", ondelete="CASCADE"), index=True)
    sender_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime)

    room: Mapped[ChatRoom] = relationship(back_populates="messages")
    sender: Mapped[User] = relationship()

    def mark_as_read(self) -> None:
        self.is_read = True

    def edit(self, text: str) -> None:
        self.content = text
        self.edited_at = datetime.now()

    def to_dict(self) -> dict:
        """The JSON shape sent to browsers over the WebSocket."""
        return {
            "id": self.id,
            "sender_id": self.sender_id,
            "sender_name": self.sender.name,
            "content": self.content,
            "sent_at": self.sent_at.strftime("%d %b, %H:%M"),
            "edited": self.edited_at is not None,
        }

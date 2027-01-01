"""Feature #18: Real-Time Notification System (owner: Rifa)

Class diagram:
    User 1 ---- * Notification      send(), markAsRead()

Notifications are made by app/services/notification_events.py (when something changes) and by
notification_service.send_due (reminders).
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.database import Base
from app.models.user import User

MAX_TEXT = 500


class NotificationType(StrEnum):
    REMINDER = "reminder"
    BOOKING = "booking"
    POINTS = "points"
    REWARD = "reward"
    CHALLENGE = "challenge"

    @property
    def icon(self) -> str:
        """Bootstrap icon name."""
        return {"reminder": "alarm", "booking": "truck", "points": "coin", "reward": "gift",
                "challenge": "trophy"}[self.value]


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user_id_is_read", "user_id", "is_read"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(20))  # a NotificationType value
    message: Mapped[str] = mapped_column(String(MAX_TEXT))
    url: Mapped[str] = mapped_column(String(200))  # the page it is about
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    # Set for reminders, so the same one is never sent twice, e.g. "pickup:12:2027-01-02:5".
    once_key: Mapped[str | None] = mapped_column(String(120), unique=True)

    user: Mapped[User] = relationship()

    @property
    def icon(self) -> str:
        return NotificationType(self.type).icon

    def send(self, db: Session) -> None:
        """Save it with the current transaction. Once that is committed, it also goes live to the user's open pages."""
        db.add(self)

    def mark_as_read(self) -> None:
        self.is_read = True

    def to_dict(self) -> dict:
        return {"id": self.id, "icon": self.icon, "message": self.message}

    def __repr__(self) -> str:
        return f"<Notification id={self.id} {self.type} user_id={self.user_id}>"

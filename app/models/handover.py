"""Feature #11: Weighed Waste Handover & Quality Inspection (owner: Nowrin)

Class diagram:
    WasteHandover 1 ◆--- 1..* HandoverItem * ---- 1 MaterialCategory

The handover itself is CollectionRecord in history.py (shared with #13 and #15). This file adds its log.

Status of a handover:   awaiting_review --confirm()--> confirmed        (final)
                        awaiting_review --dispute(reason)--> disputed --answer--> awaiting_review

HandoverEvent is the transparent part: who confirmed, disputed, explained or corrected a handover, when, and for a
correction the old and the new values. Events are only ever added.
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.history import CollectionRecord
from app.models.user import User


class HandoverAction(StrEnum):
    CONFIRMED = "confirmed"
    DISPUTED = "disputed"
    EXPLAINED = "explained"  # dispute answered, record unchanged
    CORRECTED = "corrected"  # dispute answered, record changed


class HandoverEvent(Base):
    __tablename__ = "handover_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(ForeignKey("collection_records.id", ondelete="CASCADE"), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)  # the resident's reason, or the answer to it
    changes: Mapped[str | None] = mapped_column(Text)  # one line per corrected value
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now().replace(microsecond=0))

    record: Mapped[CollectionRecord] = relationship(back_populates="events")
    actor: Mapped[User | None] = relationship(foreign_keys=[actor_id])

    def __repr__(self) -> str:
        return f"<HandoverEvent id={self.id} record_id={self.record_id} {self.action}>"


# Added here so history.py does not import this feature.
CollectionRecord.events = relationship(HandoverEvent, back_populates="record", cascade="all, delete-orphan",
                                       order_by=HandoverEvent.id)

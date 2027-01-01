"""Feature #8: Collector Assignment & Collection Round Management (owner: Esha)

Class diagram:
    Manager 1 ---- * CollectionRound * ---- 1 Collector
    CollectionRound 1 ---- 1..* CollectionStop * ---- 1 PickupBooking

Assignment of a stop:   pending --accept()--> accepted      pending --refuse()--> refused (can be assigned again)
Outcome of a stop:      none --> collected / delayed / missed   (can be corrected until the round is closed)
Status of a round:      open --close()--> closed                (only when every stop has an outcome)

A resident can still move or cancel a booking after it was assigned, and an unpaid plan pauses its pickups (#1, #6).
Such a stop is no longer "live": it stays on the sheet, struck through, but does not hold up closing the round.
"""
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.plan import BookingStatus, PickupBooking
from app.models.user import Collector, User


class RoundStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class AssignmentStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REFUSED = "refused"


class StopOutcome(StrEnum):
    COLLECTED = "collected"
    DELAYED = "delayed"
    MISSED = "missed"

    @property
    def booking_status(self) -> BookingStatus:
        return {"collected": BookingStatus.COMPLETED, "delayed": BookingStatus.DELAYED,
                "missed": BookingStatus.MISSED}[self.value]


class CollectionRound(Base):
    __tablename__ = "collection_rounds"

    id: Mapped[int] = mapped_column(primary_key=True)
    collector_id: Mapped[int] = mapped_column(ForeignKey("collectors.id", ondelete="RESTRICT"), index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    round_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(20), default=RoundStatus.OPEN.value)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)

    collector: Mapped[Collector] = relationship(foreign_keys=[collector_id])
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id])
    stops: Mapped[list["CollectionStop"]] = relationship(
        back_populates="round", cascade="all, delete-orphan",
        order_by="(CollectionStop.sequence_no, CollectionStop.id)",
    )

    @property
    def is_open(self) -> bool:
        return self.status == RoundStatus.OPEN

    @property
    def live_stops(self) -> list["CollectionStop"]:
        return [s for s in self.stops if s.is_live]

    @property
    def waiting_count(self) -> int:
        """Stops the collector has not accepted or refused yet."""
        return sum(s.assignment_status == AssignmentStatus.PENDING for s in self.live_stops)

    @property
    def done_count(self) -> int:
        return sum(s.outcome is not None for s in self.live_stops)

    def can_close(self) -> bool:
        stops = self.live_stops
        return self.is_open and bool(stops) and all(s.outcome for s in stops)

    def close(self) -> None:
        self.status = RoundStatus.CLOSED.value
        self.closed_at = datetime.now().replace(microsecond=0)

    def __repr__(self) -> str:
        return f"<CollectionRound id={self.id} {self.round_date} {self.status}>"


class CollectionStop(Base):
    __tablename__ = "collection_stops"

    id: Mapped[int] = mapped_column(primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("collection_rounds.id", ondelete="CASCADE"), index=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("pickup_bookings.id", ondelete="CASCADE"), index=True)
    sequence_no: Mapped[int] = mapped_column(Integer)
    assignment_status: Mapped[str] = mapped_column(String(20), default=AssignmentStatus.PENDING.value)
    outcome: Mapped[str | None] = mapped_column(String(20))  # a StopOutcome value
    note: Mapped[str | None] = mapped_column(String(255))  # why it was refused, delayed or missed
    updated_at: Mapped[datetime | None] = mapped_column(DateTime)

    round: Mapped[CollectionRound] = relationship(back_populates="stops")
    booking: Mapped[PickupBooking] = relationship(back_populates="stops")

    @property
    def is_live(self) -> bool:
        """Still part of the round: not refused, and the booking was not moved, paused or cancelled meanwhile."""
        if self.assignment_status == AssignmentStatus.REFUSED:
            return False
        if self.outcome:
            return True
        return (self.booking.status in (BookingStatus.SCHEDULED, BookingStatus.COMPLETED)
                and self.booking.scheduled_date == self.round.round_date)

    def _touch(self, note: str | None = None) -> None:
        self.note = note
        self.updated_at = datetime.now().replace(microsecond=0)

    def accept(self) -> None:
        self.assignment_status = AssignmentStatus.ACCEPTED.value
        self._touch()

    def refuse(self, reason: str | None) -> None:
        self.assignment_status = AssignmentStatus.REFUSED.value
        self._touch(reason)

    def record_outcome(self, outcome: StopOutcome, note: str | None = None) -> None:
        """Also updates the booking, so the resident sees it and can report a missed pickup (#9)."""
        self.outcome = outcome.value
        self.booking.status = outcome.booking_status.value
        self._touch(note)

    def __repr__(self) -> str:
        return f"<CollectionStop id={self.id} booking={self.booking_id} {self.assignment_status} {self.outcome}>"


# Added here so plan.py does not import this feature. Deleting a booking removes its stops too.
PickupBooking.stops = relationship(CollectionStop, back_populates="booking", cascade="all, delete-orphan",
                                   order_by=CollectionStop.id)

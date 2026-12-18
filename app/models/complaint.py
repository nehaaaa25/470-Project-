"""Feature #9: Missed Pickup Complaints (owner: Esha)

Class diagram:
    Resident 1 ---- * MissedPickupComplaint * ---- 1 PickupBooking
    Manager  0..1 -- * MissedPickupComplaint
    MissedPickupComplaint * ---- 0..1 PickupBooking (replacement_booking when offered slot is accepted)

Status flow:
    pending      --offer_new_slot()-------> slot_offered
    slot_offered --accept_offered_slot()--> resolved      (creates a confirmed replacement PickupBooking)
    slot_offered --decline_offered_slot()-> pending       (resident asks for a different slot)
    pending / slot_offered --resolve()----> resolved      (management resolves directly with a note)
    pending / slot_offered --reject()-----> rejected      (management rejects with a reason)
    pending      --cancel()---------------> cancelled     (by the resident)
"""
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Date, DateTime, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.plan import PickupBooking
from app.models.user import Resident, User

TIME_SLOTS = (
    ("08:00 - 11:00", "Morning (08:00 – 11:00)"),
    ("11:00 - 14:00", "Midday (11:00 – 14:00)"),
    ("14:00 - 17:00", "Afternoon (14:00 – 17:00)"),
    ("17:00 - 20:00", "Evening (17:00 – 20:00)"),
)
TIME_SLOT_LABELS = dict(TIME_SLOTS)


class ComplaintStatus(StrEnum):
    PENDING = "pending"
    SLOT_OFFERED = "slot_offered"
    RESOLVED = "resolved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class MissedPickupComplaint(Base):
    __tablename__ = "missed_pickup_complaints"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("pickup_bookings.id", ondelete="CASCADE"), index=True)
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default=ComplaintStatus.PENDING.value, index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolution_note: Mapped[str | None] = mapped_column(Text)

    offered_date: Mapped[date | None] = mapped_column(Date)
    offered_time_slot: Mapped[str | None] = mapped_column(String(40))
    replacement_booking_id: Mapped[int | None] = mapped_column(
        ForeignKey("pickup_bookings.id", ondelete="SET NULL"), index=True
    )

    resident: Mapped[Resident] = relationship(foreign_keys=[resident_id])
    booking: Mapped[PickupBooking] = relationship(foreign_keys=[booking_id])
    reviewed_by: Mapped[User | None] = relationship(foreign_keys=[reviewed_by_id])
    replacement_booking: Mapped[PickupBooking | None] = relationship(foreign_keys=[replacement_booking_id])

    @property
    def is_pending(self) -> bool:
        return self.status == ComplaintStatus.PENDING

    @property
    def has_offered_slot(self) -> bool:
        return self.status == ComplaintStatus.SLOT_OFFERED

    @property
    def is_open(self) -> bool:
        return self.status in (ComplaintStatus.PENDING, ComplaintStatus.SLOT_OFFERED)

    @property
    def offered_slot_label(self) -> str | None:
        if not self.offered_time_slot:
            return None
        return TIME_SLOT_LABELS.get(self.offered_time_slot, self.offered_time_slot)

    # Methods from the class diagram. The service layer checks the rules before calling them.
    def offer_new_slot(self, offered_date: date, time_slot: str, note: str | None, reviewer: User) -> None:
        self.offered_date = offered_date
        self.offered_time_slot = time_slot
        self.status = ComplaintStatus.SLOT_OFFERED.value
        self.resolution_note = note
        self.reviewed_by = reviewer
        self.reviewed_at = datetime.now()

    def accept_offered_slot(self, replacement: PickupBooking) -> None:
        self.replacement_booking = replacement
        self.status = ComplaintStatus.RESOLVED.value

    def decline_offered_slot(self, note: str | None = None) -> None:
        self.offered_date = None
        self.offered_time_slot = None
        self.status = ComplaintStatus.PENDING.value
        if note:
            prefix = f"{self.resolution_note}\n" if self.resolution_note else ""
            self.resolution_note = f"{prefix}Resident requested another slot: {note}"

    def resolve(self, note: str, reviewer: User) -> None:
        self.offered_date = None
        self.offered_time_slot = None
        self.status = ComplaintStatus.RESOLVED.value
        self.resolution_note = note
        self.reviewed_by = reviewer
        self.reviewed_at = datetime.now()

    def reject(self, note: str, reviewer: User) -> None:
        self.offered_date = None
        self.offered_time_slot = None
        self.status = ComplaintStatus.REJECTED.value
        self.resolution_note = note
        self.reviewed_by = reviewer
        self.reviewed_at = datetime.now()

    def cancel(self) -> None:
        self.status = ComplaintStatus.CANCELLED.value

    def __repr__(self) -> str:
        return f"<MissedPickupComplaint id={self.id} booking_id={self.booking_id} status={self.status!r}>"

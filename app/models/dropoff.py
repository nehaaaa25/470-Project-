"""Feature #7: Recycling Centre Drop-off Appointments (owner: Esha)

Class diagram:
    CollectionCentre 1 ---- * DropOffSlot
    DropOffSlot 1 ---- * DropOffAppointment * ---- 1 Resident
    CentreStaff 0..1 ---- * DropOffAppointment      ("checks in")
    CentreStaff * ---- 1 CollectionCentre           ("works at", see centre.py)

Status flow:
    booked --check_in()--> checked_in     (on the day, by the centre)
    booked --cancel()----> cancelled      (by the resident, before the slot starts)
A booked appointment whose day has passed is shown as "not attended"; nothing has to be stored for that.
"""
from datetime import date, datetime, time
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Time, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.centre import CollectionCentre
from app.models.user import Resident, User


class AppointmentStatus(StrEnum):
    BOOKED = "booked"
    CHECKED_IN = "checked_in"
    CANCELLED = "cancelled"


class DropOffSlot(Base):
    __tablename__ = "dropoff_slots"
    __table_args__ = (UniqueConstraint("centre_id", "slot_date", "start_time", name="uq_dropoff_slots_centre_date_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    centre_id: Mapped[int] = mapped_column(ForeignKey("collection_centres.id", ondelete="RESTRICT"))
    slot_date: Mapped[date] = mapped_column(Date, index=True)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    capacity: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)  # closed slots take no new appointments

    centre: Mapped[CollectionCentre] = relationship()
    appointments: Mapped[list["DropOffAppointment"]] = relationship(
        back_populates="slot", order_by="DropOffAppointment.id", cascade="all, delete-orphan"
    )

    @property
    def booked_count(self) -> int:
        return sum(a.status != AppointmentStatus.CANCELLED for a in self.appointments)

    @property
    def available_spots(self) -> int:
        return max(self.capacity - self.booked_count, 0)

    @property
    def starts_at(self) -> datetime:
        return datetime.combine(self.slot_date, self.start_time)

    @property
    def time_label(self) -> str:
        return f"{self.start_time:%H:%M} – {self.end_time:%H:%M}"

    def is_open(self, now: datetime | None = None) -> bool:
        """Takes new appointments, as long as there is room (see available_spots)."""
        return self.is_active and self.centre.is_active and (now or datetime.now()) < self.starts_at

    def __repr__(self) -> str:
        return f"<DropOffSlot id={self.id} {self.slot_date} {self.start_time}>"


class DropOffAppointment(Base):
    __tablename__ = "dropoff_appointments"

    id: Mapped[int] = mapped_column(primary_key=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("dropoff_slots.id", ondelete="CASCADE"), index=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    notes: Mapped[str | None] = mapped_column(String(255))  # what the resident is bringing
    status: Mapped[str] = mapped_column(String(20), default=AppointmentStatus.BOOKED.value, index=True)
    reserved_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime)
    checked_in_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    slot: Mapped[DropOffSlot] = relationship(back_populates="appointments")
    resident: Mapped[Resident] = relationship(foreign_keys=[resident_id])
    checked_in_by: Mapped[User | None] = relationship(foreign_keys=[checked_in_by_id])

    @property
    def display_status(self) -> str:
        if self.status == AppointmentStatus.BOOKED and self.slot.slot_date < date.today():
            return "not_attended"
        return self.status

    def check_in(self, staff: User, now: datetime) -> None:
        self.status = AppointmentStatus.CHECKED_IN.value
        self.checked_in_at = now.replace(microsecond=0)
        self.checked_in_by = staff

    def cancel(self) -> None:
        self.status = AppointmentStatus.CANCELLED.value

    def __repr__(self) -> str:
        return f"<DropOffAppointment id={self.id} status={self.status}>"

"""Feature #6: Waste Pickup Booking (owner: Esha)

Class diagram:
    PickupSlot * ---- 1 ServiceZone        (the zone the slot serves)
    PickupSlot 1 ---- * PickupBooking      (see plan.py; slot_id is empty for plan, extra and special pickups)

bookedCount and availableSpots are worked out from the bookings instead of being stored, so they are always
right after a booking is made, moved or cancelled.
"""
from datetime import date, datetime, time, timedelta

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, Time, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.plan import BookingStatus, PickupBooking
from app.models.zone import ServiceZone


class PickupSlot(Base):
    __tablename__ = "pickup_slots"
    __table_args__ = (UniqueConstraint("zone_id", "slot_date", "start_time", name="uq_pickup_slots_zone_date_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("service_zones.id", ondelete="RESTRICT"))
    slot_date: Mapped[date] = mapped_column(Date, index=True)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    capacity: Mapped[int] = mapped_column(Integer)
    cutoff_at: Mapped[datetime] = mapped_column(DateTime)  # last moment to book, move or cancel
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)  # closed slots take no new bookings

    zone: Mapped[ServiceZone] = relationship()
    bookings: Mapped[list[PickupBooking]] = relationship(back_populates="slot", order_by=PickupBooking.id)

    @property
    def active_bookings(self) -> list[PickupBooking]:
        return [b for b in self.bookings if b.status != BookingStatus.CANCELLED]

    @property
    def booked_count(self) -> int:
        return len(self.active_bookings)

    @property
    def available_spots(self) -> int:
        return max(self.capacity - self.booked_count, 0)

    @property
    def starts_at(self) -> datetime:
        return datetime.combine(self.slot_date, self.start_time)

    @property
    def cutoff_hours(self) -> int:
        return int((self.starts_at - self.cutoff_at) / timedelta(hours=1))

    @property
    def time_label(self) -> str:
        return f"{self.start_time:%H:%M} – {self.end_time:%H:%M}"

    def before_cutoff(self, now: datetime | None = None) -> bool:
        return (now or datetime.now()) < self.cutoff_at

    def is_open(self, now: datetime | None = None) -> bool:
        """Takes new bookings, as long as there is room (see available_spots)."""
        return self.is_active and self.zone.is_active and self.before_cutoff(now)

    def __repr__(self) -> str:
        return f"<PickupSlot id={self.id} {self.slot_date} {self.start_time}>"

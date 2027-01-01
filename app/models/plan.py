"""Feature #1: Waste Pickup Plans & Online Payment (owner: Neha)

Class diagram:
    Resident 1 ---- * Subscription * ---- 1 PickupPlan
    Subscription 0..1 ---- * PickupBooking          (the plan's scheduled pickups)
    Subscription 1 ---- * SubscriptionPayment       (see payment.py)
    PickupBooking 1 ---- 0..1 PickupPayment         (extra / special pickups are paid one by one)

Subscription status flow:
    pending  --first payment-->  active  --unpaid after due date + grace period-->  paused
    paused   --payment that clears the arrears-->  active
    pending / active / paused  --resident cancels-->  cancelled

PickupBooking is shared with #6 Waste Pickup Booking (Esha). This feature only needs the date,
type and status of a pickup; #6 adds time slots, capacity and rescheduling on top (see pickup.py).
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.user import Resident

Money = Numeric(10, 2)

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # index = date.weekday()
WEEKDAY_LABELS = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday",
                  "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}


class PlanFrequency(StrEnum):
    WEEKLY = "weekly"
    TWICE_WEEKLY = "twice_weekly"

    @property
    def label(self) -> str:
        return {"weekly": "Weekly", "twice_weekly": "Twice a week"}[self.value]

    @property
    def pickups_per_week(self) -> int:
        return {"weekly": 1, "twice_weekly": 2}[self.value]


class SubscriptionStatus(StrEnum):
    PENDING = "pending"  # chosen, first month not paid yet
    ACTIVE = "active"
    PAUSED = "paused"  # unpaid after the grace period
    CANCELLED = "cancelled"


class PickupType(StrEnum):
    REGULAR = "regular"  # part of a subscription
    EXTRA = "extra"  # one more normal pickup, paid on its own
    SPECIAL = "special"  # a large one-off load (moving house, event), paid on its own
    SLOT = "slot"  # sorted waste in a booked time slot (#6), free of charge

    @property
    def label(self) -> str:
        return {"regular": "Plan pickup", "extra": "Extra pickup", "special": "Special pickup",
                "slot": "Sorted waste pickup"}[self.value]


class BookingStatus(StrEnum):
    AWAITING_PAYMENT = "awaiting_payment"
    SCHEDULED = "scheduled"
    PAUSED = "paused"  # subscription unpaid
    SKIPPED = "skipped"  # its date passed while the subscription was paused
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    DELAYED = "delayed"  # set by the collector on the round sheet (#8)
    MISSED = "missed"


def add_months(day: date, months: int = 1) -> date:
    """Same day number `months` later, clamped to the month's last day (31 Jan + 1 month = 28/29 Feb)."""
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    next_month_first = date(year + (month == 12), month % 12 + 1, 1)
    return date(year, month, min(day.day, (next_month_first - timedelta(days=1)).day))


class PickupPlan(Base):
    __tablename__ = "pickup_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    frequency: Mapped[str] = mapped_column(String(20))  # a PlanFrequency value
    pickups_per_week: Mapped[int] = mapped_column(Integer)
    monthly_fee: Mapped[Decimal] = mapped_column(Money)
    description: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    subscriptions: Mapped[list["Subscription"]] = relationship(back_populates="plan")

    @property
    def frequency_label(self) -> str:
        return PlanFrequency(self.frequency).label

    def get_monthly_fee(self) -> Decimal:
        return self.monthly_fee

    def __repr__(self) -> str:
        return f"<PickupPlan {self.name!r}>"


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("pickup_plans.id", ondelete="RESTRICT"), index=True)
    pickup_days: Mapped[str] = mapped_column(String(30))  # e.g. "sat" or "sat,tue" (see WEEKDAYS)
    start_date: Mapped[date] = mapped_column(Date)
    next_due_date: Mapped[date] = mapped_column(Date)  # the next month's fee is due on this day
    grace_period_days: Mapped[int] = mapped_column(Integer, default=7)
    status: Mapped[str] = mapped_column(String(20), default=SubscriptionStatus.PENDING.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)

    resident: Mapped[Resident] = relationship()
    plan: Mapped[PickupPlan] = relationship(back_populates="subscriptions")
    bookings: Mapped[list["PickupBooking"]] = relationship(
        back_populates="subscription", order_by="PickupBooking.scheduled_date"
    )
    payments: Mapped[list["SubscriptionPayment"]] = relationship(  # noqa: F821 (payment.py)
        back_populates="subscription", order_by="SubscriptionPayment.id"
    )

    @property
    def days(self) -> list[str]:
        return [d for d in self.pickup_days.split(",") if d]

    @property
    def days_label(self) -> str:
        return " & ".join(WEEKDAY_LABELS[d] for d in self.days)

    @property
    def grace_until(self) -> date:
        """Last day pickups keep running without payment."""
        return self.next_due_date + timedelta(days=self.grace_period_days)

    @property
    def is_open(self) -> bool:
        return self.status != SubscriptionStatus.CANCELLED

    def is_overdue(self, today: date | None = None) -> bool:
        today = today or date.today()
        return self.status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.PAUSED) and today > self.grace_until

    def pause_scheduled_pickups(self, today: date | None = None) -> None:
        """Unpaid after the grace period: stop the plan's upcoming pickups until payment."""
        today = today or date.today()
        self.status = SubscriptionStatus.PAUSED.value
        for booking in self.bookings:
            if booking.status == BookingStatus.SCHEDULED and booking.scheduled_date >= today:
                booking.status = BookingStatus.PAUSED.value

    def resume(self, today: date | None = None) -> None:
        """Paid again: future paused pickups go back on the schedule, missed ones are marked skipped."""
        today = today or date.today()
        self.status = SubscriptionStatus.ACTIVE.value
        for booking in self.bookings:
            if booking.status == BookingStatus.PAUSED:
                booking.status = (BookingStatus.SCHEDULED if booking.scheduled_date >= today
                                  else BookingStatus.SKIPPED).value

    def cancel(self, today: date | None = None) -> None:
        today = today or date.today()
        self.status = SubscriptionStatus.CANCELLED.value
        self.cancelled_at = datetime.now()
        for booking in self.bookings:
            if booking.status in (BookingStatus.SCHEDULED, BookingStatus.PAUSED) and booking.scheduled_date >= today:
                booking.status = BookingStatus.CANCELLED.value

    def __repr__(self) -> str:
        return f"<Subscription id={self.id} status={self.status}>"


class PickupBooking(Base):
    __tablename__ = "pickup_bookings"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    subscription_id: Mapped[int | None] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="SET NULL"), index=True
    )
    slot_id: Mapped[int | None] = mapped_column(ForeignKey("pickup_slots.id", ondelete="SET NULL"), index=True)  # #6
    pickup_type: Mapped[str] = mapped_column(String(20), default=PickupType.REGULAR.value)
    scheduled_date: Mapped[date] = mapped_column(Date, index=True)
    address: Mapped[str] = mapped_column(String(255))
    notes: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default=BookingStatus.SCHEDULED.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    resident: Mapped[Resident] = relationship()
    subscription: Mapped[Subscription | None] = relationship(back_populates="bookings")
    slot: Mapped["PickupSlot | None"] = relationship(back_populates="bookings")  # noqa: F821 (pickup.py)
    payments: Mapped[list["PickupPayment"]] = relationship(  # noqa: F821 (payment.py)
        back_populates="booking", order_by="PickupPayment.id"
    )

    @property
    def type_label(self) -> str:
        return PickupType(self.pickup_type).label

    @property
    def time_label(self) -> str | None:
        """The booked time window, or None for pickups that only have a date."""
        return self.slot.time_label if self.slot else None

    @property
    def paid_payment(self):
        """The one successful payment (PickupBooking 1 -- 0..1 PickupPayment). Failed attempts are kept as history."""
        return next((p for p in self.payments if p.is_paid), None)

    def cancel(self) -> None:
        self.status = BookingStatus.CANCELLED.value

    def reschedule(self, slot: "PickupSlot") -> None:  # noqa: F821 (pickup.py)
        """Move to another time slot. pickup_service checks the rules first."""
        self.slot = slot
        self.scheduled_date = slot.slot_date

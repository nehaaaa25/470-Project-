"""Business rules for #1 Waste Pickup Plans & Online Payment (owner: Neha)

Rules:
- Administrators manage plans (weekly or twice-weekly, monthly fee >= 10 taka). A plan that has
  subscriptions cannot be deleted, only deactivated.
- A resident has at most one open (not cancelled) subscription, on an active plan, with exactly as many
  pickup days as the plan has pickups per week.
- The monthly fee is paid online. Each payment covers one month:
    * first payment, or paying while paused: the month starts today;
    * otherwise the month starts on the current due date, so months follow each other without gaps.
- A fee can be paid from PAY_AHEAD_DAYS before its due date.
- After the due date there are `grace_period_days` (default 7) during which pickups continue. After that the
  subscription is paused automatically and its scheduled pickups are paused until a payment arrives.
- While active, the plan's pickups are scheduled SCHEDULE_DAYS ahead on the chosen weekdays.
- Extra and special pickups are booked for a future date and paid one by one (fees in .env).
  Unpaid ones can be cancelled; ones whose date passes unpaid are cancelled automatically.

"Automatically" = whenever a page of this feature is opened (sync_*), and by the daily script
    python -m scripts.check_subscriptions
"""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models import (
    BookingStatus,
    PickupBooking,
    PickupPayment,
    PickupPlan,
    PickupType,
    PlanFrequency,
    Resident,
    Subscription,
    SubscriptionPayment,
    SubscriptionStatus,
)
from app.models.plan import WEEKDAYS, add_months
from app.services import payment_service
from app.services import validation as v
from app.services.validation import ServiceError

GRACE_PERIOD_DAYS = 7
PAY_AHEAD_DAYS = 7
SCHEDULE_DAYS = 14  # how far ahead the plan's pickups are put on the schedule
MAX_BOOKING_DAYS = 60  # extra pickups can be booked up to this many days ahead
ONE_OFF_TYPES = (PickupType.EXTRA, PickupType.SPECIAL)


def one_off_fee(pickup_type: str) -> Decimal:
    return settings.special_pickup_fee if pickup_type == PickupType.SPECIAL else settings.extra_pickup_fee


# ---------- Plans (administrator) ----------


def list_plans(db: Session, *, active_only: bool = False) -> list[PickupPlan]:
    stmt = select(PickupPlan).order_by(PickupPlan.monthly_fee, PickupPlan.name)
    if active_only:
        stmt = stmt.where(PickupPlan.is_active.is_(True))
    return list(db.scalars(stmt))


def get_plan(db: Session, plan_id: int) -> PickupPlan | None:
    return db.get(PickupPlan, plan_id)


def save_plan(
    db: Session, plan: PickupPlan | None, *, name: str, frequency: str, monthly_fee: str, description: str,
    is_active: bool,
) -> PickupPlan:
    name = v.text(name, "Plan name", max_len=80)
    frequency = PlanFrequency(v.choice(frequency, "Frequency", list(PlanFrequency)))
    fee = v.number(monthly_fee, "Monthly fee", min_value=float(payment_service.MIN_AMOUNT), max_value=100_000)
    description = v.text(description, "Description", required=False)

    clash = db.scalar(select(PickupPlan).where(func.lower(PickupPlan.name) == name.lower()))
    if clash and clash is not plan:
        raise ServiceError(f"A plan called '{name}' already exists.")

    plan = plan or PickupPlan()
    plan.name, plan.frequency, plan.pickups_per_week = name, frequency.value, frequency.pickups_per_week
    plan.monthly_fee = Decimal(str(fee)).quantize(Decimal("0.01"))
    plan.description, plan.is_active = description, is_active
    db.add(plan)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError(f"A plan called '{name}' already exists.") from None
    return plan


def delete_plan(db: Session, plan: PickupPlan) -> None:
    if plan.subscriptions:
        raise ServiceError("Residents have subscribed to this plan, so it cannot be deleted. Untick 'Active' instead.")
    db.delete(plan)
    db.commit()


# ---------- Subscriptions (resident) ----------


def current_subscription(db: Session, resident: Resident) -> Subscription | None:
    return db.scalar(
        select(Subscription)
        .where(Subscription.resident_id == resident.id, Subscription.status != SubscriptionStatus.CANCELLED)
        .order_by(Subscription.id.desc())
    )


def _clean_days(plan: PickupPlan, days: list[str]) -> str:
    chosen = [d for d in WEEKDAYS if d in set(days or [])]  # keeps Monday..Sunday order, drops junk
    if len(chosen) != len(set(days or [])) or len(chosen) != plan.pickups_per_week:
        word = "day" if plan.pickups_per_week == 1 else "different days"
        raise ServiceError(f"The {plan.name} plan needs {plan.pickups_per_week} pickup {word}.")
    return ",".join(chosen)


def _active_plan(db: Session, plan_id: str) -> PickupPlan:
    plan = db.get(PickupPlan, v.integer(plan_id, "Plan"))
    if plan is None or not plan.is_active:
        raise ServiceError("Please choose an available plan.")
    return plan


def subscribe(db: Session, resident: Resident, *, plan_id: str, days: list[str], today: date | None = None) -> Subscription:
    """Resident.subscribeToPlan(p): starts as pending until the first month is paid."""
    today = today or date.today()
    if current_subscription(db, resident):
        raise ServiceError("You already have a plan. Change or cancel it instead.")
    plan = _active_plan(db, plan_id)
    subscription = Subscription(
        resident_id=resident.id, plan=plan, pickup_days=_clean_days(plan, days), start_date=today,
        next_due_date=today, grace_period_days=GRACE_PERIOD_DAYS, status=SubscriptionStatus.PENDING.value,
    )
    db.add(subscription)
    db.commit()
    return subscription


def change_plan(db: Session, subscription: Subscription, *, plan_id: str, days: list[str],
                today: date | None = None) -> None:
    """New plan and/or pickup days. The new fee applies from the next payment."""
    today = today or date.today()
    if not subscription.is_open:
        raise ServiceError("This subscription is cancelled.")
    plan = _active_plan(db, plan_id)
    subscription.pickup_days = _clean_days(plan, days)
    subscription.plan = plan
    # Replace the plan pickups that have not happened yet with ones on the new days.
    for booking in list(subscription.bookings):
        if booking.scheduled_date >= today and booking.status in (BookingStatus.SCHEDULED, BookingStatus.PAUSED):
            subscription.bookings.remove(booking)
            db.delete(booking)
    db.flush()
    sync_subscription(subscription, today)
    db.commit()


def cancel_subscription(db: Session, subscription: Subscription, today: date | None = None) -> None:
    if not subscription.is_open:
        raise ServiceError("This subscription is already cancelled.")
    subscription.cancel(today)
    db.commit()


def can_pay(subscription: Subscription, today: date | None = None) -> bool:
    today = today or date.today()
    if subscription.status in (SubscriptionStatus.PENDING, SubscriptionStatus.PAUSED):
        return True
    return subscription.status == SubscriptionStatus.ACTIVE and subscription.next_due_date <= today + timedelta(days=PAY_AHEAD_DAYS)


def start_subscription_payment(db: Session, subscription: Subscription, method: str, base_url: str,
                               today: date | None = None) -> str:
    if not subscription.is_open:
        raise ServiceError("This subscription is cancelled.")
    if not can_pay(subscription, today):
        raise ServiceError(f"Your next payment is not due until {subscription.next_due_date:%d %b %Y}. "
                           f"You can pay from {PAY_AHEAD_DAYS} days before.")
    payment = SubscriptionPayment(subscription=subscription, payer_id=subscription.resident_id,
                                  amount=subscription.plan.get_monthly_fee())
    return payment_service.initiate_sandbox_payment(db, payment, method, base_url)


def apply_payment(payment: SubscriptionPayment, today: date) -> bool:
    """Called by payment_service when a monthly fee is confirmed. Returns False if no longer needed."""
    subscription = payment.subscription
    if not subscription.is_open:
        return False  # cancelled while paying: refund
    if subscription.status in (SubscriptionStatus.PENDING, SubscriptionStatus.PAUSED):
        subscription.next_due_date = today  # a fresh month starts today; paused time is not charged
    payment.billing_month = subscription.next_due_date
    subscription.next_due_date = add_months(subscription.next_due_date)
    if subscription.status == SubscriptionStatus.PAUSED:
        subscription.resume(today)
    else:
        subscription.status = SubscriptionStatus.ACTIVE.value
    sync_subscription(subscription, today)
    return True


def sync_subscription(subscription: Subscription, today: date | None = None) -> None:
    """Pause it if unpaid after the grace period; keep the plan's next pickups on the schedule."""
    today = today or date.today()
    if subscription.status == SubscriptionStatus.ACTIVE and subscription.is_overdue(today):
        subscription.pause_scheduled_pickups(today)
    elif subscription.status == SubscriptionStatus.PAUSED:
        subscription.pause_scheduled_pickups(today)  # also catches pickups added since
    if subscription.status != SubscriptionStatus.ACTIVE:
        return
    taken = {b.scheduled_date for b in subscription.bookings}
    days = set(subscription.days)
    for offset in range(SCHEDULE_DAYS):
        day = today + timedelta(days=offset)
        if WEEKDAYS[day.weekday()] in days and day not in taken:
            subscription.bookings.append(PickupBooking(
                resident_id=subscription.resident_id, pickup_type=PickupType.REGULAR.value, scheduled_date=day,
                address=subscription.resident.address, status=BookingStatus.SCHEDULED.value,
            ))


def sync_resident(db: Session, resident: Resident, today: date | None = None) -> None:
    today = today or date.today()
    subscription = current_subscription(db, resident)
    if subscription:
        sync_subscription(subscription, today)
    _expire_unpaid_bookings(db, today, resident)
    db.commit()


def sync_all(db: Session, today: date | None = None) -> int:
    """Run the automatic rules for everyone. Returns how many subscriptions were paused by this run."""
    today = today or date.today()
    paused = 0
    stmt = (select(Subscription).where(Subscription.status.in_([SubscriptionStatus.ACTIVE, SubscriptionStatus.PAUSED]))
            .options(selectinload(Subscription.bookings), selectinload(Subscription.resident)))
    for subscription in db.scalars(stmt):
        was_active = subscription.status == SubscriptionStatus.ACTIVE
        sync_subscription(subscription, today)
        paused += was_active and subscription.status == SubscriptionStatus.PAUSED
    _expire_unpaid_bookings(db, today)
    db.commit()
    return paused


def _expire_unpaid_bookings(db: Session, today: date, resident: Resident | None = None) -> None:
    stmt = select(PickupBooking).where(PickupBooking.status == BookingStatus.AWAITING_PAYMENT,
                                       PickupBooking.scheduled_date <= today)
    if resident is not None:
        stmt = stmt.where(PickupBooking.resident_id == resident.id)
    for booking in db.scalars(stmt):
        booking.cancel()


def list_subscriptions(db: Session, status: str = "") -> list[Subscription]:
    stmt = (select(Subscription).options(selectinload(Subscription.resident), selectinload(Subscription.plan))
            .order_by(Subscription.id.desc()))
    if status:
        stmt = stmt.where(Subscription.status == status)
    return list(db.scalars(stmt))


def count_subscriptions(db: Session) -> dict[str, int]:
    counts = {s.value: 0 for s in SubscriptionStatus}
    counts.update(dict(db.execute(select(Subscription.status, func.count()).group_by(Subscription.status)).all()))
    return counts


# ---------- Pickups (resident) ----------


def upcoming_pickups(db: Session, resident: Resident, today: date | None = None) -> list[PickupBooking]:
    today = today or date.today()
    return list(db.scalars(
        select(PickupBooking)
        .where(PickupBooking.resident_id == resident.id, PickupBooking.scheduled_date >= today,
               PickupBooking.status != BookingStatus.CANCELLED)
        .order_by(PickupBooking.scheduled_date, PickupBooking.id)
    ))


def get_booking(db: Session, booking_id: int) -> PickupBooking | None:
    return db.get(PickupBooking, booking_id)


def book_one_off(
    db: Session, resident: Resident, *, pickup_type: str, scheduled_date: str, address: str, notes: str,
    today: date | None = None,
) -> PickupBooking:
    today = today or date.today()
    pickup_type = v.choice(pickup_type, "Pickup type", [t.value for t in ONE_OFF_TYPES])
    day = v.date_value(scheduled_date, "Pickup date")
    if day <= today:
        raise ServiceError("Extra pickups must be booked at least one day ahead.")
    if day > today + timedelta(days=MAX_BOOKING_DAYS):
        raise ServiceError(f"Pickups can be booked at most {MAX_BOOKING_DAYS} days ahead.")
    booking = PickupBooking(
        resident_id=resident.id, pickup_type=pickup_type, scheduled_date=day,
        address=v.text(address, "Pickup address"), notes=v.text(notes, "Notes", required=False),
        status=BookingStatus.AWAITING_PAYMENT.value,
    )
    db.add(booking)
    db.commit()
    return booking


def start_pickup_payment(db: Session, booking: PickupBooking, method: str, base_url: str,
                         today: date | None = None) -> str:
    today = today or date.today()
    if booking.status != BookingStatus.AWAITING_PAYMENT:
        raise ServiceError("This pickup does not need a payment.")
    if booking.scheduled_date <= today:
        raise ServiceError("The date of this pickup has passed. Please book a new one.")
    payment = PickupPayment(booking=booking, payer_id=booking.resident_id, pickup_type=booking.pickup_type,
                            amount=one_off_fee(booking.pickup_type))
    return payment_service.initiate_sandbox_payment(db, payment, method, base_url)


def cancel_booking(db: Session, booking: PickupBooking) -> None:
    if booking.status != BookingStatus.AWAITING_PAYMENT:
        raise ServiceError("Only unpaid extra pickups can be cancelled here.")
    booking.cancel()
    db.commit()

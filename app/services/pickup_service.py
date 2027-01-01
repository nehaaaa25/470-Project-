"""Business rules for #6 Waste Pickup Booking (owner: Esha)

Rules:
- Managers and administrators open time slots for a service zone: a date, a time window, a capacity (how many
  pickups fit) and a cut-off (hours before the start). One form can open the same window on many days.
- Residents book an open slot for their sorted waste. A full slot takes no more bookings, and a resident cannot
  hold two bookings whose times overlap. Slot pickups are free; extra and special pickups (#1) stay paid.
- Until the cut-off of the booked slot, the resident can move the booking to another open slot or cancel it.
- Free places are counted from the bookings, so a move or cancellation frees the place at once.
- Capacity cannot go below the places already booked; a slot with active bookings cannot be deleted, only closed.

Two residents can try to take the last place at the same moment, or one can press the button twice. Every change
first locks the resident and then the slot rows it touches (always in this order, slots by id, so two changes cannot
block each other forever). Only then does it read and check the bookings.
"""
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import BookingStatus, PickupBooking, PickupSlot, PickupType, Resident, ServiceZone
from app.models.plan import WEEKDAYS
from app.services import validation as v
from app.services.validation import ServiceError

BOOK_AHEAD_DAYS = 14  # residents see and book slots this far ahead
OPEN_AHEAD_DAYS = 60  # managers can open slots this far ahead
MAX_CAPACITY = 200
MAX_CUTOFF_HOURS = 72
DEFAULT_CUTOFF_HOURS = 12


# ---------- Queries ----------


def _slots():
    return (select(PickupSlot).options(selectinload(PickupSlot.zone), selectinload(PickupSlot.bookings))
            .order_by(PickupSlot.slot_date, PickupSlot.start_time, PickupSlot.id))


def active_zones(db: Session) -> list[ServiceZone]:
    return list(db.scalars(select(ServiceZone).where(ServiceZone.is_active.is_(True)).order_by(ServiceZone.name)))


def preferred_zone(db: Session, resident: Resident, zones: list[ServiceZone]) -> ServiceZone | None:
    """The zone of the resident's last slot booking, else one named in their address, else the first."""
    last = db.scalar(select(PickupSlot.zone_id).join(PickupBooking, PickupBooking.slot_id == PickupSlot.id)
                     .where(PickupBooking.resident_id == resident.id).order_by(PickupBooking.id.desc()).limit(1))
    return (next((z for z in zones if z.id == last), None)
            or next((z for z in zones if z.name.lower() in resident.address.lower()), None)
            or (zones[0] if zones else None))


def bookable_slots(db: Session, zone: ServiceZone, now: datetime | None = None) -> list[PickupSlot]:
    """Open slots of a zone for the next days. Full ones are included, so residents see they are taken."""
    now = now or datetime.now()
    return list(db.scalars(_slots().where(
        PickupSlot.zone_id == zone.id, PickupSlot.is_active.is_(True), PickupSlot.cutoff_at > now,
        PickupSlot.slot_date <= now.date() + timedelta(days=BOOK_AHEAD_DAYS),
    )))


def list_slots(db: Session, *, zone_id: int | None = None, past: bool = False, today: date | None = None) -> list[PickupSlot]:
    today = today or date.today()
    stmt = _slots().where(PickupSlot.slot_date < today if past else PickupSlot.slot_date >= today)
    if zone_id:
        stmt = stmt.where(PickupSlot.zone_id == zone_id)
    slots = list(db.scalars(stmt))
    return slots[::-1] if past else slots


def get_slot(db: Session, slot_id: int) -> PickupSlot | None:
    return db.scalar(_slots().where(PickupSlot.id == slot_id))


def _bookings(resident: Resident):
    return (select(PickupBooking).join(PickupSlot, PickupBooking.slot_id == PickupSlot.id)
            .options(selectinload(PickupBooking.slot).selectinload(PickupSlot.zone))
            .where(PickupBooking.resident_id == resident.id))


def list_bookings(db: Session, resident: Resident) -> list[PickupBooking]:
    return list(db.scalars(_bookings(resident).order_by(PickupSlot.slot_date.desc(), PickupSlot.start_time.desc())))


def upcoming_bookings(db: Session, resident: Resident, today: date | None = None) -> list[PickupBooking]:
    return list(db.scalars(
        _bookings(resident).where(PickupBooking.status == BookingStatus.SCHEDULED,
                                  PickupSlot.slot_date >= (today or date.today()))
        .order_by(PickupSlot.slot_date, PickupSlot.start_time)
    ))


def get_booking(db: Session, booking_id: int) -> PickupBooking | None:
    """Only bookings made in a time slot; plan and extra pickups belong to #1."""
    booking = db.get(PickupBooking, booking_id)
    return booking if booking is not None and booking.slot_id is not None else None


def can_change(booking: PickupBooking, now: datetime | None = None) -> bool:
    return booking.status == BookingStatus.SCHEDULED and booking.slot is not None and booking.slot.before_cutoff(now)


# ---------- Locking ----------


def _lock_slots(db: Session, *slot_ids: int, resident_id: int | None = None) -> dict[int, PickupSlot]:
    """Lock the slots (and the resident) until commit, so nobody else can change their bookings meanwhile."""
    # MySQL keeps showing a transaction the data as it was at its first read. Ending it here makes the
    # checks after the lock see everything that was saved while we waited.
    db.commit()
    if resident_id is not None:
        db.execute(select(Resident.__table__.c.id).where(Resident.__table__.c.id == resident_id).with_for_update())
    slots = db.scalars(select(PickupSlot).where(PickupSlot.id.in_(slot_ids)).order_by(PickupSlot.id)
                       .with_for_update().execution_options(populate_existing=True))
    return {s.id: s for s in slots}


def _taken(db: Session, slot: PickupSlot) -> int:
    """Places taken. Call it after _lock_slots."""
    return db.scalar(select(func.count()).select_from(PickupBooking).where(
        PickupBooking.slot_id == slot.id, PickupBooking.status != BookingStatus.CANCELLED)) or 0


def _check_place(db: Session, slot: PickupSlot | None, resident_id: int, now: datetime,
                 moving: PickupBooking | None = None) -> PickupSlot:
    if slot is None:
        raise ServiceError("Please choose a time slot.")
    if not slot.is_open(now) or slot.slot_date > now.date() + timedelta(days=BOOK_AHEAD_DAYS):
        raise ServiceError("This time slot is not open for booking. Please choose another one.")
    if _taken(db, slot) >= slot.capacity:
        raise ServiceError("This time slot is full. Please choose another one.")
    clash = select(PickupBooking.id).join(PickupSlot, PickupBooking.slot_id == PickupSlot.id).where(
        PickupBooking.resident_id == resident_id, PickupBooking.status == BookingStatus.SCHEDULED,
        PickupSlot.slot_date == slot.slot_date, PickupSlot.start_time < slot.end_time,
        PickupSlot.end_time > slot.start_time)
    if moving is not None:
        clash = clash.where(PickupBooking.id != moving.id)
    if db.scalar(clash.limit(1)) is not None:
        raise ServiceError("You already have a pickup booked at this time.")
    return slot


# ---------- Resident ----------


def book(db: Session, resident: Resident, *, slot_id: str, address: str, notes: str,
         now: datetime | None = None) -> PickupBooking:
    """Resident.bookPickup(s)"""
    now = now or datetime.now()
    wanted = v.integer(slot_id, "Time slot")
    address = v.text(address, "Pickup address")
    notes = v.text(notes, "Notes", required=False)
    try:
        slot = _check_place(db, _lock_slots(db, wanted, resident_id=resident.id).get(wanted), resident.id, now)
    except ServiceError:
        db.rollback()  # release the lock
        raise
    booking = PickupBooking(resident_id=resident.id, slot=slot, pickup_type=PickupType.SLOT.value,
                            scheduled_date=slot.slot_date, address=address, notes=notes,
                            status=BookingStatus.SCHEDULED.value)
    db.add(booking)
    db.commit()
    return booking


def _lock_booking(db: Session, booking: PickupBooking, now: datetime, *extra_slot_ids: int) -> dict[int, PickupSlot]:
    """Lock the booking and its slot, then check it can still be changed."""
    old_slot_id = booking.slot_id
    slots = _lock_slots(db, old_slot_id, *extra_slot_ids, resident_id=booking.resident_id)
    db.refresh(booking, with_for_update=True)
    if booking.slot_id != old_slot_id:
        raise ServiceError("This booking was just changed. Please check it and try again.")
    if booking.status != BookingStatus.SCHEDULED:
        raise ServiceError(f"This pickup is already {booking.status.replace('_', ' ')}.")
    if not slots[old_slot_id].before_cutoff(now):
        raise ServiceError(f"The cut-off for this pickup was {slots[old_slot_id].cutoff_at:%d %b %Y, %H:%M}. "
                           "It can no longer be changed or cancelled.")
    return slots


def reschedule(db: Session, booking: PickupBooking, *, slot_id: str, now: datetime | None = None) -> None:
    now = now or datetime.now()
    wanted = v.integer(slot_id, "Time slot")
    if wanted == booking.slot_id:
        raise ServiceError("Your pickup is already in this time slot. Choose a different one.")
    try:
        slots = _lock_booking(db, booking, now, wanted)
        booking.reschedule(_check_place(db, slots.get(wanted), booking.resident_id, now, moving=booking))
    except ServiceError:
        db.rollback()
        raise
    db.commit()


def cancel(db: Session, booking: PickupBooking, now: datetime | None = None) -> None:
    try:
        _lock_booking(db, booking, now or datetime.now())
    except ServiceError:
        db.rollback()
        raise
    booking.cancel()
    db.commit()


# ---------- Manager: slots ----------


def _time(value: str, label: str) -> time:
    try:
        return time.fromisoformat((value or "").strip()).replace(second=0, microsecond=0, tzinfo=None)
    except ValueError:
        raise ServiceError(f"{label} must be a valid time (HH:MM).") from None


def _capacity(value: str) -> int:
    return v.integer(value, "Capacity", min_value=1, max_value=MAX_CAPACITY)


def _cutoff(value: str) -> timedelta:
    return timedelta(hours=v.integer(value, "Cut-off", min_value=0, max_value=MAX_CUTOFF_HOURS))


def open_slots(
    db: Session, *, zone_id: str, first_date: str, last_date: str, days: list[str], start_time: str, end_time: str,
    capacity: str, cutoff_hours: str, now: datetime | None = None,
) -> tuple[int, int]:
    """Open one slot on each chosen weekday in the date range. Returns (opened, skipped).

    A day is skipped when its cut-off has passed or the zone already has an overlapping slot.
    """
    now = now or datetime.now()
    zone = db.get(ServiceZone, v.integer(zone_id, "Zone"))
    if zone is None or not zone.is_active:
        raise ServiceError("Please choose an active zone.")
    first = v.date_value(first_date, "First date")
    last = v.date_value(last_date, "Last date") if (last_date or "").strip() else first
    if first < now.date():
        raise ServiceError("The first date cannot be in the past.")
    if last < first:
        raise ServiceError("The last date must be on or after the first date.")
    if last > now.date() + timedelta(days=OPEN_AHEAD_DAYS):
        raise ServiceError(f"Slots can be opened at most {OPEN_AHEAD_DAYS} days ahead.")
    start, end = _time(start_time, "Start time"), _time(end_time, "End time")
    if end <= start:
        raise ServiceError("The end time must be after the start time.")
    places, cutoff = _capacity(capacity), _cutoff(cutoff_hours)
    weekdays = set(days or []) & set(WEEKDAYS)
    if not weekdays:
        raise ServiceError("Choose at least one weekday.")

    existing = list(db.scalars(select(PickupSlot).where(
        PickupSlot.zone_id == zone.id, PickupSlot.slot_date.between(first, last))))
    opened = skipped = 0
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        if WEEKDAYS[day.weekday()] not in weekdays:
            continue
        cutoff_at = datetime.combine(day, start) - cutoff
        overlaps = any(s.slot_date == day and s.start_time < end and s.end_time > start for s in existing)
        if cutoff_at <= now or overlaps:
            skipped += 1
            continue
        db.add(PickupSlot(zone_id=zone.id, slot_date=day, start_time=start, end_time=end, capacity=places,
                          cutoff_at=cutoff_at))
        opened += 1
    if not opened:
        raise ServiceError("No slot was opened: the chosen days have no matching weekday, are past the cut-off, "
                           "or already have a slot at that time.")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError("Someone just opened one of these slots. Please check the list and try again.") from None
    return opened, skipped


def update_slot(db: Session, slot: PickupSlot, *, capacity: str, cutoff_hours: str, is_active: bool) -> None:
    places, cutoff = _capacity(capacity), _cutoff(cutoff_hours)
    _lock_slots(db, slot.id)
    taken = _taken(db, slot)
    if places < taken:
        db.rollback()
        raise ServiceError(f"{taken} pickup(s) are already booked, so the capacity cannot be lower than {taken}.")
    slot.capacity, slot.cutoff_at, slot.is_active = places, slot.starts_at - cutoff, is_active
    db.commit()


def delete_slot(db: Session, slot: PickupSlot) -> None:
    _lock_slots(db, slot.id)
    if _taken(db, slot):
        db.rollback()
        raise ServiceError("Residents have booked this slot, so it cannot be deleted. Close it instead.")
    db.delete(slot)  # cancelled bookings stay as records without a slot
    db.commit()

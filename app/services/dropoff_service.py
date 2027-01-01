"""Business rules for #7 Recycling Centre Drop-off Appointments (owner: Esha)

Rules:
- Each centre has time slots with a capacity (how many appointments fit). Centre staff open and manage slots for
  the centre they work at; managers and administrators can do it for every centre, and assign staff to centres.
- Residents reserve a place in an open slot, up to BOOK_AHEAD_DAYS ahead and until the slot starts. A full slot takes
  no more appointments, and a resident cannot hold two appointments whose times overlap.
- A resident can cancel until the slot starts; the place is free again at once.
- Centre staff check residents in on the day of the appointment, once. The time and the staff member are recorded.
- Appointments are never deleted: cancelled, checked-in and missed ones stay as records.

Locking works as in #6 (see pickup_service.py): lock the resident, then the slot, and only then read and check.
"""
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AppointmentStatus,
    CentreStaff,
    CollectionCentre,
    DropOffAppointment,
    DropOffSlot,
    Resident,
    Role,
    User,
)
from app.services import slot_windows
from app.services import validation as v
from app.services.validation import ServiceError

BOOK_AHEAD_DAYS = 14


# ---------- Who may manage which centre ----------


def managed_centres(db: Session, user: User) -> list[CollectionCentre]:
    """Managers and administrators: all centres. Centre staff: the one they work at."""
    if user.role == Role.CENTRE_STAFF:
        return [user.centre] if user.centre else []
    return list(db.scalars(select(CollectionCentre).order_by(CollectionCentre.name)))


def can_manage(user: User, centre_id: int) -> bool:
    if user.role == Role.CENTRE_STAFF:
        return user.centre_id == centre_id
    return user.role in (Role.MANAGER, Role.ADMINISTRATOR)


def list_staff(db: Session) -> list[CentreStaff]:
    return list(db.scalars(select(CentreStaff).options(selectinload(CentreStaff.centre)).order_by(CentreStaff.name)))


def assign_staff(db: Session, staff: CentreStaff, centre_id: str) -> None:
    wanted = v.integer(centre_id, "Centre", required=False)
    if wanted is not None and db.get(CollectionCentre, wanted) is None:
        raise ServiceError("Please choose a valid centre.")
    staff.centre_id = wanted
    db.commit()


# ---------- Queries ----------


def _slots():
    return (select(DropOffSlot).options(selectinload(DropOffSlot.centre), selectinload(DropOffSlot.appointments))
            .order_by(DropOffSlot.slot_date, DropOffSlot.start_time, DropOffSlot.id))


def active_centres(db: Session) -> list[CollectionCentre]:
    return list(db.scalars(select(CollectionCentre).options(selectinload(CollectionCentre.materials))
                           .where(CollectionCentre.is_active.is_(True)).order_by(CollectionCentre.name)))


def last_centre_id(db: Session, resident: Resident) -> int | None:
    return db.scalar(select(DropOffSlot.centre_id).join(DropOffSlot.appointments)
                     .where(DropOffAppointment.resident_id == resident.id).order_by(DropOffAppointment.id.desc()).limit(1))


def bookable_slots(db: Session, centre: CollectionCentre, now: datetime | None = None) -> list[DropOffSlot]:
    """Open slots for the next days. Full ones are included, so residents see they are taken."""
    now = now or datetime.now()
    slots = db.scalars(_slots().where(
        DropOffSlot.centre_id == centre.id, DropOffSlot.is_active.is_(True),
        DropOffSlot.slot_date.between(now.date(), now.date() + timedelta(days=BOOK_AHEAD_DAYS))))
    return [s for s in slots if s.is_open(now)]


def list_slots(db: Session, centre_ids: list[int], today: date | None = None) -> list[DropOffSlot]:
    return list(db.scalars(_slots().where(DropOffSlot.centre_id.in_(centre_ids),
                                          DropOffSlot.slot_date >= (today or date.today()))))


def get_slot(db: Session, slot_id: int) -> DropOffSlot | None:
    return db.scalar(_slots().where(DropOffSlot.id == slot_id))


def _appointments():
    return select(DropOffAppointment).join(DropOffAppointment.slot).options(
        selectinload(DropOffAppointment.slot).selectinload(DropOffSlot.centre),
        selectinload(DropOffAppointment.resident), selectinload(DropOffAppointment.checked_in_by))


def get_appointment(db: Session, appointment_id: int) -> DropOffAppointment | None:
    return db.get(DropOffAppointment, appointment_id)


def my_appointments(db: Session, resident: Resident) -> list[DropOffAppointment]:
    return list(db.scalars(_appointments().where(DropOffAppointment.resident_id == resident.id)
                           .order_by(DropOffSlot.slot_date.desc(), DropOffSlot.start_time.desc(),
                                     DropOffAppointment.id.desc())))


def is_upcoming(appointment: DropOffAppointment, today: date | None = None) -> bool:
    return appointment.status == AppointmentStatus.BOOKED and appointment.slot.slot_date >= (today or date.today())


def can_cancel(appointment: DropOffAppointment, now: datetime | None = None) -> bool:
    return appointment.status == AppointmentStatus.BOOKED and (now or datetime.now()) < appointment.slot.starts_at


def appointments_on(db: Session, day: date, centre_ids: list[int]) -> list[DropOffAppointment]:
    """The appointment and check-in records of one day, in order of time."""
    return list(db.scalars(
        _appointments().join(Resident, DropOffAppointment.resident_id == Resident.id)
        .where(DropOffSlot.slot_date == day, DropOffSlot.centre_id.in_(centre_ids))
        .order_by(DropOffSlot.start_time, Resident.name, DropOffAppointment.id)))


# ---------- Locking ----------


def _lock(db: Session, slot_id: int, resident_id: int | None = None) -> DropOffSlot | None:
    db.commit()  # end the old MySQL snapshot, so the checks see what was saved while we waited
    if resident_id is not None:
        db.execute(select(Resident.__table__.c.id).where(Resident.__table__.c.id == resident_id).with_for_update())
    return db.scalar(select(DropOffSlot).where(DropOffSlot.id == slot_id).with_for_update()
                     .execution_options(populate_existing=True))


def _taken(db: Session, slot: DropOffSlot) -> int:
    return db.scalar(select(func.count()).select_from(DropOffAppointment).where(
        DropOffAppointment.slot_id == slot.id, DropOffAppointment.status != AppointmentStatus.CANCELLED)) or 0


def _lock_booked(db: Session, appointment: DropOffAppointment) -> None:
    """Lock the appointment and check nobody cancelled it or checked it in meanwhile."""
    _lock(db, appointment.slot_id, appointment.resident_id)
    db.refresh(appointment, with_for_update=True)
    if appointment.status != AppointmentStatus.BOOKED:
        raise ServiceError(f"This appointment is already {appointment.status.replace('_', ' ')}.")


# ---------- Resident ----------


def _check_place(db: Session, slot: DropOffSlot | None, resident: Resident, now: datetime) -> DropOffSlot:
    if slot is None:
        raise ServiceError("Please choose a time slot.")
    if not slot.is_open(now) or slot.slot_date > now.date() + timedelta(days=BOOK_AHEAD_DAYS):
        raise ServiceError("This time slot is not open for appointments. Please choose another one.")
    clash = db.scalar(select(DropOffAppointment.id).join(DropOffAppointment.slot).where(
        DropOffAppointment.resident_id == resident.id, DropOffAppointment.status != AppointmentStatus.CANCELLED,
        DropOffSlot.slot_date == slot.slot_date, DropOffSlot.start_time < slot.end_time,
        DropOffSlot.end_time > slot.start_time).limit(1))
    if clash is not None:
        raise ServiceError("You already have a drop-off appointment at this time.")
    if _taken(db, slot) >= slot.capacity:
        raise ServiceError("This time slot is full. Please choose another one.")
    return slot


def book(db: Session, resident: Resident, *, slot_id: str, notes: str, now: datetime | None = None) -> DropOffAppointment:
    """Resident.bookDropOff(s)"""
    now = now or datetime.now()
    wanted = v.integer(slot_id, "Time slot")
    notes = v.text(notes, "What you are bringing", required=False)
    try:
        slot = _check_place(db, _lock(db, wanted, resident.id), resident, now)
    except ServiceError:
        db.rollback()  # release the lock
        raise
    appointment = DropOffAppointment(slot=slot, resident_id=resident.id, notes=notes,
                                     status=AppointmentStatus.BOOKED.value)
    db.add(appointment)
    db.commit()
    return appointment


def cancel(db: Session, appointment: DropOffAppointment, now: datetime | None = None) -> None:
    try:
        _lock_booked(db, appointment)
        if not can_cancel(appointment, now):
            raise ServiceError("This appointment has already started, so it can no longer be cancelled.")
    except ServiceError:
        db.rollback()
        raise
    appointment.cancel()
    db.commit()


# ---------- Centre staff: check-in ----------


def check_in(db: Session, appointment: DropOffAppointment, staff: User, now: datetime | None = None) -> None:
    """CentreStaff.checkIn(a)"""
    now = now or datetime.now()
    if not can_manage(staff, appointment.slot.centre_id):
        raise PermissionError("You can only check in residents at your own centre.")
    try:
        _lock_booked(db, appointment)
        if appointment.slot.slot_date != now.date():
            raise ServiceError(f"This appointment is for {appointment.slot.slot_date:%d %b %Y}. "
                               "Residents can only be checked in on that day.")
    except ServiceError:
        db.rollback()
        raise
    appointment.check_in(staff, now)
    db.commit()


# ---------- Slots ----------


def open_slots(
    db: Session, user: User, *, centre_id: str, first_date: str, last_date: str, days: list[str], start_time: str,
    end_time: str, capacity: str, now: datetime | None = None,
) -> tuple[int, int]:
    """Open one slot on each chosen weekday in the date range. Returns (opened, skipped)."""
    now = now or datetime.now()
    centre = db.get(CollectionCentre, v.integer(centre_id, "Centre"))
    if centre is None or not centre.is_active:
        raise ServiceError("Please choose an active centre.")
    if not can_manage(user, centre.id):
        raise PermissionError("You can only open slots for your own centre.")
    window = slot_windows.read_window(first_date=first_date, last_date=last_date, days=days, start_time=start_time,
                                      end_time=end_time, capacity=capacity, now=now)
    existing = list(db.scalars(select(DropOffSlot).where(
        DropOffSlot.centre_id == centre.id, DropOffSlot.slot_date.in_(window.days))))
    opened = 0
    for day in window.days:
        if datetime.combine(day, window.start) <= now or slot_windows.overlaps(existing, day, window.start, window.end):
            continue
        db.add(DropOffSlot(centre_id=centre.id, slot_date=day, start_time=window.start, end_time=window.end,
                           capacity=window.capacity))
        opened += 1
    if not opened:
        raise ServiceError("No slot was opened: the chosen days have no matching weekday, have already started, "
                           "or already have a slot at that time.")
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError("Someone just opened one of these slots. Please check the list and try again.") from None
    return opened, len(window.days) - opened


def update_slot(db: Session, slot: DropOffSlot, *, capacity: str, is_active: bool) -> None:
    places = slot_windows.capacity_value(capacity)
    _lock(db, slot.id)
    taken = _taken(db, slot)
    if places < taken:
        db.rollback()
        raise ServiceError(f"{taken} appointment(s) are already booked, so the capacity cannot be lower than {taken}.")
    slot.capacity, slot.is_active = places, is_active
    db.commit()


def delete_slot(db: Session, slot: DropOffSlot) -> None:
    _lock(db, slot.id)
    if db.scalar(select(DropOffAppointment.id).where(DropOffAppointment.slot_id == slot.id).limit(1)) is not None:
        db.rollback()
        raise ServiceError("This slot has appointment records, so it cannot be deleted. Close it instead.")
    db.refresh(slot, ["appointments"])
    db.delete(slot)
    db.commit()

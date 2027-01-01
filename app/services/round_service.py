"""Business rules for #8 Collector Assignment & Collection Round Management (owner: Esha)

Rules:
- Managers and administrators assign scheduled pickups of today or a later day to a collector with an active account
  who is not on leave. All pickups given to a collector for one day go on the same open round.
- A pickup is on at most one round at a time. A refused pickup goes back to the "to assign" list.
- The collector accepts or refuses each stop. Accepted stops get an outcome on the day of the round or later:
  Collected, Delayed or Missed. It can be corrected until the round is closed.
- The outcome also sets the booking to completed, delayed or missed.
- A manager can take a stop off a round while it has no outcome.
- A round cannot be closed until every stop has an outcome (stops still waiting for an answer count as open).

Locking works as in #6 (see pickup_service.py). Every change to a round first locks the row of its collector, so
changes to one collector's rounds happen one after the other; the bookings are locked after that.
"""
from datetime import date, time

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AssignmentStatus,
    BookingStatus,
    CollectionRecord,
    CollectionRound,
    CollectionStop,
    Collector,
    PickupBooking,
    PickupSlot,
    Role,
    RoundStatus,
    StopOutcome,
    User,
)
from app.services import validation as v
from app.services.validation import ServiceError

MANAGER_ROLES = (Role.MANAGER, Role.ADMINISTRATOR)


def is_manager(user: User) -> bool:
    return user.role in MANAGER_ROLES


def can_view(user: User, round_: CollectionRound) -> bool:
    return is_manager(user) or round_.collector_id == user.id


# ---------- Queries ----------


def _rounds():
    booking = selectinload(CollectionRound.stops).selectinload(CollectionStop.booking)
    return select(CollectionRound).options(
        selectinload(CollectionRound.collector), booking.selectinload(PickupBooking.resident),
        booking.selectinload(PickupBooking.slot).selectinload(PickupSlot.zone))


def rounds_on(db: Session, day: date) -> list[CollectionRound]:
    return list(db.scalars(_rounds().where(CollectionRound.round_date == day).order_by(CollectionRound.id)))


def rounds_of(db: Session, collector: User, *, closed: bool = False, limit: int | None = None) -> list[CollectionRound]:
    """Open rounds: earliest first. Closed rounds: latest first."""
    wanted = RoundStatus.CLOSED if closed else RoundStatus.OPEN
    order = CollectionRound.round_date.desc() if closed else CollectionRound.round_date
    rounds = db.scalars(_rounds().where(CollectionRound.collector_id == collector.id, CollectionRound.status == wanted)
                        .order_by(order, CollectionRound.id).limit(limit))
    return [r for r in rounds if closed or r.live_stops]  # an open round without stops needs nothing from them


def get_round(db: Session, round_id: int) -> CollectionRound | None:
    return db.scalar(_rounds().where(CollectionRound.id == round_id))


def unassigned_bookings(db: Session, day: date) -> list[PickupBooking]:
    """Scheduled pickups of a day that are on nobody's round, in order of time."""
    bookings = db.scalars(
        select(PickupBooking).where(PickupBooking.scheduled_date == day, PickupBooking.status == BookingStatus.SCHEDULED)
        .options(selectinload(PickupBooking.resident),
                 selectinload(PickupBooking.slot).selectinload(PickupSlot.zone),
                 selectinload(PickupBooking.stops).selectinload(CollectionStop.round)
                 .selectinload(CollectionRound.collector)))
    return sorted((b for b in bookings if not _is_assigned(b)), key=_visit_order)


def assignable_collectors(db: Session) -> list[Collector]:
    return list(db.scalars(select(Collector).options(selectinload(Collector.zones))
                           .where(Collector.is_active.is_(True), Collector.availability_status != "on_leave")
                           .order_by(Collector.name)))


def _is_assigned(booking: PickupBooking) -> bool:
    return any(s.is_live for s in booking.stops)


def _visit_order(booking: PickupBooking) -> tuple:
    """Booked time windows first, then pickups that only have a date."""
    return (booking.slot.start_time if booking.slot else time.max, booking.address, booking.id)


# ---------- Locking ----------


def _lock_collector(db: Session, collector_id: int) -> None:
    db.commit()  # end the old MySQL snapshot, so the checks see what was saved while we waited
    table = Collector.__table__
    db.execute(select(table.c.id).where(table.c.id == collector_id).with_for_update())


def _lock_round(db: Session, round_: CollectionRound) -> None:
    """Lock the rounds of this collector, then re-read this one with its stops and check it is still open."""
    _lock_collector(db, round_.collector_id)
    if db.scalar(_rounds().where(CollectionRound.id == round_.id).execution_options(populate_existing=True)) is None:
        raise ServiceError("This round no longer exists.")
    if not round_.is_open:
        raise ServiceError("This round is closed, so it can no longer be changed.")


def _find_stop(round_: CollectionRound, stop_id: int) -> CollectionStop:
    stop = next((s for s in round_.stops if s.id == stop_id), None)
    if stop is None:
        raise ServiceError("This stop is no longer on the round.")
    return stop


def _live_stop(round_: CollectionRound, stop_id: int) -> CollectionStop:
    stop = _find_stop(round_, stop_id)
    if stop.assignment_status == AssignmentStatus.REFUSED:
        raise ServiceError("You already refused this stop.")
    if not stop.is_live:
        raise ServiceError("This pickup was moved, paused or cancelled, so it is no longer part of the round.")
    return stop


def _lock_booking(db: Session, stop: CollectionStop) -> None:
    """Lock and re-read the booking of a stop, in case the resident is changing it at this moment."""
    booking = db.scalar(select(PickupBooking).where(PickupBooking.id == stop.booking_id).with_for_update()
                        .execution_options(populate_existing=True))
    if booking is None or not stop.is_live:
        raise ServiceError("This pickup was moved, paused or cancelled, so it is no longer part of the round.")


# ---------- Manager ----------


def assign(db: Session, manager: User, *, collector_id: str, booking_ids: list[int], day: date,
           today: date | None = None) -> CollectionRound:
    """Manager.createRound(c) + assignPickup(b): put the pickups on the collector's round of that day."""
    if not is_manager(manager):
        raise PermissionError("Only managers and administrators can assign pickups.")
    if day < (today or date.today()):
        raise ServiceError("Pickups of a past day can no longer be assigned.")
    wanted = v.integer(collector_id, "Collector")
    ids = set(booking_ids or [])
    if not ids:
        raise ServiceError("Choose at least one pickup to assign.")
    try:
        _lock_collector(db, wanted)
        db.execute(select(PickupBooking.id).where(PickupBooking.id.in_(ids)).order_by(PickupBooking.id).with_for_update())

        collector = db.get(Collector, wanted, populate_existing=True)
        if collector is None or not collector.is_active:
            raise ServiceError("Please choose a registered collector with an active account.")
        if collector.availability_status == "on_leave":
            raise ServiceError(f"{collector.name} is on leave. Please choose another collector.")
        bookings = list(db.scalars(select(PickupBooking).where(PickupBooking.id.in_(ids)).options(
            selectinload(PickupBooking.slot), selectinload(PickupBooking.stops).selectinload(CollectionStop.round))
            .execution_options(populate_existing=True)))
        if len(bookings) != len(ids) or any(
                b.status != BookingStatus.SCHEDULED or b.scheduled_date != day or _is_assigned(b) for b in bookings):
            raise ServiceError("One of these pickups was just changed or assigned. Please check the list and try again.")
    except ServiceError:
        db.rollback()  # release the locks
        raise

    round_ = db.scalar(_rounds().where(
        CollectionRound.collector_id == wanted, CollectionRound.round_date == day,
        CollectionRound.status == RoundStatus.OPEN).order_by(CollectionRound.id).limit(1)
        .execution_options(populate_existing=True))
    if round_ is None:
        round_ = CollectionRound(collector_id=wanted, created_by_id=manager.id, round_date=day,
                                 status=RoundStatus.OPEN.value)
        db.add(round_)
    for booking in bookings:
        round_.stops.append(CollectionStop(booking=booking, sequence_no=0,
                                           assignment_status=AssignmentStatus.PENDING.value))
    for number, stop in enumerate(sorted(round_.stops, key=lambda s: _visit_order(s.booking)), 1):
        stop.sequence_no = number
    db.commit()
    return round_


def outside_zones(round_: CollectionRound, booking_ids: list[int]) -> int:
    """How many of these pickups are in a zone the collector does not serve (only slot pickups have a zone)."""
    served = {z.id for z in round_.collector.zones}
    return sum(s.booking_id in booking_ids and s.booking.slot is not None and s.booking.slot.zone_id not in served
               for s in round_.stops if s.is_live)


def remove_stop(db: Session, round_: CollectionRound, stop_id: int) -> bool:
    """Take a pickup off the round. Returns False when that removed the last stop, and the round with it."""
    try:
        _lock_round(db, round_)
        stop = _live_stop(round_, stop_id)
        if stop.outcome:
            raise ServiceError("This stop already has an outcome, so it cannot be removed.")
    except ServiceError:
        db.rollback()
        raise
    round_.stops.remove(stop)
    if kept := bool(round_.stops):
        db.flush()
    else:
        db.delete(round_)
    db.commit()
    return kept


# ---------- Collector ----------


def _check_own(round_: CollectionRound, collector: User) -> None:
    if round_.collector_id != collector.id:
        raise PermissionError("You can only work on your own rounds.")


def answer(db: Session, round_: CollectionRound, collector: User, stop_id: int, *, accept: bool, reason: str = "") -> None:
    """Collector.acceptStop(s) / refuseStop(s)"""
    _check_own(round_, collector)
    reason = v.text(reason, "Reason", required=False)
    try:
        _lock_round(db, round_)
        stop = _live_stop(round_, stop_id)
        if stop.assignment_status != AssignmentStatus.PENDING:
            raise ServiceError("You already accepted this stop. Ask a manager if you cannot do it.")
    except ServiceError:
        db.rollback()
        raise
    if accept:
        stop.accept()
    else:
        stop.refuse(reason)
    db.commit()


def accept_all(db: Session, round_: CollectionRound, collector: User) -> int:
    _check_own(round_, collector)
    try:
        _lock_round(db, round_)
    except ServiceError:
        db.rollback()
        raise
    waiting = [s for s in round_.live_stops if s.assignment_status == AssignmentStatus.PENDING]
    for stop in waiting:
        stop.accept()
    db.commit()
    return len(waiting)


def record_outcome(db: Session, round_: CollectionRound, collector: User, stop_id: int, *, outcome: str, note: str = "",
                   today: date | None = None) -> CollectionStop:
    _check_own(round_, collector)
    chosen = StopOutcome(v.choice(outcome, "Outcome", list(StopOutcome)))
    note = v.text(note, "Note", required=False)
    try:
        _lock_round(db, round_)
        stop = _live_stop(round_, stop_id)
        if stop.assignment_status != AssignmentStatus.ACCEPTED:
            raise ServiceError("Accept this stop first.")
        if round_.round_date > (today or date.today()):
            raise ServiceError(f"This round is on {round_.round_date:%d %b %Y}. Outcomes can be recorded from that day.")
        _lock_booking(db, stop)
        weighed = db.scalar(select(CollectionRecord.id).where(CollectionRecord.booking_id == stop.booking_id).limit(1))
        if weighed is not None and chosen != StopOutcome.COLLECTED:
            raise ServiceError("The waste of this pickup was already weighed and recorded, so it counts as collected.")
    except ServiceError:
        db.rollback()
        raise
    stop.record_outcome(chosen, note)
    db.commit()
    return stop


def booking_was_weighed(booking: PickupBooking) -> None:
    """Called by #15 when a collection is recorded for a booking: its stop on an open round is then collected."""
    for stop in booking.stops:
        if stop.round.is_open and stop.assignment_status == AssignmentStatus.ACCEPTED and stop.is_live:
            stop.record_outcome(StopOutcome.COLLECTED, stop.note)


def close_round(db: Session, round_: CollectionRound, user: User) -> None:
    if not can_view(user, round_):
        raise PermissionError("You can only close your own rounds.")
    try:
        _lock_round(db, round_)
        if not round_.can_close():
            missing = len(round_.live_stops) - round_.done_count
            raise ServiceError(f"{missing} stop(s) have no recorded outcome yet, so the round cannot be closed."
                               if missing else "This round has no stops, so there is nothing to close.")
    except ServiceError:
        db.rollback()
        raise
    round_.close()
    db.commit()

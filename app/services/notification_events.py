"""What leads to a notification (#18 Real-Time Notification System, owner: Rifa)

This is an observer: just before a session writes its changes, `_before_flush` looks at them and adds the matching
notifications to the same transaction. So the other features do not call #18, and no way of changing a booking can be
forgotten (the resident, a collector, a payment, an unpaid plan, ...). After the commit they are sent live.

    PickupBooking          booked, moved, cancelled, paused, resumed, collected, delayed, missed
                           (not the regular pickups a plan puts on the schedule by itself)
    DropOffAppointment     booked, cancelled
    PointsEntry            earned, waiting for approval, adjusted, reversed (not the points spent in the shop)
    Reward                 became available in the shop               -> all residents
    Challenge              new -> all residents; cancelled or other dates -> the teams that take part
    ChallengeParticipation a team was entered                         -> its members

Importing this module switches it on (routers/notifications.py does).
"""
from collections import defaultdict
from datetime import date

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.database import SessionLocal
from app.models import (
    AppointmentStatus,
    BookingStatus,
    Challenge,
    ChallengeParticipation,
    ChallengeStatus,
    DropOffAppointment,
    Notification,
    NotificationType,
    PickupBooking,
    PointsEntry,
    PointsEntryStatus,
    PointsEntryType,
    Reward,
    RewardCommitment,
    RewardStatus,
)
from app.services import notification_service as svc

WAITING = "new_notifications"  # key in session.info: saved, but not committed yet


def _changed(obj, *names: str) -> bool:
    return any(inspect(obj).attrs[name].history.has_changes() for name in names)


def _before(obj, name: str):
    """The value before this change (None if it was not loaded)."""
    history = inspect(obj).attrs[name].history
    return (history.deleted[0] if history.deleted else None) if history.has_changes() else getattr(obj, name)


# A new object that only has the id (slot_id=3) does not load the object itself (slot), and its default status is not
# filled in yet. _complete does both, so the rules below can rely on them.
_PARENTS = {
    PickupBooking: [("slot", "slot_id")],
    DropOffAppointment: [("slot", "slot_id")],
    PointsEntry: [("wallet", "wallet_id")],
    Reward: [("sponsor", "sponsor_id")],
    RewardCommitment: [("reward", "reward_id")],
    ChallengeParticipation: [("challenge", "challenge_id"), ("team", "team_id")],
}


def _complete(db: Session, obj) -> None:
    if type(obj) in _PARENTS and getattr(obj, "status", "") is None:
        obj.status = inspect(type(obj)).columns["status"].default.arg
    for name, id_name in _PARENTS.get(type(obj), ()):
        if getattr(obj, name) is None and getattr(obj, id_name) is not None:
            parent = inspect(type(obj)).relationships[name].mapper.class_
            set_committed_value(obj, name, db.get(parent, getattr(obj, id_name)))


# ---------- Bookings ----------

_BOOKING_TEXT = {
    BookingStatus.SCHEDULED: "is booked",
    BookingStatus.CANCELLED: "was cancelled",
    BookingStatus.PAUSED: "is paused until your plan is paid",
    BookingStatus.COMPLETED: "was collected. Thank you for recycling",
    BookingStatus.DELAYED: "is delayed",
    BookingStatus.MISSED: "was missed. You can report it under Complaints",
}


def _booking_change(booking: PickupBooking, is_new: bool) -> str | None:
    """What happened to it, as the end of a sentence."""
    if is_new:
        by_plan = booking.subscription is not None or booking.subscription_id is not None
        return None if by_plan or booking.status != BookingStatus.SCHEDULED else _BOOKING_TEXT[BookingStatus.SCHEDULED]
    if _changed(booking, "status"):
        if booking.status == BookingStatus.SCHEDULED and _before(booking, "status") == BookingStatus.PAUSED:
            return "is back on the schedule"
        return _BOOKING_TEXT.get(booking.status)
    # A slot that is deleted or whose booking is over is no move.
    if booking.status == BookingStatus.SCHEDULED and booking.slot and _changed(booking, "scheduled_date", "slot"):
        return "moved"
    return None


def _bookings(db: Session, changes: list[tuple[PickupBooking, bool]]) -> None:
    """One plan can change many pickups at once; that gives one notification, not ten."""
    groups: dict[tuple[int, str], list[PickupBooking]] = defaultdict(list)
    for booking, is_new in changes:
        if text := _booking_change(booking, is_new):
            groups[booking.resident_id or booking.resident.id, text].append(booking)
    for (resident_id, text), bookings in groups.items():
        first = min(bookings, key=lambda b: b.scheduled_date)
        if text == "moved":
            message = f"Your pickup was moved to {svc.when(first)}."
        elif len(bookings) == 1:
            message = f"Your pickup on {svc.when(first)} {text}."
        else:
            plural = text.replace("is ", "are ", 1) if text.startswith("is ") else text.replace("was ", "were ", 1)
            message = f"{len(bookings)} of your pickups, from {svc.when(first)}, {plural}."
        svc.notify(db, [resident_id], NotificationType.BOOKING, message, svc.pickup_url(first))


def _dropoff(db: Session, appointment: DropOffAppointment, is_new: bool) -> None:
    if is_new and appointment.status == AppointmentStatus.BOOKED:
        text = "is booked"
    elif not is_new and _changed(appointment, "status") and appointment.status == AppointmentStatus.CANCELLED:
        text = "was cancelled"
    else:
        return
    svc.notify(db, [appointment.resident_id or appointment.resident.id], NotificationType.BOOKING,
               f"Your drop-off at {appointment.slot.centre.name} on {svc.when(appointment)} {text}.", "/dropoffs/my")


# ---------- Points and rewards ----------


def _points(db: Session, entry: PointsEntry, is_new: bool) -> None:
    if not (is_new or _changed(entry, "status")):
        return
    if entry.status == PointsEntryStatus.REVERSED:
        message = f"An entry of {entry.points:+d} eco-points was reversed: {entry.reversal_reason}"
    elif entry.entry_type == PointsEntryType.REDEEMED:
        return  # the resident just did this in the shop
    elif entry.status == PointsEntryStatus.PENDING:
        message = f"{entry.points} eco-points are waiting for approval: {entry.description}"
    elif entry.entry_type == PointsEntryType.ADJUSTMENT:
        message = f"Your eco-points were adjusted by {entry.points:+d}: {entry.description}"
    else:
        message = f"You earned {entry.points} eco-points: {entry.description}"
    svc.notify(db, [entry.wallet.resident_id or entry.wallet.resident.id], NotificationType.POINTS, message, "/wallet")


def _reward(db: Session, reward: Reward, is_new: bool) -> None:
    if not reward.is_available() or not reward.sponsor.is_active:
        return
    was_available = (not is_new and _before(reward, "status") in (RewardStatus.ACTIVE, None)
                     and _before(reward, "stock_quantity") != 0
                     and any(c.is_valid(date.today()) for c in reward.commitments if inspect(c).persistent))
    if not was_available:
        svc.notify(db, svc.active_residents(db), NotificationType.REWARD, svc.reward_text(reward), "/rewards")


# ---------- Challenges ----------


def _challenge(db: Session, challenge: Challenge, is_new: bool) -> None:
    dates = f"{challenge.start_date:%d %b} – {challenge.end_date:%d %b %Y}"
    if is_new:
        # It has no id yet, so this links to the list.
        svc.notify(db, svc.active_residents(db), NotificationType.CHALLENGE,
                   f"New challenge: '{challenge.title}', {dates}. Enter your team!", "/challenges")
        return
    if _changed(challenge, "status") and challenge.status == ChallengeStatus.CANCELLED:
        message = f"The challenge '{challenge.title}' was cancelled."
    elif _changed(challenge, "start_date", "end_date"):
        message = f"The challenge '{challenge.title}' has new dates: {dates}."
    else:
        return
    members = [uid for p in challenge.participations for uid in svc.team_residents(p.team)]
    svc.notify(db, members, NotificationType.CHALLENGE, message, f"/challenges/{challenge.id}")


def _participation(db: Session, participation: ChallengeParticipation) -> None:
    challenge = participation.challenge
    svc.notify(db, svc.team_residents(participation.team), NotificationType.CHALLENGE,
               f"Your team {participation.team.name} takes part in '{challenge.title}'.",
               f"/challenges/{challenge.id}" if challenge.id else "/challenges")


# ---------- Session hooks ----------


@event.listens_for(SessionLocal, "before_flush")
def _before_flush(db: Session, _context, _instances) -> None:
    bookings, rewards = [], {}
    for obj in list(db.new):
        _complete(db, obj)
    for obj, is_new in [(o, True) for o in db.new] + [(o, False) for o in db.dirty]:
        if isinstance(obj, PickupBooking):
            bookings.append((obj, is_new))
        elif isinstance(obj, DropOffAppointment):
            _dropoff(db, obj, is_new)
        elif isinstance(obj, PointsEntry):
            _points(db, obj, is_new)
        elif isinstance(obj, Reward):
            rewards[obj] = is_new
        elif isinstance(obj, RewardCommitment) and is_new and obj.reward is not None:
            rewards.setdefault(obj.reward, inspect(obj.reward).pending)
        elif isinstance(obj, Challenge):
            _challenge(db, obj, is_new)
        elif isinstance(obj, ChallengeParticipation) and is_new:
            _participation(db, obj)
    _bookings(db, bookings)
    for reward, is_new in rewards.items():
        _reward(db, reward, is_new)
    db.info.setdefault(WAITING, []).extend(o for o in db.new if isinstance(o, Notification))


@event.listens_for(SessionLocal, "after_commit")
def _after_commit(db: Session) -> None:
    items: dict[int, list[dict]] = defaultdict(list)
    for notification in db.info.pop(WAITING, []):
        items[notification.user_id].append(notification.to_dict())
    if items:
        svc.push(items)


@event.listens_for(SessionLocal, "after_rollback")
def _after_rollback(db: Session) -> None:
    db.info.pop(WAITING, None)

"""Notifications for #18 Real-Time Notification System (owner: Rifa)

Rules:
- Residents are told about pickup reminders, booking changes, eco-points, available rewards and challenges.
- Everyone sees and opens only their own notifications. Opening one marks it as read; so does "Mark all as read".
- A notification is saved in the same transaction as the change it is about: if the change fails, there is none.
- After the commit it goes live to every page the user has open (WebSocket, see routers/notifications.py).
- Reminders (send_due) are sent once per pickup and day: the day before, or on the day itself if it was booked late.
  The running app checks every few minutes; `python -m scripts.check_subscriptions` does it too.

What leads to a notification is in notification_events.py.
"""
import asyncio
import logging
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.models import (
    AppointmentStatus,
    BookingStatus,
    Challenge,
    ChallengeParticipation,
    ChallengeStatus,
    DropOffAppointment,
    DropOffSlot,
    Notification,
    NotificationType,
    PickupBooking,
    Resident,
    Reward,
    RewardCommitment,
    Team,
    User,
)
from app.models.notification import MAX_TEXT
from app.services.chat_service import RoomHub

log = logging.getLogger(__name__)

SHOWN = 100
CHECK_EVERY_SECONDS = 10 * 60
FIRST_CHECK_AFTER_SECONDS = 30


# ---------- Queries and reading ----------


def unread_count(db: Session, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(Notification).where(
        Notification.user_id == user_id, Notification.is_read.is_(False))) or 0


def list_notifications(db: Session, user: User, *, unread_only: bool = False) -> list[Notification]:
    stmt = select(Notification).where(Notification.user_id == user.id).order_by(Notification.id.desc()).limit(SHOWN)
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))
    return list(db.scalars(stmt))


def get_own(db: Session, user: User, notification_id: int) -> Notification | None:
    return db.scalar(select(Notification).where(Notification.id == notification_id, Notification.user_id == user.id))


def mark_read(db: Session, notification: Notification) -> None:
    notification.mark_as_read()
    db.commit()
    push_count(notification.user_id)


def mark_all_read(db: Session, user: User) -> None:
    db.execute(update(Notification).where(Notification.user_id == user.id, Notification.is_read.is_(False))
               .values(is_read=True))
    db.commit()
    push_count(user.id)


# ---------- Making them ----------


def notify(db: Session, user_ids: Iterable[int], kind: NotificationType, message: str, url: str,
           once: str | None = None) -> None:
    """Adds one notification per user to the current transaction."""
    if len(message) > MAX_TEXT:
        message = message[:MAX_TEXT - 1] + "…"
    for user_id in sorted(set(user_ids)):
        Notification(user_id=user_id, type=kind.value, message=message, url=url, is_read=False,
                     once_key=f"{once}:{user_id}" if once else None).send(db)


def active_residents(db: Session) -> list[int]:
    return list(db.scalars(select(Resident.id).where(Resident.is_active.is_(True))))


def team_residents(team: Team) -> list[int]:
    return [m.resident_id or m.resident.id for m in team.members]


def when(booking: PickupBooking | DropOffAppointment) -> str:
    """Sat 02 Jan 2027, 08:00 – 11:00"""
    slot = booking.slot
    day = booking.scheduled_date if isinstance(booking, PickupBooking) else slot.slot_date
    return f"{day:%a %d %b %Y}" + (f", {slot.time_label}" if slot else "")


def pickup_url(booking: PickupBooking) -> str:
    return "/pickups/my" if booking.slot or booking.slot_id else "/plans"


# ---------- Reminders ----------


def _reminders(db: Session, now: datetime) -> Iterable[tuple]:
    """(once key, user ids, type, message, url) of everything that should have been sent by now."""
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    midnight = datetime.combine(today, datetime.min.time())
    days = {today: "today", tomorrow: "tomorrow"}

    for b in db.scalars(select(PickupBooking).where(
            PickupBooking.scheduled_date.in_(days), PickupBooking.status == BookingStatus.SCHEDULED)
            .options(selectinload(PickupBooking.slot))):
        if b.slot is None or datetime.combine(b.slot.slot_date, b.slot.end_time) > now:
            yield (f"pickup:{b.id}:{b.scheduled_date}", [b.resident_id], NotificationType.REMINDER,
                   f"Reminder: your waste pickup is {days[b.scheduled_date]}, {when(b)}.", pickup_url(b))

    for a in db.scalars(select(DropOffAppointment).join(DropOffAppointment.slot).where(
            DropOffSlot.slot_date.in_(days), DropOffAppointment.status == AppointmentStatus.BOOKED)
            .options(selectinload(DropOffAppointment.slot).selectinload(DropOffSlot.centre))):
        if datetime.combine(a.slot.slot_date, a.slot.end_time) > now:
            yield (f"dropoff:{a.id}:{a.slot.slot_date}", [a.resident_id], NotificationType.REMINDER,
                   f"Reminder: your drop-off at {a.slot.centre.name} is {days[a.slot.slot_date]}, {when(a)}.", "/dropoffs/my")

    # Challenges that began today or ended in the last days (in case the app was off). Those made today were just announced.
    teams = selectinload(Challenge.participations)
    for c in db.scalars(select(Challenge).where(
            Challenge.status != ChallengeStatus.CANCELLED,
            ((Challenge.start_date == today) & (Challenge.created_at < midnight))
            | Challenge.end_date.between(today - timedelta(days=3), today - timedelta(days=1)))
            .options(teams.selectinload(ChallengeParticipation.team).selectinload(Team.members),
                     teams.selectinload(ChallengeParticipation.completions))):
        for rank, p in c.get_leaderboard():
            if c.end_date < today:
                text = f"'{c.title}' has ended. {p.team.name} finished in place {rank} of {len(c.participations)}."
            else:
                text = f"'{c.title}' starts today. Tick the activities you do for {p.team.name}."
            yield (f"challenge:{c.id}:{c.state(today)}", team_residents(p.team), NotificationType.CHALLENGE, text,
                   f"/challenges/{c.id}")

    # Rewards whose commitment was entered earlier and becomes valid today.
    starting = db.scalars(select(Reward).where(Reward.commitments.any(
        (RewardCommitment.valid_from == today) & (RewardCommitment.created_at < midnight)))
        .options(selectinload(Reward.commitments), selectinload(Reward.sponsor)))
    for r in starting:
        earlier = any(c.is_valid(today) and c.valid_from < today for c in r.commitments)
        if r.is_available(today) and r.sponsor.is_active and not earlier:
            yield f"reward:{r.id}:{today}", active_residents(db), NotificationType.REWARD, reward_text(r), "/rewards"


def reward_text(reward: Reward) -> str:
    return f"'{reward.name}' is available in the Reward Shop for {reward.points_cost} eco-points."


def send_due(db: Session, now: datetime | None = None) -> int:
    """Sends the reminders that are due and were not sent yet. Returns how many."""
    db.commit()
    due = {f"{key}:{uid}": (key, uid, *rest) for key, uids, *rest in _reminders(db, now or datetime.now()) for uid in uids}
    if not due:
        return 0
    sent = set(db.scalars(select(Notification.once_key).where(Notification.once_key.in_(due))))
    new = [item for full_key, item in due.items() if full_key not in sent]
    for key, user_id, kind, message, url in new:
        notify(db, [user_id], kind, message, url, once=key)
    try:
        db.commit()
    except IntegrityError:  # another process sent them at the same moment; the next check adds what is missing
        db.rollback()
        return 0
    return len(new)


def _send_due_now() -> int:
    with SessionLocal() as db:
        return send_due(db)


async def reminder_loop() -> None:
    """Runs as long as the app runs (started in main.py)."""
    await asyncio.sleep(FIRST_CHECK_AFTER_SECONDS)
    while True:
        try:
            await run_in_threadpool(_send_due_now)
        except Exception:  # noqa: BLE001 - e.g. the database is down; try again next time
            log.exception("Could not send reminders")
        await asyncio.sleep(CHECK_EVERY_SECONDS)


# ---------- Live delivery ----------

hub = RoomHub()  # as in the chats, with the user id as the room
_loop: asyncio.AbstractEventLoop | None = None  # the app's event loop; changes are saved in other threads


def connect(websocket, user_id: int) -> None:
    global _loop
    _loop = asyncio.get_running_loop()
    hub.join(user_id, websocket, user_id)


def _read_count(user_id: int) -> int:
    with SessionLocal() as db:
        return unread_count(db, user_id)


async def _deliver(user_id: int, items: list[dict]) -> None:
    await hub.broadcast(user_id, {"type": "notifications", "items": items,
                                  "unread": await run_in_threadpool(_read_count, user_id)})


def push(items: dict[int, list[dict]]) -> None:
    """Send to the open pages of these users. Works from any thread and never waits."""
    if _loop is None or _loop.is_closed():
        return  # nobody connected yet, or this is a script
    for user_id, messages in items.items():
        if hub.online(user_id):
            asyncio.run_coroutine_threadsafe(_deliver(user_id, messages), _loop)


def push_count(user_id: int) -> None:
    """The number on the bell changed; the user's other open pages should show it too."""
    push({user_id: []})

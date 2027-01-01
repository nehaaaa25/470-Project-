"""Feature #18: Real-Time Notification System."""
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.models import (
    BookingStatus,
    CollectionCentre,
    DropOffAppointment,
    DropOffSlot,
    Notification,
    PickupBooking,
    PickupPlan,
    PickupSlot,
    PointsEntry,
    PointsEntryStatus,
    Reward,
    RewardCommitment,
    Role,
    ServiceZone,
    Subscription,
)
from app.services import (
    challenge_service,
    notification_service,
    pickup_service,
    plan_service,
    points_service,
    redemption_service,
    reward_service,
    team_service,
)
from app.services.validation import ServiceError
from tests.conftest import login

TODAY = date.today()
SOON = TODAY + timedelta(days=3)
NOON = datetime.combine(TODAY, time(12))


@pytest.fixture
def zone(db):
    zone = ServiceZone(name="Mohakhali", is_active=True)
    db.add(zone)
    db.commit()
    return zone


def _slot(db, zone, day=SOON, start=8):
    slot = PickupSlot(zone_id=zone.id, slot_date=day, start_time=time(start), end_time=time(start + 3), capacity=5,
                      cutoff_at=datetime.combine(day, time(start)))
    db.add(slot)
    db.commit()
    return slot


def _book(db, resident, slot):
    return pickup_service.book(db, resident, slot_id=str(slot.id), address="House 1", notes="")


def _texts(db, user) -> list[str]:
    """Messages of this user, oldest first."""
    return list(db.scalars(select(Notification.message).where(Notification.user_id == user.id).order_by(Notification.id)))


def _clear(db):
    for n in db.scalars(select(Notification)):
        db.delete(n)
    db.commit()


# ---------- T18 ----------


def test_rescheduled_booking_notifies_at_once_and_reading_lowers_the_count(client, db, make_user, zone):
    resident = make_user(Role.RESIDENT)
    booking, later = _book(db, resident, _slot(db, zone)), _slot(db, zone, start=14)
    _clear(db)
    login(client, resident.email)
    with client.websocket_connect("/notifications/ws") as ws:
        assert ws.receive_json() == {"type": "notifications", "items": [], "unread": 0}
        client.post(f"/pickups/bookings/{booking.id}/reschedule", data={"slot_id": later.id})
        live = ws.receive_json()
        assert live["unread"] == 1 and len(live["items"]) == 1
        assert live["items"][0]["message"] == f"Your pickup was moved to {SOON:%a %d %b %Y}, 14:00 – 17:00."

        page = client.get("/notifications")
        assert "was moved to" in page.text and "Notifications, 1 unread" in page.text
        opened = client.post(f"/notifications/{live['items'][0]['id']}/open", follow_redirects=False)
        assert opened.headers["location"] == "/pickups/my"
        assert ws.receive_json() == {"type": "notifications", "items": [], "unread": 0}  # other open pages follow
    assert "unread" not in client.get("/dashboard").text.split('id="bell"')[1][:120]
    assert "Nothing unread" in client.get("/notifications?show=unread").text


# ---------- Bookings ----------


def test_every_booking_change_and_only_real_changes(db, make_user, zone):
    resident = make_user(Role.RESIDENT)
    booking = _book(db, resident, _slot(db, zone))
    booking.notes = "Two bags"
    db.commit()
    for status in (BookingStatus.DELAYED, BookingStatus.MISSED, BookingStatus.COMPLETED):
        booking.status = status.value
        db.commit()
    second = _book(db, resident, _slot(db, zone, start=14))
    pickup_service.cancel(db, second)
    assert [t.split("– ")[1][6:] for t in _texts(db, resident)] == [
        "is booked.", "is delayed.", "was missed. You can report it under Complaints.",
        "was collected. Thank you for recycling.", "is booked.", "was cancelled."]


def test_a_failed_change_leaves_no_notification(db, make_user, zone):
    resident = make_user(Role.RESIDENT)
    slot = _slot(db, zone)
    booking = _book(db, resident, slot)
    _clear(db)
    with pytest.raises(ServiceError):
        pickup_service.reschedule(db, booking, slot_id="999")
    booking.status = BookingStatus.CANCELLED.value
    db.flush()
    db.rollback()
    assert _texts(db, resident) == [] and not db.info.get("new_notifications")


def test_plan_pickups_are_grouped(db, make_user):
    resident = make_user(Role.RESIDENT)
    plan = PickupPlan(name="Weekly", frequency="weekly", pickups_per_week=1, monthly_fee=300)
    subscription = Subscription(resident_id=resident.id, plan=plan, pickup_days="mon", start_date=TODAY, status="active",
                                next_due_date=TODAY + timedelta(days=20), grace_period_days=7, resident=resident)
    db.add(subscription)
    plan_service.sync_subscription(subscription)
    db.commit()
    assert len(subscription.bookings) > 1 and _texts(db, resident) == []  # the plan's own schedule is no news
    subscription.pause_scheduled_pickups()
    db.commit()
    subscription.resume()
    db.commit()
    paused, resumed = _texts(db, resident)
    assert paused.startswith(f"{len(subscription.bookings)} of your pickups, from")
    assert paused.endswith("are paused until your plan is paid.") and resumed.endswith("are back on the schedule.")


def test_objects_made_with_ids_only(db, make_user, zone):
    """Other code may save with slot_id=... instead of slot=...; that must not break."""
    resident, sponsor = make_user(Role.RESIDENT), make_user(Role.SPONSOR)
    wallet = points_service.get_or_create_wallet(db, resident)
    db.add_all([
        PickupBooking(resident_id=resident.id, slot_id=_slot(db, zone).id, scheduled_date=SOON, address="x",
                      pickup_type="slot"),
        PointsEntry(wallet_id=wallet.id, points=5, entry_type="earned", status="issued", description="x"),
        Reward(sponsor_id=sponsor.id, name="Cap", points_cost=20, stock_quantity=5,
               commitments=[RewardCommitment(quantity=5, valid_from=TODAY, valid_until=SOON)])])
    db.commit()
    texts = " ".join(_texts(db, resident))
    assert "08:00 – 11:00 is booked" in texts and "You earned 5" in texts and "'Cap' is available" in texts


# ---------- Points and rewards ----------


def test_points(db, make_user):
    resident, admin = make_user(Role.RESIDENT), make_user(Role.ADMINISTRATOR)
    entry = points_service.award_points(db, resident, points=50, description="5 kg plastic")
    points_service.issue_entry(db, entry, admin)
    points_service.manual_adjustment(db, entry.wallet, admin, points="-10", status="issued", description="Typo")
    points_service.award_points(db, resident, points=5, description="Bonus", status=PointsEntryStatus.ISSUED)
    wrong = points_service.award_points(db, resident, points=7, description="Twice")
    points_service.reverse_entry(db, wrong, admin, reason="Counted twice")
    assert _texts(db, resident) == [
        "50 eco-points are waiting for approval: 5 kg plastic", "You earned 50 eco-points: 5 kg plastic",
        "Your eco-points were adjusted by -10: Typo", "You earned 5 eco-points: Bonus",
        "7 eco-points are waiting for approval: Twice", "An entry of +7 eco-points was reversed: Counted twice"]


def _add_reward(db, sponsor, quantity=1):
    return redemption_service.add_reward(db, sponsor, name="Jute bag", description="", points_cost="50",
                                         quantity=str(quantity), valid_until=SOON.isoformat())


def _commit_more(db, reward, start=TODAY):
    reward_service.add_commitment(db, reward, quantity="5", valid_from=start.isoformat(), valid_until=SOON.isoformat(), note="")


def test_reward_news_only_when_it_becomes_available(db, make_user):
    sponsor, resident = make_user(Role.SPONSOR), make_user(Role.RESIDENT)
    away = make_user(Role.RESIDENT)
    away.is_active = False
    db.commit()
    news = "'Jute bag' is available in the Reward Shop for 50 eco-points."
    reward = _add_reward(db, sponsor)
    assert _texts(db, resident) == [news] and _texts(db, away) == _texts(db, sponsor) == []
    _commit_more(db, reward)  # it was available already
    assert _texts(db, resident) == [news]

    _clear(db)
    reward.stock_quantity = 0
    db.commit()
    assert _texts(db, resident) == []
    _commit_more(db, reward)  # back in stock
    assert _texts(db, resident) == [news]


def test_redeeming_is_not_reported_back(db, make_user):
    sponsor, resident = make_user(Role.SPONSOR), make_user(Role.RESIDENT)
    reward = _add_reward(db, sponsor, 3)
    points_service.award_points(db, resident, points=50, description="x", status=PointsEntryStatus.ISSUED)
    _clear(db)
    redemption_service.redeem(db, resident, reward_id=reward.id, seen_cost="50", seen_balance="50")
    assert _texts(db, resident) == []


# ---------- Challenges ----------


def _challenge(db, admin, challenge=None, start=TODAY, end=SOON):
    return challenge_service.save_challenge(db, challenge, admin, title="Plastic-Free", description="",
                                            start_date=start.isoformat(), end_date=end.isoformat(), activities="Own bag")


def test_challenge_updates(db, make_user, zone):
    admin, member, mate, other = make_user(Role.ADMINISTRATOR), *(make_user(Role.RESIDENT) for _ in range(3))
    team = team_service.create_team(db, member, name="Green", zone_id=str(zone.id))
    team_service.join_team(db, mate, team.id)
    challenge = _challenge(db, admin)
    assert all(_texts(db, r)[0].startswith("New challenge: 'Plastic-Free'") for r in (member, mate, other))
    _clear(db)
    challenge_service.join(db, challenge, member)
    _challenge(db, admin, challenge)  # saved without a change
    _challenge(db, admin, challenge, end=SOON + timedelta(days=1))
    challenge_service.cancel_challenge(db, challenge)
    assert _texts(db, member) == _texts(db, mate)
    joined, moved, cancelled = _texts(db, mate)
    assert joined == "Your team Green takes part in 'Plastic-Free'."
    assert "has new dates" in moved and "was cancelled" in cancelled
    assert _texts(db, other) == []


# ---------- Reminders ----------


def test_pickup_and_dropoff_reminders_are_sent_once(db, make_user, zone):
    resident = make_user(Role.RESIDENT)
    tomorrow = TODAY + timedelta(days=1)
    later, earlier = _slot(db, zone, tomorrow), _slot(db, zone, TODAY)
    booking = PickupBooking(resident_id=resident.id, slot=later, scheduled_date=tomorrow, address="x",
                            pickup_type="slot", status="scheduled")
    over = PickupBooking(resident_id=resident.id, slot=earlier, scheduled_date=TODAY, address="x",
                         pickup_type="slot", status="scheduled")  # ended at 11:00
    cancelled = PickupBooking(resident_id=resident.id, scheduled_date=tomorrow, address="x", status="cancelled")
    far = PickupBooking(resident_id=resident.id, scheduled_date=SOON, address="x", status="scheduled")
    centre = CollectionCentre(name="Banani Centre", address="Road 11", processing_capacity_kg=1000, opening_hours="9-5")
    drop = DropOffAppointment(resident_id=resident.id, status="booked", slot=DropOffSlot(
        centre=centre, slot_date=TODAY, start_time=time(15), end_time=time(16), capacity=2))
    db.add_all([booking, over, cancelled, far, drop])
    db.commit()
    _clear(db)
    assert notification_service.send_due(db, NOON) == 2
    assert notification_service.send_due(db, NOON) == 0
    assert set(_texts(db, resident)) == {
        f"Reminder: your waste pickup is tomorrow, {tomorrow:%a %d %b %Y}, 08:00 – 11:00.",
        f"Reminder: your drop-off at Banani Centre is today, {TODAY:%a %d %b %Y}, 15:00 – 16:00."}
    # On its own day there is no second reminder; the pickup that was far away is due two days later.
    assert notification_service.send_due(db, NOON + timedelta(days=1)) == 0
    assert notification_service.send_due(db, NOON + timedelta(days=2)) == 1


def test_challenge_start_and_result(db, make_user, zone):
    admin, member, rival = make_user(Role.ADMINISTRATOR), make_user(Role.RESIDENT), make_user(Role.RESIDENT)
    team_service.create_team(db, member, name="Green", zone_id=str(zone.id))
    team_service.create_team(db, rival, name="Blue", zone_id=str(zone.id))
    challenge = _challenge(db, admin)
    for resident in (member, rival):
        challenge_service.join(db, challenge, resident)
    challenge_service.complete_activity(db, challenge, member, challenge.activities[0].id)
    _clear(db)
    assert notification_service.send_due(db, NOON) == 0  # made today: everyone was just told
    challenge.created_at = datetime.now() - timedelta(days=2)
    db.commit()
    assert notification_service.send_due(db, NOON) == 2
    after = datetime.combine(SOON + timedelta(days=1), time(9))
    assert notification_service.send_due(db, after) == 2 and notification_service.send_due(db, after) == 0
    assert _texts(db, member) == ["'Plastic-Free' starts today. Tick the activities you do for Green.",
                                  "'Plastic-Free' has ended. Green finished in place 1 of 2."]
    assert _texts(db, rival)[1].endswith("Blue finished in place 2 of 2.")


def test_reward_with_a_later_start(db, make_user):
    sponsor, resident = make_user(Role.SPONSOR), make_user(Role.RESIDENT)
    reward = Reward(name="Cap", points_cost=20, stock_quantity=5)
    reward.commitments = [RewardCommitment(quantity=5, valid_from=SOON, valid_until=SOON + timedelta(days=9))]
    sponsor.rewards.append(reward)
    db.commit()
    assert _texts(db, resident) == [] and notification_service.send_due(db, NOON) == 0
    assert notification_service.send_due(db, datetime.combine(SOON, time(9))) == 1
    assert _texts(db, resident) == ["'Cap' is available in the Reward Shop for 20 eco-points."]


# ---------- Privacy ----------


def test_only_own_notifications(client, db, make_user):
    owner, other = make_user(Role.RESIDENT), make_user(Role.RESIDENT)
    for text in ("<b>Private</b>", "Second"):
        points_service.award_points(db, owner, points=5, description=text, status=PointsEntryStatus.ISSUED)
    first = db.scalar(select(Notification.id).where(Notification.user_id == owner.id).limit(1))
    login(client, other.email)
    assert "Private" not in client.get("/notifications").text
    assert client.post(f"/notifications/{first}/open").status_code == 404
    client.post("/notifications/read-all")
    db.expire_all()
    assert notification_service.unread_count(db, owner.id) == 2
    login(client, owner.email)
    page = client.get("/notifications").text
    assert "&lt;b&gt;Private" in page and "<b>Private" not in page
    assert "Mark all as read" not in client.post("/notifications/read-all").text
    db.expire_all()
    assert notification_service.unread_count(db, owner.id) == 0


def test_live_messages_reach_only_their_owner(client, db, make_user):
    owner, other = make_user(Role.RESIDENT), make_user(Role.RESIDENT)
    login(client, owner.email)
    with client.websocket_connect("/notifications/ws") as mine:
        mine.receive_json()
        login(client, other.email)
        with client.websocket_connect("/notifications/ws") as theirs:
            theirs.receive_json()
            points_service.award_points(db, owner, points=5, description="Mine", status=PointsEntryStatus.ISSUED)
            points_service.award_points(db, other, points=6, description="Theirs", status=PointsEntryStatus.ISSUED)
            assert mine.receive_json()["items"][0]["message"] == "You earned 5 eco-points: Mine"
            assert theirs.receive_json()["items"][0]["message"] == "You earned 6 eco-points: Theirs"


def test_visitors_and_other_roles_have_no_bell(client, db, make_user):
    client.post("/logout")
    for role in (None, Role.MANAGER, Role.COLLECTOR, Role.ADMINISTRATOR):
        if role:
            login(client, make_user(role).email)
            assert client.get("/notifications").status_code == 403
        assert 'id="bell"' not in client.get("/").text
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect("/notifications/ws") as ws:
                ws.receive_json()
        assert closed.value.code == 1008

"""Feature #8: Collector Assignment & Collection Round Management (assigning, answering, outcomes, closing)."""
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from app.models import BookingStatus, CollectionRound, CollectionStop, MaterialCategory, PickupBooking, Role
from app.services import history_service
from app.services import round_service as svc
from app.services.validation import ServiceError
from tests.conftest import login

TODAY = date.today()
TOMORROW = TODAY + timedelta(days=1)


def _booking(db, resident, day=TODAY, status="scheduled", address="House 1, Dhaka"):
    booking = PickupBooking(resident_id=resident.id, pickup_type="extra", scheduled_date=day, address=address, status=status)
    db.add(booking)
    db.commit()
    return booking


def _assign(client, collector, *bookings, day=TODAY):
    return client.post("/rounds/assign", data={"day": day.isoformat(), "collector_id": collector.id,
                                               "booking_ids": [b.id for b in bookings]})


def _act(client, stop, action, **data):
    return client.post(f"/rounds/{stop.round_id}/stops/{stop.id}/{action}", data=data)


def _fresh(db, model, id_):
    db.expire_all()
    return db.get(model, id_)


@pytest.fixture
def team(make_user):
    return make_user(Role.MANAGER), make_user(Role.COLLECTOR, name="Rahim"), make_user(Role.RESIDENT)


def _round(db, team, count=2, *, day=TODAY, accepted=True):
    manager, collector, resident = team
    bookings = [_booking(db, resident, day, address=f"House {n}") for n in range(1, count + 1)]
    round_ = svc.assign(db, manager, collector_id=str(collector.id), booking_ids=[b.id for b in bookings], day=day)
    if accepted:
        svc.accept_all(db, round_, collector)
    return round_


def test_round_from_assignment_to_closing(client, db, team):
    manager, collector, resident = team
    a, b = _booking(db, resident, address="House A"), _booking(db, resident, address="House B")
    login(client, manager.email)
    assert "House A" in client.get("/rounds").text
    assert "2 pickup(s) assigned to Rahim" in _assign(client, collector, a, b).text
    round_ = db.scalar(select(CollectionRound))
    first, second = round_.stops
    assert [(s.sequence_no, s.booking_id, s.assignment_status) for s in (first, second)] == [(1, a.id, "pending"), (2, b.id, "pending")]

    login(client, collector.email)
    assert "Stops to accept" in client.get("/dashboard").text
    assert "Accept this stop first" in _act(client, first, "outcome", outcome="collected").text
    assert "2 stop(s) accepted" in client.post(f"/rounds/{round_.id}/accept-all").text
    assert "marked as collected" in _act(client, first, "outcome", outcome="collected").text

    # SRS T8: closing while one stop has no outcome is refused
    assert "1 stop(s) have no recorded outcome" in client.post(f"/rounds/{round_.id}/close").text
    assert _fresh(db, CollectionRound, round_.id).status == "open"

    assert "marked as missed" in _act(client, second, "outcome", outcome="missed", note="Gate locked").text
    assert "Round closed" in client.post(f"/rounds/{round_.id}/close").text
    round_ = _fresh(db, CollectionRound, round_.id)
    assert round_.status == "closed" and round_.closed_at
    assert [s.booking.status for s in round_.stops] == ["completed", "missed"]
    assert "round is closed" in _act(client, second, "outcome", outcome="collected").text

    login(client, resident.email)
    assert client.get(f"/complaints/new?booking_id={b.id}").status_code == 200  # a missed pickup can be reported (#9)


def test_refused_stop_goes_back_to_the_manager(client, db, team, make_user):
    manager, collector, _ = team
    other = make_user(Role.COLLECTOR, name="Karim")
    round_ = _round(db, team, 1, accepted=False)
    stop = round_.stops[0]
    login(client, collector.email)
    assert "Stop refused" in _act(client, stop, "answer", choice="refuse", reason="Truck is full").text
    assert "already refused" in _act(client, stop, "answer", choice="accept").text
    assert _act(client, stop, "answer", choice="maybe").status_code == 400

    login(client, manager.email)
    assert "Refused by Rahim: Truck is full" in client.get("/rounds").text
    assert "assigned to Karim" in _assign(client, other, stop.booking).text
    assert "just changed or assigned" in _assign(client, collector, stop.booking).text  # on one round at a time


def test_what_can_be_assigned(client, db, team, make_user):
    manager, collector, resident = team
    login(client, manager.email)
    for booking in (_booking(db, resident, status="cancelled"), _booking(db, resident, TOMORROW)):
        assert "just changed or assigned" in _assign(client, collector, booking).text
    good = _booking(db, resident)
    assert "at least one pickup" in _assign(client, collector).text
    assert "registered collector" in _assign(client, resident, good).text
    yesterday = TODAY - timedelta(days=1)
    assert "past day" in _assign(client, collector, _booking(db, resident, yesterday), day=yesterday).text
    for changes, message in (({"availability_status": "on_leave"}, "is on leave"), ({"is_active": False}, "active account")):
        away = make_user(Role.COLLECTOR)
        for key, value in changes.items():
            setattr(db.merge(away), key, value)
        db.commit()
        assert message in _assign(client, away, good).text
    assert db.scalar(select(func.count()).select_from(CollectionStop)) == 0

    _assign(client, collector, good)
    _assign(client, collector, _booking(db, resident))
    assert db.scalar(select(func.count()).select_from(CollectionRound)) == 1  # same collector and day: same round


def test_outcomes_start_on_the_day_and_can_be_corrected(db, team):
    _, collector, _ = team
    round_ = _round(db, team, 1, day=TOMORROW)
    stop = round_.stops[0]
    with pytest.raises(ServiceError, match="from that day"):
        svc.record_outcome(db, round_, collector, stop.id, outcome="collected")
    with pytest.raises(ServiceError):
        svc.record_outcome(db, round_, collector, stop.id, outcome="lost", today=TOMORROW)
    svc.record_outcome(db, round_, collector, stop.id, outcome="delayed", note="Traffic", today=TOMORROW)
    assert (stop.booking.status, stop.note) == ("delayed", "Traffic")
    svc.record_outcome(db, round_, collector, stop.id, outcome="collected", today=TOMORROW)
    assert (stop.booking.status, stop.note) == ("completed", None)


def test_changed_booking_does_not_block_closing(db, team):
    manager, collector, _ = team
    round_ = _round(db, team, 3)
    cancelled, moved, kept = round_.stops
    cancelled.booking.status = BookingStatus.CANCELLED.value
    moved.booking.scheduled_date = TOMORROW
    db.commit()
    with pytest.raises(ServiceError, match="moved, paused or cancelled"):
        svc.record_outcome(db, round_, collector, cancelled.id, outcome="collected")
    assert svc.unassigned_bookings(db, TOMORROW) == [moved.booking]  # needs a collector on its new day
    with pytest.raises(ServiceError, match="1 stop"):
        svc.close_round(db, round_, collector)
    svc.record_outcome(db, round_, collector, kept.id, outcome="collected")
    svc.close_round(db, round_, manager)
    assert round_.status == "closed"


def test_manager_removes_stops(client, db, team):
    round_ = _round(db, team, 2)
    first, second = round_.stops
    svc.record_outcome(db, round_, team[1], first.id, outcome="collected")
    login(client, team[0].email)
    assert "cannot be removed" in _act(client, first, "remove").text
    assert "back on the list" in _act(client, second, "remove").text
    other = _round(db, team, 1, day=TOMORROW)
    _act(client, other.stops[0], "remove")
    assert db.scalar(select(func.count()).select_from(CollectionRound)) == 1  # an empty round disappears
    db.delete(first.booking)
    db.commit()  # deleting a booking (e.g. a changed plan, #1) also deletes its stop
    assert db.scalar(select(func.count()).select_from(CollectionStop)) == 0


def test_weighed_collection_marks_the_stop(client, db, team):
    _, collector, resident = team
    db.add(MaterialCategory(name="Paper", is_recyclable=True, points_per_kg=5))
    db.commit()
    round_ = _round(db, team, 2)
    first, second = round_.stops
    svc.record_outcome(db, round_, collector, first.id, outcome="collected")
    login(client, collector.email)
    page = client.get(f"/rounds/{round_.id}").text
    assert f"/history/record?resident_id={resident.id}&amp;booking_id={first.booking_id}" in page.replace("&booking", "&amp;booking")
    form = client.get(f"/history/record?resident_id={resident.id}&booking_id={first.booking_id}").text
    assert f'value="{first.booking_id}" selected' in form
    assert [b.id for b in history_service.eligible_bookings_for_resident(db, resident.id)] == [second.booking_id, first.booking_id]

    material = db.scalar(select(MaterialCategory))
    client.post("/history/record", data={
        "resident_id": resident.id, "booking_id": second.booking_id, "collected_date": TODAY.isoformat(),
        "points_status": "issued", "material_id": material.id, "weight_kg": "4", "item_quality": "properly_sorted", "item_note": ""})
    assert _fresh(db, CollectionStop, second.id).outcome == "collected"
    assert "already weighed" in _act(client, second, "outcome", outcome="missed").text
    assert [b.id for b in history_service.eligible_bookings_for_resident(db, resident.id)] == [first.booking_id]


def test_access(client, db, team, make_user):
    round_ = _round(db, team, 1)
    stop = round_.stops[0]
    assert client.get("/rounds", follow_redirects=False).status_code == 303
    login(client, team[2].email)
    assert client.get("/rounds").status_code == 403
    login(client, make_user(Role.COLLECTOR).email)
    assert client.get(f"/rounds/{round_.id}").status_code == 403
    assert _act(client, stop, "outcome", outcome="collected").status_code == 403
    assert client.post(f"/rounds/{round_.id}/close").status_code == 403
    assert client.post("/rounds/assign", data={}).status_code == 403
    login(client, team[0].email)
    assert client.get(f"/rounds/{round_.id}").status_code == 200
    assert _act(client, stop, "outcome", outcome="collected").status_code == 403  # only the collector records outcomes
    assert client.get("/rounds/999").status_code == 404

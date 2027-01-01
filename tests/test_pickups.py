"""Feature #6: Waste Pickup Booking (slots, capacity, cut-off, moving and cancelling)."""
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import func, select

from app.models import BookingStatus, PickupBooking, PickupSlot, Role, ServiceZone
from app.services import pickup_service as svc
from app.services.validation import ServiceError
from tests.conftest import login

TODAY = date.today()
SOON = TODAY + timedelta(days=3)


def _zone(db, name="Mohakhali", active=True):
    zone = ServiceZone(name=name, is_active=active)
    db.add(zone)
    db.commit()
    return zone


def _slot(db, zone, day=SOON, start=8, *, capacity=2, cutoff_hours=12, active=True):
    slot = PickupSlot(zone_id=zone.id, slot_date=day, start_time=time(start), end_time=time(start + 3), capacity=capacity,
                      cutoff_at=datetime.combine(day, time(start)) - timedelta(hours=cutoff_hours), is_active=active)
    db.add(slot)
    db.commit()
    return slot


def _book(client, slot, **data):
    return client.post("/pickups/book", data={"slot_id": slot.id, "address": "House 1, Dhaka", "notes": "", **data})


def _free(db, slot):
    db.expire_all()
    return svc.get_slot(db, slot.id).available_spots


def test_resident_books_moves_and_cancels(client, db, as_role):
    zone = _zone(db)
    a, b = _slot(db, zone), _slot(db, zone, start=14)
    resident = as_role(Role.RESIDENT)
    assert "2 of 2 places free" in client.get("/pickups").text

    r = _book(client, a, notes="2 bags of paper")
    assert "Pickup booked" in r.text and "08:00 – 11:00" in r.text and "2 bags of paper" in r.text
    booking = db.scalar(select(PickupBooking))
    assert (booking.resident_id, booking.slot_id, booking.scheduled_date, booking.status, booking.pickup_type) == (
        resident.id, a.id, SOON, "scheduled", "slot")
    assert (_free(db, a), _free(db, b)) == (1, 2)

    page = client.get(f"/pickups/bookings/{booking.id}/reschedule").text
    assert "Your current time" in page
    assert "Pickup moved" in client.post(f"/pickups/bookings/{booking.id}/reschedule", data={"slot_id": b.id}).text
    assert (_free(db, a), _free(db, b)) == (2, 1)  # both slots update at once
    assert "already in this time slot" in client.post(f"/pickups/bookings/{booking.id}/reschedule", data={"slot_id": b.id}).text

    # It also shows on the pickup plan page (#1), with its time
    assert "14:00 – 17:00" in client.get("/plans").text
    assert "Booked pickup slots" in client.get("/dashboard").text

    assert "Pickup cancelled" in client.post(f"/pickups/bookings/{booking.id}/cancel").text
    assert _free(db, b) == 2
    assert "already cancelled" in client.post(f"/pickups/bookings/{booking.id}/cancel").text


def test_last_place_then_full(client, db, make_user, as_role):
    """SRS T6: the last place is taken, then a second resident tries the same slot."""
    zone = _zone(db)
    slot, other = _slot(db, zone, capacity=1), _slot(db, zone, start=14)
    first = as_role(Role.RESIDENT)
    assert "Pickup booked" in _book(client, slot).text

    as_role(Role.RESIDENT)
    assert "Full" in client.get("/pickups").text
    r = _book(client, slot)
    assert r.status_code == 400 and "slot is full" in r.text
    _book(client, other)
    mine = db.scalar(select(PickupBooking).where(PickupBooking.slot_id == other.id))
    assert "slot is full" in client.post(f"/pickups/bookings/{mine.id}/reschedule", data={"slot_id": slot.id}).text
    db.expire_all()
    assert mine.slot_id == other.id  # a refused move changes nothing

    # The place is free again once the first resident cancels
    login(client, first.email)
    client.post(f"/pickups/bookings/{db.scalar(select(PickupBooking.id).where(PickupBooking.slot_id == slot.id))}/cancel")
    login(client, mine.resident.email)
    assert "Pickup moved" in client.post(f"/pickups/bookings/{mine.id}/reschedule", data={"slot_id": slot.id}).text


def test_cutoff_is_enforced(db, make_user):
    """SRS T6: late changes are refused, right up to the minute."""
    zone = _zone(db)
    slot, later = _slot(db, zone), _slot(db, zone, SOON + timedelta(days=1))
    resident = make_user(Role.RESIDENT)
    minute = timedelta(minutes=1)
    data = {"slot_id": str(slot.id), "address": "House 1", "notes": ""}

    with pytest.raises(ServiceError, match="not open"):
        svc.book(db, resident, **data, now=slot.cutoff_at)
    booking = svc.book(db, resident, **data, now=slot.cutoff_at - minute)
    with pytest.raises(ServiceError, match="cut-off"):
        svc.cancel(db, booking, now=slot.cutoff_at)
    with pytest.raises(ServiceError, match="cut-off"):
        svc.reschedule(db, booking, slot_id=str(later.id), now=slot.cutoff_at)
    assert booking.status == BookingStatus.SCHEDULED and booking.slot_id == slot.id
    svc.reschedule(db, booking, slot_id=str(later.id), now=slot.cutoff_at - minute)
    svc.cancel(db, booking, now=later.cutoff_at - minute)
    assert booking.status == BookingStatus.CANCELLED


def test_refused_bookings(client, db, as_role):
    zone, gulshan, off = _zone(db), _zone(db, "Gulshan"), _zone(db, "Old zone", active=False)
    slot = _slot(db, zone)
    same_time = _slot(db, gulshan, start=9)
    as_role(Role.RESIDENT)
    for refused in (_slot(db, zone, start=17, active=False), _slot(db, off), _slot(db, zone, TODAY - timedelta(days=1)),
                    _slot(db, zone, TODAY + timedelta(days=svc.BOOK_AHEAD_DAYS + 1))):
        assert "not open for booking" in _book(client, refused).text
    assert "choose a time slot" in client.post("/pickups/book", data={"slot_id": "999", "address": "x"}).text
    assert "Time slot is required" in client.post("/pickups/book", data={"address": "x"}).text
    assert "Pickup address is required" in _book(client, slot, address=" ").text
    assert db.scalar(select(func.count()).select_from(PickupBooking)) == 0
    _book(client, slot)
    assert "already have a pickup booked at this time" in _book(client, slot).text
    assert "already have a pickup booked at this time" in _book(client, same_time).text


def test_access_rules(client, db, as_role):
    zone = _zone(db)
    slot = _slot(db, zone)
    as_role(Role.RESIDENT)
    _book(client, slot)
    booking_id = db.scalar(select(PickupBooking.id))
    assert client.get(f"/pickups/slots/{slot.id}").status_code == 403
    assert client.post("/pickups/slots", data={}).status_code == 403
    assert client.post(f"/pickups/slots/{slot.id}/delete").status_code == 403

    as_role(Role.RESIDENT)
    assert client.get(f"/pickups/bookings/{booking_id}/reschedule").status_code == 403
    assert client.post(f"/pickups/bookings/{booking_id}/reschedule", data={"slot_id": slot.id}).status_code == 403
    assert client.post(f"/pickups/bookings/{booking_id}/cancel").status_code == 403
    as_role(Role.MANAGER)
    assert client.get("/pickups/my").status_code == 403
    assert client.post(f"/pickups/bookings/{booking_id}/cancel").status_code == 403
    as_role(Role.COLLECTOR)
    assert client.get("/pickups").status_code == 403
    client.post("/logout")
    assert "/login" in str(client.get("/pickups").url)


def test_plan_pickups_are_not_slot_bookings(client, db, as_role):
    resident = as_role(Role.RESIDENT)
    plain = PickupBooking(resident_id=resident.id, pickup_type="regular", scheduled_date=SOON, address="x")
    db.add(plain)
    db.commit()
    assert client.post(f"/pickups/bookings/{plain.id}/cancel").status_code == 404


def test_manager_opens_and_manages_slots(client, db, make_user, as_role):
    zone = _zone(db)
    manager = as_role(Role.MANAGER)
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    first = TODAY + timedelta(days=2)
    data = {"zone_id": zone.id, "first_date": first.isoformat(), "last_date": (first + timedelta(days=6)).isoformat(),
            "days": days, "start_time": "08:00", "end_time": "11:00", "capacity": "3", "cutoff_hours": "12"}
    for bad, message in (({"end_time": "08:00"}, "after the start"), ({"capacity": "0"}, "at least 1"),
                         ({"days": []}, "at least one weekday"), ({"zone_id": ""}, "Zone is required"),
                         ({"start_time": "late"}, "valid time"), ({"cutoff_hours": "-1"}, "at least 0"),
                         ({"first_date": (TODAY - timedelta(days=1)).isoformat()}, "in the past"),
                         ({"last_date": TODAY.isoformat()}, "on or after the first"),
                         ({"last_date": (TODAY + timedelta(days=61)).isoformat()}, "at most 60 days")):
        r = client.post("/pickups/slots", data={**data, **bad})
        assert r.status_code == 400 and message in r.text, bad
    assert "7 slot(s) opened" in client.post("/pickups/slots", data=data).text
    assert "No slot was opened" in client.post("/pickups/slots", data={**data, "start_time": "10:00", "end_time": "12:00"}).text
    assert "7 slot(s) opened" in client.post("/pickups/slots", data={**data, "start_time": "11:00", "end_time": "14:00"}).text

    slot = db.scalar(select(PickupSlot).order_by(PickupSlot.slot_date, PickupSlot.start_time))
    assert slot.cutoff_at == datetime.combine(first, time(8)) - timedelta(hours=12)
    residents = [make_user(Role.RESIDENT, name=f"Booker {i}") for i in range(2)]
    for resident in residents:
        svc.book(db, resident, slot_id=str(slot.id), address="House 9", notes="")
    page = client.get(f"/pickups/slots/{slot.id}").text
    assert "2 of 3 places booked" in page and "Booker 1" in page

    url = f"/pickups/slots/{slot.id}"
    assert "cannot be lower than 2" in client.post(url, data={"capacity": "1", "cutoff_hours": "12", "is_active": "true"}).text
    assert "cannot be deleted" in client.post(f"{url}/delete").text
    assert "booked pickups in this zone" in client.post(f"/zones/{zone.id}/delete").text
    assert "updated" in client.post(url, data={"capacity": "2", "cutoff_hours": "6"}).text  # closed
    db.expire_all()
    assert (slot.capacity, slot.cutoff_hours, slot.is_active) == (2, 6, False)
    login(client, residents[0].email)
    client.post(f"/pickups/bookings/{db.scalar(select(PickupBooking.id).where(PickupBooking.resident_id == residents[0].id))}/cancel")
    login(client, manager.email)
    empty = db.scalar(select(PickupSlot).where(PickupSlot.id != slot.id))
    assert "Time slot deleted" in client.post(f"/pickups/slots/{empty.id}/delete").text


def test_zone_with_only_empty_slots_can_be_deleted(client, db, as_role):
    zone = _zone(db)
    _slot(db, zone)
    as_role(Role.MANAGER)
    assert "deleted" in client.post(f"/zones/{zone.id}/delete").text
    assert db.scalar(select(func.count()).select_from(PickupSlot)) == 0


def test_missed_slot_pickup_can_be_reported(client, db, as_role):
    """#9 works with slot bookings too, and shows the booked time."""
    resident = as_role(Role.RESIDENT)
    slot = _slot(db, _zone(db), TODAY - timedelta(days=1))
    db.add(PickupBooking(resident_id=resident.id, slot_id=slot.id, pickup_type="slot", scheduled_date=slot.slot_date,
                         address="House 1"))
    db.commit()
    assert "Report missed" in client.get("/pickups/my").text
    assert "08:00 – 11:00" in client.get("/complaints/new").text

"""Feature #7: Recycling Centre Drop-off Appointments (capacity, cancelling, check-in, records)."""
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import func, select

from app.models import CentreStaff, CollectionCentre, DropOffAppointment, DropOffSlot, Role
from app.services import dropoff_service as svc
from app.services.validation import ServiceError
from tests.conftest import login

TODAY = date.today()
SOON = TODAY + timedelta(days=3)


def _centre(db, name="Mohakhali Hub", active=True):
    centre = CollectionCentre(name=name, address="Plot 7", opening_hours="9-5", processing_capacity_kg=100, is_active=active)
    db.add(centre)
    db.commit()
    return centre


def _slot(db, centre, day=SOON, start=10, *, capacity=2, active=True):
    slot = DropOffSlot(centre_id=centre.id, slot_date=day, start_time=time(start), end_time=time(start + 2),
                       capacity=capacity, is_active=active)
    db.add(slot)
    db.commit()
    return slot


def _book(client, slot, notes=""):
    return client.post("/dropoffs/book", data={"slot_id": slot.id, "notes": notes})


def _appointment(db, resident, slot, status="booked"):
    """Added directly, so tests can use slots that have already started."""
    a = DropOffAppointment(resident_id=resident.id, slot_id=slot.id, status=status)
    db.add(a)
    db.commit()
    return a


def _free(db, slot):
    db.expire_all()
    return svc.get_slot(db, slot.id).available_spots


def test_resident_books_and_cancels(client, db, as_role):
    slot = _slot(db, _centre(db))
    resident = as_role(Role.RESIDENT)
    assert "2 of 2 places free" in client.get("/dropoffs").text
    r = _book(client, slot, "3 bags of cardboard")
    assert "Drop-off booked at Mohakhali Hub" in r.text and "3 bags of cardboard" in r.text
    appointment = db.scalar(select(DropOffAppointment))
    assert (appointment.resident_id, appointment.slot_id, appointment.status) == (resident.id, slot.id, "booked")
    assert _free(db, slot) == 1
    assert "Booked drop-offs" in client.get("/dashboard").text
    assert "already have a drop-off appointment" in _book(client, slot).text

    assert "Appointment cancelled" in client.post(f"/dropoffs/{appointment.id}/cancel").text
    assert _free(db, slot) == 2
    assert "already cancelled" in client.post(f"/dropoffs/{appointment.id}/cancel").text
    assert "Drop-off booked" in _book(client, slot).text  # can book again after cancelling


def test_capacity_and_refused_bookings(client, db, as_role):
    centre, other, closed = _centre(db), _centre(db, "Gulshan Point"), _centre(db, "Old centre", active=False)
    slot = _slot(db, centre, capacity=1)
    as_role(Role.RESIDENT)
    _book(client, slot)
    assert "at this time" in _book(client, _slot(db, other, start=11)).text  # overlaps, at another centre

    as_role(Role.RESIDENT)
    assert "Full" in client.get(f"/dropoffs?centre={centre.id}").text
    r = _book(client, slot)
    assert r.status_code == 400 and "slot is full" in r.text
    for refused in (_slot(db, centre, start=14, active=False), _slot(db, closed), _slot(db, centre, TODAY - timedelta(days=1)),
                    _slot(db, centre, TODAY + timedelta(days=svc.BOOK_AHEAD_DAYS + 1))):
        assert "not open for appointments" in _book(client, refused).text
    assert "choose a time slot" in client.post("/dropoffs/book", data={"slot_id": "999"}).text
    assert "Time slot is required" in client.post("/dropoffs/book", data={}).text
    assert db.scalar(select(func.count()).select_from(DropOffAppointment)) == 1


def test_booking_and_cancelling_stop_when_the_slot_starts(db, make_user):
    slot = _slot(db, _centre(db))
    resident = make_user(Role.RESIDENT)
    with pytest.raises(ServiceError, match="not open"):
        svc.book(db, resident, slot_id=str(slot.id), notes="", now=slot.starts_at)
    a = svc.book(db, resident, slot_id=str(slot.id), notes="", now=slot.starts_at - timedelta(minutes=1))
    with pytest.raises(ServiceError, match="already started"):
        svc.cancel(db, a, now=slot.starts_at)
    assert a.status == "booked"


def test_centre_staff_check_in(client, db, make_user, as_role):
    """SRS T7: centre staff check in a resident with an appointment; the time is recorded."""
    hub, other = _centre(db), _centre(db, "Gulshan Point")
    today_slot, later, elsewhere = _slot(db, hub, TODAY), _slot(db, hub), _slot(db, other, TODAY)
    resident = make_user(Role.RESIDENT, name="Rina Akter")
    a, future, away = (_appointment(db, resident, s) for s in (today_slot, later, elsewhere))
    cancelled = _appointment(db, resident, today_slot, "cancelled")

    staff = as_role(Role.CENTRE_STAFF)
    assert "not assigned to a centre" in client.get("/dropoffs").text
    assert client.post(f"/dropoffs/{a.id}/check-in").status_code == 403
    db.get(CentreStaff, staff.id).centre_id = hub.id
    db.commit()

    page = client.get("/dropoffs").text
    assert "Rina Akter" in page and "0 of 1 checked in" in page and "Mohakhali Hub" in page
    assert "Gulshan Point" not in client.get(f"/dropoffs?centre={other.id}").text
    assert "Your centre" in client.get("/dashboard").text

    r = client.post(f"/dropoffs/{a.id}/check-in").text
    assert "Rina Akter checked in" in r and "1 of 1 checked in" in r
    db.expire_all()
    assert (a.status, a.checked_in_by_id) == ("checked_in", staff.id)
    assert abs(datetime.now() - a.checked_in_at) < timedelta(minutes=1)

    assert "already checked in" in client.post(f"/dropoffs/{a.id}/check-in").text
    assert "already cancelled" in client.post(f"/dropoffs/{cancelled.id}/check-in").text
    assert "only be checked in on that day" in client.post(f"/dropoffs/{future.id}/check-in").text
    assert client.post(f"/dropoffs/{away.id}/check-in").status_code == 403  # another centre
    assert client.post("/dropoffs/999/check-in").status_code == 404

    # A manager can check in anywhere; the resident sees the record and cannot cancel it
    as_role(Role.MANAGER)
    assert "checked in" in client.post(f"/dropoffs/{away.id}/check-in").text
    login(client, resident.email)
    assert "Checked in" in client.get("/dropoffs/my").text
    assert "already checked in" in client.post(f"/dropoffs/{a.id}/cancel").text


def test_past_records_are_kept(client, db, make_user, as_role):
    yesterday = TODAY - timedelta(days=1)
    slot = _slot(db, _centre(db), yesterday)
    a = _appointment(db, make_user(Role.RESIDENT, name="Late Person"), slot)
    as_role(Role.MANAGER)
    page = client.get(f"/dropoffs?day={yesterday.isoformat()}").text
    assert "Late Person" in page and "Not attended" in page
    assert f"/dropoffs/{a.id}/check-in" not in page
    assert client.get("/dropoffs?day=nonsense").status_code == 200


def test_access_rules(client, db, make_user, as_role):
    slot = _slot(db, _centre(db))
    a = _appointment(db, make_user(Role.RESIDENT), slot)
    as_role(Role.RESIDENT)
    assert client.post(f"/dropoffs/{a.id}/cancel").status_code == 403
    assert client.post(f"/dropoffs/{a.id}/check-in").status_code == 403
    assert client.get("/dropoffs/slots").status_code == 403
    assert client.post(f"/dropoffs/slots/{slot.id}", data={"capacity": "9"}).status_code == 403
    staff = as_role(Role.CENTRE_STAFF)
    assert client.get("/dropoffs/my").status_code == 403
    assert client.post(f"/dropoffs/slots/{slot.id}", data={"capacity": "9"}).status_code == 403
    assert client.post(f"/dropoffs/slots/{slot.id}/delete").status_code == 403
    assert client.post(f"/dropoffs/staff/{staff.id}", data={"centre_id": slot.centre_id}).status_code == 403
    for role in (Role.COLLECTOR, Role.RECYCLER, Role.SPONSOR):
        as_role(role)
        assert client.get("/dropoffs").status_code == 403


def test_slots_are_opened_and_managed_per_centre(client, db, make_user, as_role):
    hub, other = _centre(db), _centre(db, "Gulshan Point")
    staff = make_user(Role.CENTRE_STAFF, name="Salma")
    as_role(Role.MANAGER)
    assert "now works at Mohakhali Hub" in client.post(f"/dropoffs/staff/{staff.id}", data={"centre_id": hub.id}).text
    assert "valid centre" in client.post(f"/dropoffs/staff/{staff.id}", data={"centre_id": "999"}).text

    login(client, staff.email)
    first = TODAY + timedelta(days=1)
    data = {"centre_id": hub.id, "first_date": first.isoformat(), "last_date": (first + timedelta(days=6)).isoformat(),
            "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "start_time": "10:00", "end_time": "12:00",
            "capacity": "2"}
    assert client.post("/dropoffs/slots", data={**data, "centre_id": other.id}).status_code == 403
    for bad, message in (({"end_time": "09:00"}, "after the start"), ({"capacity": "0"}, "at least 1"),
                         ({"days": []}, "at least one weekday"), ({"centre_id": ""}, "Centre is required")):
        r = client.post("/dropoffs/slots", data={**data, **bad})
        assert r.status_code == 400 and message in r.text, bad
    assert "7 slot(s) opened" in client.post("/dropoffs/slots", data=data).text
    assert "No slot was opened" in client.post("/dropoffs/slots", data={**data, "start_time": "11:00", "end_time": "13:00"}).text

    slot, empty = db.scalars(select(DropOffSlot).order_by(DropOffSlot.slot_date).limit(2)).all()
    for _ in range(2):
        svc.book(db, make_user(Role.RESIDENT), slot_id=str(slot.id), notes="")
    url = f"/dropoffs/slots/{slot.id}"
    assert "cannot be lower than 2" in client.post(url, data={"capacity": "1", "is_active": "true"}).text
    assert "cannot be deleted" in client.post(f"{url}/delete").text
    assert "updated" in client.post(url, data={"capacity": "3"}).text
    db.expire_all()
    assert (slot.capacity, slot.is_active) == (3, False)
    assert "Time slot deleted" in client.post(f"/dropoffs/slots/{empty.id}/delete").text


def test_centre_with_records_cannot_be_deleted(client, db, make_user, as_role):
    used, unused = _centre(db), _centre(db, "Unused")
    _appointment(db, make_user(Role.RESIDENT), _slot(db, used))
    _slot(db, unused)
    as_role(Role.ADMINISTRATOR)
    assert "appointment records" in client.post(f"/centres/{used.id}/delete").text
    assert "deleted" in client.post(f"/centres/{unused.id}/delete").text
    assert db.scalars(select(CollectionCentre.name)).all() == ["Mohakhali Hub"]

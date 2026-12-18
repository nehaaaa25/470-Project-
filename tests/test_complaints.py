"""Feature #9: Missed Pickup Complaints (owner: Esha)."""
from datetime import date, timedelta

from sqlalchemy import select

from app.models import (
    BookingStatus,
    ComplaintStatus,
    MissedPickupComplaint,
    PickupBooking,
    PickupType,
    Role,
)
from tests.conftest import login

TODAY = date.today()


def _booking(
    db,
    resident,
    *,
    scheduled_date: date | None = None,
    status: str = BookingStatus.SCHEDULED.value,
    pickup_type: str = PickupType.REGULAR.value,
    address: str | None = None,
) -> PickupBooking:
    booking = PickupBooking(
        resident_id=resident.id,
        pickup_type=pickup_type,
        scheduled_date=scheduled_date or (TODAY - timedelta(days=1)),
        address=address or resident.address,
        status=status,
    )
    db.add(booking)
    db.commit()
    return booking


def _submit(client, booking_id, description="Truck never arrived before noon."):
    return client.post(
        "/complaints/new",
        data={"booking_id": str(booking_id), "description": description},
    )


def test_resident_submits_and_tracks_complaint(client, db, as_role):
    resident = as_role(Role.RESIDENT)
    b1 = _booking(db, resident, scheduled_date=TODAY - timedelta(days=2))
    _booking(db, resident, scheduled_date=TODAY, pickup_type=PickupType.EXTRA.value)

    form = client.get(f"/complaints/new?booking_id={b1.id}").text
    assert f"#{b1.id}" in form

    r = _submit(client, b1.id, "Left two bags outside at 8 AM; never picked up.")
    assert r.status_code == 200
    assert "Waiting for management review" in r.text
    assert f"#{b1.id}" in r.text

    complaint = db.scalar(select(MissedPickupComplaint))
    assert (complaint.resident_id, complaint.booking_id, complaint.status) == (
        resident.id,
        b1.id,
        ComplaintStatus.PENDING,
    )

    list_page = client.get("/complaints").text
    assert "Left two bags outside at 8 AM" in list_page
    assert "Open complaints" in client.get("/dashboard").text


def test_booking_eligibility_and_validation(client, db, as_role):
    resident = as_role(Role.RESIDENT)
    past = _booking(db, resident, scheduled_date=TODAY - timedelta(days=1))
    future = _booking(db, resident, scheduled_date=TODAY + timedelta(days=2))
    cancelled = _booking(db, resident, scheduled_date=TODAY - timedelta(days=1), status=BookingStatus.CANCELLED.value)
    unpaid = _booking(db, resident, scheduled_date=TODAY - timedelta(days=1), status=BookingStatus.AWAITING_PAYMENT.value)
    completed = _booking(db, resident, scheduled_date=TODAY - timedelta(days=1), status=BookingStatus.COMPLETED.value)

    # Description required
    r = _submit(client, past.id, "   ")
    assert r.status_code == 400 and "Description is required" in r.text

    # Future, cancelled, unpaid, completed bookings cannot be reported
    assert "on or after its scheduled date" in _submit(client, future.id).text
    assert "cannot be reported as missed" in _submit(client, cancelled.id).text
    assert "cannot be reported as missed" in _submit(client, unpaid.id).text
    assert "cannot be reported as missed" in _submit(client, completed.id).text

    # Valid complaint succeeds, duplicate active complaint on the same booking is blocked
    assert "Waiting for management review" in _submit(client, past.id).text
    assert "already been submitted" in _submit(client, past.id).text


def test_security_other_resident_booking_and_role_access(client, db, make_user, as_role):
    resident1 = make_user(Role.RESIDENT)
    b1 = _booking(db, resident1, scheduled_date=TODAY - timedelta(days=1))

    # SRS T9: another resident files a complaint against resident1's booking -> 403, nothing saved
    resident2 = as_role(Role.RESIDENT)
    assert client.get(f"/complaints/new?booking_id={b1.id}").status_code == 403
    assert _submit(client, b1.id, "Trying to complain on someone else's booking").status_code == 403
    assert db.scalar(select(MissedPickupComplaint)) is None

    # Resident1 files a valid complaint; resident2 cannot view, cancel, accept, or decline it
    login(client, resident1.email)
    _submit(client, b1.id)
    complaint_id = db.scalar(select(MissedPickupComplaint.id))

    login(client, resident2.email)
    assert client.get(f"/complaints/{complaint_id}").status_code == 403
    assert client.post(f"/complaints/{complaint_id}/cancel").status_code == 403
    assert client.post(f"/complaints/{complaint_id}/accept-slot").status_code == 403
    assert client.post(f"/complaints/{complaint_id}/decline-slot").status_code == 403
    assert "Truck never arrived" not in client.get("/complaints").text

    # Resident cannot perform staff review actions
    assert client.post(f"/complaints/{complaint_id}/resolve", data={"note": "self"}).status_code == 403
    assert client.post(f"/complaints/{complaint_id}/reject", data={"note": "self"}).status_code == 403
    assert client.post(
        f"/complaints/{complaint_id}/offer-slot",
        data={"offered_date": (TODAY + timedelta(days=1)).isoformat(), "time_slot": "08:00 - 11:00"},
    ).status_code == 403

    # Unrelated roles cannot access /complaints
    for role in (Role.COLLECTOR, Role.RECYCLER, Role.SPONSOR, Role.CENTRE_STAFF):
        as_role(role)
        assert client.get("/complaints").status_code == 403


def test_manager_offers_slot_and_resident_declines_then_accepts(client, db, make_user, as_role):
    resident = make_user(Role.RESIDENT)
    orig = _booking(db, resident, scheduled_date=TODAY - timedelta(days=1), address="House 10, Banani")
    login(client, resident.email)
    _submit(client, orig.id, "Missed morning pickup")
    cid = db.scalar(select(MissedPickupComplaint.id))

    manager = as_role(Role.MANAGER)
    assert "Pending complaints" in client.get("/dashboard").text
    review_page = client.get(f"/complaints/{cid}").text
    assert "House 10, Banani" in review_page and "Missed morning pickup" in review_page

    # Offer date validation
    assert "at least one day ahead" in client.post(
        f"/complaints/{cid}/offer-slot",
        data={"offered_date": TODAY.isoformat(), "time_slot": "08:00 - 11:00", "note": ""},
    ).text
    assert "within 30 days" in client.post(
        f"/complaints/{cid}/offer-slot",
        data={"offered_date": (TODAY + timedelta(days=31)).isoformat(), "time_slot": "08:00 - 11:00", "note": ""},
    ).text
    assert "valid time slot" in client.post(
        f"/complaints/{cid}/offer-slot",
        data={"offered_date": (TODAY + timedelta(days=2)).isoformat(), "time_slot": "midnight", "note": ""},
    ).text

    # Valid offer
    offer_day_1 = TODAY + timedelta(days=2)
    r = client.post(
        f"/complaints/{cid}/offer-slot",
        data={
            "offered_date": offer_day_1.isoformat(),
            "time_slot": "08:00 - 11:00",
            "note": "Priority crew assigned.",
        },
    )
    assert "Offered new pickup slot" in r.text
    db.expire_all()
    c = db.get(MissedPickupComplaint, cid)
    assert (c.status, c.offered_date, c.offered_time_slot, c.reviewed_by_id) == (
        ComplaintStatus.SLOT_OFFERED,
        offer_day_1,
        "08:00 - 11:00",
        manager.id,
    )

    # Resident declines first slot -> returns to pending
    login(client, resident.email)
    r = client.get(f"/complaints/{cid}").text
    assert "Priority crew assigned." in r and "Accept new slot" in r
    r = client.post(f"/complaints/{cid}/decline-slot", data={"note": "Not home in the morning"})
    assert "Slot declined" in r.text
    db.expire_all()
    c = db.get(MissedPickupComplaint, cid)
    assert c.status == ComplaintStatus.PENDING and c.offered_date is None

    # Manager offers afternoon slot
    login(client, manager.email)
    offer_day_2 = TODAY + timedelta(days=3)
    client.post(
        f"/complaints/{cid}/offer-slot",
        data={"offered_date": offer_day_2.isoformat(), "time_slot": "14:00 - 17:00", "note": "Afternoon slot"},
    )

    # Resident accepts -> creates replacement PickupBooking and resolves complaint
    login(client, resident.email)
    r = client.post(f"/complaints/{cid}/accept-slot")
    assert "confirmed" in r.text and "Resolved with a confirmed replacement pickup" in r.text
    db.expire_all()
    c = db.get(MissedPickupComplaint, cid)
    assert c.status == ComplaintStatus.RESOLVED and c.replacement_booking_id is not None
    replacement = db.get(PickupBooking, c.replacement_booking_id)
    assert (replacement.resident_id, replacement.scheduled_date, replacement.status, replacement.address) == (
        resident.id,
        offer_day_2,
        BookingStatus.SCHEDULED,
        "House 10, Banani",
    )
    assert "Replacement pickup" in client.get("/plans").text


def test_direct_resolve_reject_and_cancel(client, db, make_user, as_role):
    resident = make_user(Role.RESIDENT)
    b1 = _booking(db, resident, scheduled_date=TODAY - timedelta(days=3))
    b2 = _booking(db, resident, scheduled_date=TODAY - timedelta(days=2))
    b3 = _booking(db, resident, scheduled_date=TODAY - timedelta(days=1))

    login(client, resident.email)
    _submit(client, b1.id, "First complaint")
    _submit(client, b2.id, "Second complaint")
    _submit(client, b3.id, "Third complaint")
    c1, c2, c3 = db.scalars(select(MissedPickupComplaint).order_by(MissedPickupComplaint.id)).all()

    # Resident cancels c3 while pending, and can then re-file on b3 if needed
    assert "cancelled" in client.post(f"/complaints/{c3.id}/cancel").text
    db.expire_all()
    assert db.get(MissedPickupComplaint, c3.id).status == ComplaintStatus.CANCELLED
    assert "Waiting for management review" in _submit(client, b3.id, "Re-submitted complaint").text

    # Admin resolves c1 and rejects c2
    as_role(Role.ADMINISTRATOR)
    assert "Resolution note is required" in client.post(f"/complaints/{c1.id}/resolve", data={"note": " "}).text
    assert "Reason for rejection is required" in client.post(f"/complaints/{c2.id}/reject", data={"note": ""}).text

    client.post(f"/complaints/{c1.id}/resolve", data={"note": "Collector returned at 4 PM."})
    client.post(f"/complaints/{c2.id}/reject", data={"note": "No bags were outside at collection time."})
    db.expire_all()
    assert db.get(MissedPickupComplaint, c1.id).status == ComplaintStatus.RESOLVED
    assert db.get(MissedPickupComplaint, c2.id).status == ComplaintStatus.REJECTED

    # Already closed complaint cannot be reviewed again
    assert "already resolved" in client.post(f"/complaints/{c1.id}/reject", data={"note": "x"}).text
    assert "First complaint" in client.get("/complaints", params={"status": "resolved"}).text
    assert "Second complaint" in client.get("/complaints", params={"status": "rejected"}).text

    # Resident cannot cancel a resolved complaint
    login(client, resident.email)
    assert "Only pending" in client.post(f"/complaints/{c1.id}/cancel").text

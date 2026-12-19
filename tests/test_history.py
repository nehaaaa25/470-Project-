"""Feature #15: Household Waste Collection History (owner: Nowrin)."""
from datetime import date, timedelta

from sqlalchemy import select

from app.models import (
    BinType,
    BookingStatus,
    CollectionRecord,
    MaterialCategory,
    PickupBooking,
    PickupType,
    PointsIssueStatus,
    QualityStatus,
    Role,
)
from tests.conftest import login

TODAY = date.today()


def _materials(db):
    bin_y = BinType(name="Yellow bin", colour="#f2c200")
    bin_g = BinType(name="Grey bin", colour="#6c757d")
    db.add_all([bin_y, bin_g])
    db.flush()
    pet = MaterialCategory(name="PET Bottles", is_recyclable=True, points_per_kg=8, bin_type=bin_y)
    mixed = MaterialCategory(name="Mixed Waste", is_recyclable=False, points_per_kg=0, bin_type=bin_g)
    db.add_all([pet, mixed])
    db.commit()
    return pet, mixed


def _record_form(resident_id, *, material_id="", weight_kg="", quality="properly_sorted",
                 collected_date=None, booking_id="", points_status="issued", quality_note="Clean"):
    return {
        "resident_id": str(resident_id),
        "collected_date": (collected_date or TODAY).isoformat(),
        "booking_id": str(booking_id) if booking_id else "",
        "collector_id": "",
        "points_status": points_status,
        "quality_note": quality_note,
        "material_id": [str(material_id), "", "", ""],
        "weight_kg": [str(weight_kg), "", "", ""],
        "item_quality": [quality, "properly_sorted", "properly_sorted", "properly_sorted"],
        "item_note": ["", "", "", ""],
    }


def test_collector_records_collection_and_resident_tracks_history(client, db, make_user, as_role):
    pet, mixed = _materials(db)
    resident = make_user(Role.RESIDENT, name="Nadia House")
    booking = PickupBooking(
        resident_id=resident.id,
        pickup_type=PickupType.REGULAR.value,
        scheduled_date=TODAY,
        address=resident.address,
        status=BookingStatus.SCHEDULED.value,
    )
    db.add(booking)
    db.commit()

    collector = as_role(Role.COLLECTOR)
    # Record multi-item collection: 5 kg PET (properly sorted = 40 pts) + 2 kg Mixed (non-recyclable = 0 pts)
    r = client.post(
        "/history/record",
        data={
            "resident_id": str(resident.id),
            "collected_date": TODAY.isoformat(),
            "booking_id": str(booking.id),
            "points_status": PointsIssueStatus.PENDING.value,
            "quality_note": "Good sorting overall",
            "material_id": [str(pet.id), str(mixed.id), "", ""],
            "weight_kg": ["5", "2", "", ""],
            "item_quality": [
                QualityStatus.PROPERLY_SORTED.value,
                QualityStatus.CONTAMINATED.value,
                "properly_sorted",
                "properly_sorted",
            ],
            "item_note": ["Rinsed and dry", "Wet tissues", "", ""],
        },
    )
    assert r.status_code == 200 and "7.00 kg" in r.text and "+40 pts" in r.text
    db.expire_all()
    rec = db.scalar(select(CollectionRecord))
    assert (rec.resident_id, rec.collector_id, rec.booking_id, rec.total_weight_kg, rec.earned_points) == (
        resident.id,
        collector.id,
        booking.id,
        7.0,
        40,
    )
    assert rec.quality_status == QualityStatus.PARTIALLY_CONTAMINATED
    assert rec.points_status == PointsIssueStatus.PENDING
    assert db.get(PickupBooking, booking.id).status == BookingStatus.COMPLETED

    # Resident opens /history and sees pickups, weights, quality results, points, and progress
    login(client, resident.email)
    page = client.get("/history").text
    assert "7.00" in page and "40" in page and "Partially contaminated" in page
    assert "PET Bottles: 5.00 kg" in page and "Good sorting overall" in page
    assert "Total recycled" in client.get("/dashboard").text

    # Filters work
    assert "PET Bottles" in client.get("/history", params={"quality": "partially_contaminated"}).text
    assert "No collection records" in client.get("/history", params={"quality": "properly_sorted"}).text


def test_points_calculation_rules_and_validation(client, db, make_user, as_role):
    pet, _ = _materials(db)
    resident = make_user(Role.RESIDENT)
    other = make_user(Role.RESIDENT)
    other_booking = PickupBooking(
        resident_id=other.id, pickup_type="regular", scheduled_date=TODAY, address="x", status="scheduled"
    )
    db.add(other_booking)
    db.commit()

    as_role(Role.MANAGER)
    # Validation: future date, <= 0 weight, missing items, someone else's booking
    assert "cannot be in the future" in client.post(
        "/history/record",
        data=_record_form(resident.id, material_id=pet.id, weight_kg="3", collected_date=TODAY + timedelta(days=1)),
    ).text
    assert "greater than 0" in client.post(
        "/history/record",
        data=_record_form(resident.id, material_id=pet.id, weight_kg="0"),
    ).text
    assert "at least one weighed material" in client.post(
        "/history/record",
        data=_record_form(resident.id),
    ).text
    assert "does not belong to this household" in client.post(
        "/history/record",
        data=_record_form(resident.id, material_id=pet.id, weight_kg="3", booking_id=other_booking.id),
    ).text

    # Partially contaminated recyclable item earns 50% points (5 kg * 8 * 0.5 = 20 pts)
    client.post(
        "/history/record",
        data=_record_form(
            resident.id,
            material_id=pet.id,
            weight_kg="5",
            quality=QualityStatus.PARTIALLY_CONTAMINATED.value,
            points_status=PointsIssueStatus.PENDING.value,
        ),
    )
    rec = db.scalar(select(CollectionRecord))
    assert rec.earned_points == 20 and rec.points_status == PointsIssueStatus.PENDING

    # Manager can issue pending points
    assert "officially issued" in client.post(f"/history/records/{rec.id}/issue-points").text
    db.expire_all()
    assert db.get(CollectionRecord, rec.id).points_status == PointsIssueStatus.ISSUED


def test_security_other_household_history_and_roles(client, db, make_user, as_role):
    pet, _ = _materials(db)
    resident1 = make_user(Role.RESIDENT)
    resident2 = make_user(Role.RESIDENT)

    as_role(Role.MANAGER)
    client.post(
        "/history/record",
        data=_record_form(resident1.id, material_id=pet.id, weight_kg="4"),
    )
    rec1_id = db.scalar(select(CollectionRecord.id))

    # SRS T15: resident2 tries to open resident1's history URL or record URL -> 403
    login(client, resident2.email)
    assert client.get(f"/history/residents/{resident1.id}").status_code == 403
    assert client.get(f"/history/records/{rec1_id}").status_code == 403
    assert client.get("/history/record").status_code == 403
    assert client.post(f"/history/records/{rec1_id}/issue-points").status_code == 403
    assert "PET Bottles: 4.00 kg" not in client.get("/history").text
    assert "No collection records" in client.get("/history").text

    # Resident1 can open their own /history and /history/residents/{resident1.id}
    login(client, resident1.email)
    assert client.get(f"/history/residents/{resident1.id}").status_code == 200
    assert client.get(f"/history/records/{rec1_id}").status_code == 200

    # Collector cannot issue points
    as_role(Role.COLLECTOR)
    assert client.post(f"/history/records/{rec1_id}/issue-points").status_code == 403

    # Unrelated roles cannot access /history
    for role in (Role.RECYCLER, Role.SPONSOR, Role.CENTRE_STAFF):
        as_role(role)
        assert client.get("/history").status_code == 403

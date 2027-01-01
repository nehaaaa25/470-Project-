"""Feature #11: Weighed Waste Handover & Quality Inspection (owner: Nowrin)."""
from datetime import date

import pytest
from sqlalchemy import select

from app.models import (
    BinType,
    CollectionRecord,
    HandoverEvent,
    HandoverStatus,
    MaterialCategory,
    PickupBooking,
    Role,
)
from app.services import handover_service
from app.services.validation import ServiceError
from tests.conftest import login


@pytest.fixture
def materials(db):
    bin_ = BinType(name="Yellow bin", colour="#f2c200")
    pet = MaterialCategory(name="PET Bottles", is_recyclable=True, points_per_kg=8, bin_type=bin_)
    glass = MaterialCategory(name="Glass", is_recyclable=True, points_per_kg=4, bin_type=bin_)
    metal = MaterialCategory(name="Metal Cans", is_recyclable=True, points_per_kg=10, bin_type=bin_)
    db.add_all([pet, glass, metal])
    db.commit()
    return pet, glass, metal


@pytest.fixture
def handover(client, make_user, materials):
    """The collector records 5 kg clean PET (40 pts) and 2 kg contaminated glass (0 pts) on the real form."""
    pet, glass, _ = materials
    resident, collector = make_user(Role.RESIDENT), make_user(Role.COLLECTOR)
    login(client, collector.email)
    r = client.post("/history/record", data={
        "resident_id": resident.id, "collected_date": date.today().isoformat(), "points_status": "pending",
        "material_id": [pet.id, glass.id], "weight_kg": ["5", "2"],
        "item_quality": ["properly_sorted", "contaminated"], "item_note": ["", "Mixed with food"]})
    return int(r.url.path.rsplit("/", 1)[1]), resident, collector


def _record(db, record_id) -> CollectionRecord:
    db.expire_all()
    return db.get(CollectionRecord, record_id)


def _answer_form(record, **changed) -> dict:
    form = {"answer": "I checked it again."}
    for i in record.items:
        form |= {f"weight_{i.id}": f"{i.weight_kg:.2f}", f"quality_{i.id}": i.quality_status,
                 f"note_{i.id}": i.quality_note or ""}
    return form | {"material_new": "", "weight_new": "", "quality_new": "properly_sorted", "note_new": ""} | changed


def _confirm(client, record_id):
    version = client.get(f"/handovers/{record_id}").text.split('name="version" value="')[1].split('"')[0]
    return client.post(f"/handovers/{record_id}/confirm", data={"version": version})


def test_resident_reviews_and_confirms(client, db, handover):
    hid, resident, _ = handover
    assert _record(db, hid).handover_status == HandoverStatus.AWAITING_REVIEW

    login(client, resident.email)
    assert "Handovers to review" in client.get("/dashboard").text
    page = client.get(f"/handovers/{hid}").text
    assert "5.00 kg" in page and "2.00 kg" in page and "Mixed with food" in page and "Contaminated" in page
    assert "is confirmed" in _confirm(client, hid).text
    assert _record(db, hid).handover_status == HandoverStatus.CONFIRMED

    # Confirming is final
    assert "already confirmed" in client.post(f"/handovers/{hid}/dispute", data={"reason": "Changed my mind"}).text
    assert [e.action for e in _record(db, hid).events] == ["confirmed"]


def test_dispute_is_corrected_and_sent_back(client, db, handover, materials):
    hid, resident, collector = handover
    _, _, metal = materials
    login(client, resident.email)
    missing = client.post(f"/handovers/{hid}/dispute", data={"reason": "  "})
    assert missing.status_code == 400 and "Reason for the dispute is required" in missing.text
    client.post(f"/handovers/{hid}/dispute", data={"reason": "It was 6 kg of bottles, no glass, and some cans."})
    record = _record(db, hid)
    assert record.is_disputed and "no glass" in record.resident_remark
    assert "already disputed" in client.post(f"/handovers/{hid}/confirm", data={"version": "1"}).text

    login(client, collector.email)
    assert "no glass" in client.get(f"/handovers/{hid}").text
    pet_item, glass_item = record.items
    # A mistake changes nothing and keeps what was typed
    bad = client.post(f"/handovers/{hid}/answer", data=_answer_form(
        record, **{f"weight_{pet_item.id}": "0", f"remove_{glass_item.id}": "true", "answer": "Typed answer"}))
    assert bad.status_code == 400 and "greater than 0" in bad.text and "Typed answer" in bad.text
    assert "at least one material" in client.post(f"/handovers/{hid}/answer", data=_answer_form(
        record, **{f"remove_{pet_item.id}": "true", f"remove_{glass_item.id}": "true"})).text
    assert len(_record(db, hid).items) == 2

    client.post(f"/handovers/{hid}/answer", data=_answer_form(
        record, **{f"weight_{pet_item.id}": "6", f"remove_{glass_item.id}": "true",
                   "material_new": str(metal.id), "weight_new": "1.5"}))
    record = _record(db, hid)
    assert [(i.material.name, i.weight_kg, i.points_earned) for i in record.items] == [
        ("PET Bottles", 6.0, 48), ("Metal Cans", 1.5, 15)]
    assert record.quality_status == "properly_sorted" and record.is_awaiting_review

    # The old values stay visible to the resident, who can now confirm
    login(client, resident.email)
    page = client.get(f"/handovers/{hid}").text
    assert "5.00 kg, properly sorted → 6.00 kg, properly sorted" in page and "Glass: removed (was 2.00 kg" in page
    assert "Points: 40 → 63" in page
    assert "7.50 kg" in client.get("/history").text  # #15 shows the corrected total
    _confirm(client, hid)
    assert [e.action for e in _record(db, hid).events] == ["disputed", "corrected", "confirmed"]


def test_explained_dispute_keeps_values_and_can_be_disputed_again(client, db, handover, as_role):
    hid, resident, _ = handover
    login(client, resident.email)
    client.post(f"/handovers/{hid}/dispute", data={"reason": "Too little"})
    record = _record(db, hid)

    as_role(Role.MANAGER)
    assert "Disputed handovers" in client.get("/dashboard").text
    assert f"/handovers/{hid}" in client.get("/handovers?status=disputed").text
    # Points wait for the dispute
    assert "disputes this handover" in client.post(f"/history/records/{hid}/issue-points").text
    assert _record(db, hid).points_status == "pending"
    assert "was explained" in client.post(f"/handovers/{hid}/answer", data=_answer_form(record)).text
    assert "no open dispute" in client.post(f"/handovers/{hid}/answer", data=_answer_form(record)).text
    assert "officially issued" in client.post(f"/history/records/{hid}/issue-points").text

    record = _record(db, hid)
    assert (record.total_weight_kg, record.events[-1].action, record.events[-1].changes) == (7.0, "explained", None)
    login(client, resident.email)
    client.post(f"/handovers/{hid}/dispute", data={"reason": "Still too little"})
    assert _record(db, hid).is_disputed


def test_cannot_confirm_values_corrected_after_the_page_was_opened(db, handover):
    hid, resident, collector = handover
    record = handover_service.get_handover(db, hid)
    seen = handover_service.version_of(record)
    handover_service.dispute(db, record, resident, reason="Too little")
    item = record.items[0]
    handover_service.answer_dispute(db, record, collector, note="Right", items={
        item.id: {"weight_kg": "9", "quality_status": "properly_sorted"}})
    with pytest.raises(ServiceError, match="changed after you opened it"):
        handover_service.confirm(db, record, resident, version=seen)
    assert _record(db, hid).is_awaiting_review


def test_who_can_see_and_answer(client, db, handover, as_role):
    hid, resident, collector = handover
    login(client, resident.email)
    client.post(f"/handovers/{hid}/dispute", data={"reason": "Wrong"})
    assert client.post(f"/handovers/{hid}/answer", data={"answer": "x"}).status_code == 403

    for role in (Role.RESIDENT, Role.COLLECTOR):  # another household, another collector
        as_role(role)
        assert client.get(f"/handovers/{hid}").status_code == 403
        assert "No handovers" in client.get("/handovers").text
    assert client.post(f"/handovers/{hid}/answer", data={"answer": "x"}).status_code == 403
    assert client.get(f"/history/records/{hid}").status_code == 200  # #15 stays open to collectors
    as_role(Role.RESIDENT)
    for action in ("confirm", "dispute"):
        assert client.post(f"/handovers/{hid}/{action}", data={"reason": "x"}).status_code == 403
    login(client, collector.email)
    assert client.post(f"/handovers/{hid}/confirm").status_code == 403
    for role in (Role.RECYCLER, Role.SPONSOR, Role.CENTRE_STAFF):
        as_role(role)
        assert client.get("/handovers").status_code == 403
    assert client.get("/handovers/999").status_code == 403
    assert len(list(db.scalars(select(HandoverEvent)))) == 1


def test_a_pickup_is_weighed_once(client, db, make_user, as_role, materials):
    pet, _, _ = materials
    resident = make_user(Role.RESIDENT)
    booking = PickupBooking(resident_id=resident.id, pickup_type="regular", scheduled_date=date.today(),
                            address="x", status="scheduled")
    db.add(booking)
    db.commit()
    as_role(Role.COLLECTOR)
    form = {"resident_id": resident.id, "collected_date": date.today().isoformat(), "booking_id": booking.id,
            "points_status": "pending", "material_id": pet.id, "weight_kg": "3", "item_quality": "properly_sorted"}
    client.post("/history/record", data=form)
    assert "already weighed" in client.post("/history/record", data=form).text
    assert len(list(db.scalars(select(CollectionRecord)))) == 1

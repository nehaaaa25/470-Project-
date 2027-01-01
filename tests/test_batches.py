"""Feature #12: Waste Batch Transfer & Centre Acceptance (owner: Nowrin)."""
from datetime import date

import pytest

from app.models import (
    BinType,
    CollectionCentre,
    CollectionRecord,
    CollectionRecordItem,
    MaterialCategory,
    Role,
    WasteBatch,
)
from app.services import batch_service
from app.services.validation import ServiceError
from tests.conftest import login


class World:
    """A centre that takes PET and glass (not metal), its staff, and one collection: 60 kg PET, 40 kg glass, 5 kg metal."""


@pytest.fixture
def world(client, db, make_user):
    w = World()
    bin_ = BinType(name="Yellow bin", colour="#f2c200")
    w.pet, w.glass, w.metal = (MaterialCategory(name=n, is_recyclable=True, points_per_kg=p, bin_type=bin_)
                               for n, p in (("PET Bottles", 8), ("Glass", 4), ("Metal Cans", 10)))
    w.centre = CollectionCentre(name="Hub", address="Plot 7", opening_hours="9-5", processing_capacity_kg=1000,
                                materials=[w.pet, w.glass])
    w.other_centre = CollectionCentre(name="Metal Point", address="Plot 8", opening_hours="9-5",
                                      processing_capacity_kg=1000, materials=[w.metal])
    db.add_all([w.pet, w.glass, w.metal, w.centre, w.other_centre])
    db.commit()
    w.resident, w.collector = make_user(Role.RESIDENT), make_user(Role.COLLECTOR)
    w.staff, w.other_staff = make_user(Role.CENTRE_STAFF), make_user(Role.CENTRE_STAFF)
    w.staff.centre_id, w.other_staff.centre_id = w.centre.id, w.other_centre.id
    db.commit()
    w.record_id = record(client, w, [(w.pet, "60"), (w.glass, "40"), (w.metal, "5")])
    w.pet_id, w.glass_id, w.metal_id = [i.id for i in db.get(CollectionRecord, w.record_id).items]
    return w


def record(client, w, items, points_status="issued") -> int:
    login(client, w.collector.email)
    r = client.post("/history/record", data={
        "resident_id": w.resident.id, "collected_date": date.today().isoformat(), "points_status": points_status,
        "material_id": [m.id for m, _ in items], "weight_kg": [kg for _, kg in items],
        "item_quality": ["properly_sorted"] * len(items), "item_note": [""] * len(items)})
    return int(r.url.path.rsplit("/", 1)[1])


def create(client, centre, *item_ids) -> int:
    r = client.post("/batches/new", data={"centre_id": centre.id, "item_ids": list(item_ids)})
    assert r.status_code == 200, r.text
    return int(r.url.path.rsplit("/", 1)[1])


def send(client, w, centre, *item_ids) -> int:
    login(client, w.collector.email)
    bid = create(client, centre, *item_ids)
    assert "on its way" in client.post(f"/batches/{bid}/transfer").text
    return bid


def portions(**by_id) -> dict:
    """portions(i5=("accepted", "60", ""))"""
    form = {}
    for key, (decision, kg, reason) in by_id.items():
        form |= {f"decision_{key[1:]}": decision, f"accepted_{key[1:]}": kg, f"reason_{key[1:]}": reason}
    return form


def get(db, model, id_):
    db.expire_all()
    return db.get(model, id_)


def test_collector_builds_changes_and_transfers_a_batch(client, db, world):
    w = world
    assert "Materials to batch" in client.get("/dashboard").text
    page = client.get(f"/batches/new?centre={w.centre.id}").text
    assert "PET Bottles" in page and "Glass" in page and "Metal Cans" not in page and "1 other waiting" in page
    assert "at least one" in client.post("/batches/new", data={"centre_id": w.centre.id}).text
    refused = client.post("/batches/new", data={"centre_id": w.centre.id, "item_ids": [w.metal_id]})
    assert refused.status_code == 400 and "not accepted by this centre" in refused.text

    bid = create(client, w.centre, w.pet_id)
    # A material is in one batch only
    assert "another batch" in client.post("/batches/new", data={"centre_id": w.centre.id, "item_ids": [w.pet_id]}).text
    assert "100.00 kg" in client.post(f"/batches/{bid}/items", data={"item_ids": [w.glass_id]}).text
    client.post(f"/batches/{bid}/items/{w.pet_id}/remove")
    client.post(f"/batches/{bid}/items/{w.glass_id}/remove")
    assert "is empty" in client.post(f"/batches/{bid}/transfer").text
    client.post(f"/batches/{bid}/items", data={"item_ids": [w.glass_id]})
    assert "on its way" in client.post(f"/batches/{bid}/transfer").text

    # Its contents are fixed now
    for action in (f"items/{w.glass_id}/remove", "delete", "transfer"):
        assert "already in transit" in client.post(f"/batches/{bid}/{action}").text
    batch = get(db, WasteBatch, bid)
    assert (batch.status, [i.id for i in batch.items], batch.transferred_by_id) == ("in_transit", [w.glass_id], w.collector.id)

    # A deleted open batch frees its materials
    second = create(client, w.centre, w.pet_id)
    assert "deleted" in client.post(f"/batches/{second}/delete").text
    assert get(db, WasteBatch, second) is None and get(db, CollectionRecordItem, w.pet_id).batch_id is None


def test_centre_weighs_explains_and_decides(client, db, world, as_role):
    """SRS boundary: the centre measures 95 kg for a batch recorded as 100 kg."""
    w = world
    bid = send(client, w, w.centre, w.pet_id, w.glass_id)
    login(client, w.staff.email)
    assert "Batches to inspect" in client.get("/dashboard").text
    url = f"/batches/{bid}/inspect"
    all_in = portions(**{f"i{w.pet_id}": ("accepted", "60", ""), f"i{w.glass_id}": ("accepted", "40", "")})
    good = portions(**{f"i{w.pet_id}": ("accepted", "55", "Wet labels"), f"i{w.glass_id}": ("rejected", "40", "Broken")})
    why = {"measured_weight_kg": "95", "discrepancy_reason": "Bottles were wet at pickup"}

    for data, message in (
        (all_in | {"measured_weight_kg": "95"}, "explain the difference"),
        (all_in | why, "weighs only 95.00 kg"),
        (good | why | {f"reason_{w.glass_id}": ""}, "it is rejected"),
        (good | why | {f"reason_{w.pet_id}": ""}, "you accept 55.00 kg of 60.00 kg"),
        (good | why | {f"accepted_{w.pet_id}": "61"}, "at most 60"),
        (good | why | {f"decision_{w.pet_id}": ""}, "valid decision"),
        (good | {"measured_weight_kg": "0"}, "greater than 0"),
    ):
        r = client.post(url, data=data)
        assert r.status_code == 400 and message in r.text, message
    assert "Bottles were wet" in client.post(url, data=all_in | why).text  # keeps what was typed
    assert get(db, WasteBatch, bid).status == "in_transit"

    assert "55.00 kg accepted" in client.post(url, data=good | why).text
    page = client.get(f"/batches/{bid}").text
    assert "-5.00 kg" in page and "Bottles were wet" in page and "Broken" in page
    batch = get(db, WasteBatch, bid)
    assert batch.status == "partially_accepted" and batch.inspection.inspected_by_id == w.staff.id
    assert [(d.decision, d.recorded_weight_kg, d.accepted_weight_kg) for d in batch.inspection.decisions] == [
        ("partially_accepted", 60, 55), ("rejected", 40, 0)]
    assert "already partially accepted" in client.post(url, data=good | why).text  # final

    # #13 and #15 show the centre's decision: 55 PET + 0 glass + 5 metal that is not batched yet
    rec = get(db, CollectionRecord, w.record_id)
    assert (rec.total_accepted_kg, rec.acceptance_status, rec.centre_id) == (60, "partially_accepted", w.centre.id)
    assert rec.earned_points == 60 * 8 + 40 * 4 + 5 * 10
    as_role(Role.MANAGER)
    assert "60.00" in client.get("/analytics").text
    by_hand = client.post(f"/history/records/{w.record_id}/acceptance", data={"acceptance_status": "accepted"}).text
    assert "inspection decides" in by_hand
    login(client, w.resident.email)
    assert "rejected (Broken)" in client.get(f"/history/records/{w.record_id}").text


def test_pending_collection_waits_for_all_its_materials(client, db, world):
    w = world
    rid = record(client, w, [(w.pet, "10"), (w.metal, "2")], points_status="pending")
    pet, metal = [i.id for i in get(db, CollectionRecord, rid).items]
    first, second = send(client, w, w.centre, pet), send(client, w, w.other_centre, metal)

    login(client, w.staff.email)
    client.post(f"/batches/{first}/inspect", data=portions(**{f"i{pet}": ("accepted", "10", "")})
                | {"measured_weight_kg": "10", "discrepancy_reason": "not needed"})
    batch = get(db, WasteBatch, first)
    assert batch.status == "accepted" and batch.inspection.discrepancy_reason is None
    rec = get(db, CollectionRecord, rid)
    assert (rec.acceptance_status, rec.total_accepted_kg) == ("pending", 0)

    login(client, w.other_staff.email)
    client.post(f"/batches/{second}/inspect", data=portions(**{f"i{metal}": ("rejected", "", "Rusty")})
                | {"measured_weight_kg": "2"})
    assert get(db, WasteBatch, second).status == "rejected"
    rec = get(db, CollectionRecord, rid)
    assert (rec.acceptance_status, rec.total_accepted_kg) == ("partially_accepted", 10)


def test_disputes_and_later_corrections(client, db, world):
    w = world
    login(client, w.collector.email)
    bid = create(client, w.centre, w.pet_id)

    def dispute():
        login(client, w.resident.email)
        client.post(f"/handovers/{w.record_id}/dispute", data={"reason": "Too much"})
        login(client, w.collector.email)

    def answer(**changed):
        return client.post(f"/handovers/{w.record_id}/answer", data={
            "answer": "Checked", f"weight_{w.pet_id}": "60", f"quality_{w.pet_id}": "properly_sorted"} | changed).text

    # Disputed materials cannot be batched or transferred
    dispute()
    assert "disputes handover" in client.post(f"/batches/{bid}/transfer").text
    assert "No collected materials are waiting" in client.get("/batches/new").text
    answer()
    client.post(f"/batches/{bid}/transfer")
    login(client, w.staff.email)
    client.post(f"/batches/{bid}/inspect", data=portions(**{f"i{w.pet_id}": ("accepted", "60", "")})
                | {"measured_weight_kg": "60"})

    # A later correction keeps the centre's record, and never accepts more than was collected
    dispute()
    assert "already sent to a centre" in answer(**{f"remove_{w.pet_id}": "true"})
    assert "was corrected" in answer(**{f"weight_{w.pet_id}": "50"})
    item = get(db, CollectionRecordItem, w.pet_id)
    assert (item.weight_kg, item.accepted_weight_kg, item.decision.recorded_weight_kg) == (50, 50, 60)
    page = client.get(f"/batches/{bid}").text
    assert "60.00 kg" in page and "later corrected to 50.00 kg" in page
    dispute()
    answer(**{f"weight_{w.pet_id}": "70"})
    assert get(db, CollectionRecordItem, w.pet_id).accepted_weight_kg == 60


def test_who_can_see_and_do_what(client, db, world, as_role):
    w = world
    login(client, w.collector.email)
    bid = create(client, w.centre, w.pet_id)
    login(client, w.staff.email)  # the centre sees it once it is on its way
    assert client.get(f"/batches/{bid}").status_code == 403
    assert client.get("/batches/new").status_code == 403

    as_role(Role.COLLECTOR)  # another collector
    assert "No collected materials are waiting" in client.get("/batches/new").text
    assert "No batches" in client.get("/batches").text
    assert client.get(f"/batches/{bid}").status_code == 403
    for action in ("transfer", "delete", "items"):
        assert client.post(f"/batches/{bid}/{action}", data={"item_ids": [w.glass_id]}).status_code == 403

    login(client, w.collector.email)
    client.post(f"/batches/{bid}/transfer")
    assert client.post(f"/batches/{bid}/inspect").status_code == 403
    login(client, w.other_staff.email)
    assert client.get(f"/batches/{bid}").status_code == 403
    assert client.post(f"/batches/{bid}/inspect", data={"measured_weight_kg": "60"}).status_code == 403
    login(client, w.staff.email)
    assert f"/batches/{bid}" in client.get("/batches").text
    as_role(Role.CENTRE_STAFF)
    assert "not assigned to a centre" in client.get("/batches").text
    for role in (Role.RESIDENT, Role.RECYCLER, Role.SPONSOR):
        as_role(role)
        assert client.get("/batches").status_code == 403

    as_role(Role.ADMINISTRATOR)  # does both sides, and cannot delete a centre with batch records
    assert "waste batch records" in client.post(f"/centres/{w.centre.id}/delete").text
    assert "inspected" in client.post(f"/batches/{bid}/inspect", data=portions(
        **{f"i{w.pet_id}": ("accepted", "60", "")}) | {"measured_weight_kg": "60"}).text
    assert create(client, w.centre, w.glass_id)


def test_cannot_inspect_an_open_batch(db, world):
    w = world
    batch = batch_service.create_batch(db, w.collector, centre_id=str(w.centre.id), item_ids=[str(w.pet_id)])
    with pytest.raises(ServiceError, match="not transferred"):
        batch_service.inspect(db, batch, w.staff, measured_weight_kg="60", discrepancy_reason="", portions={})

"""Feature #13: Environmental Impact & Collection Analytics Dashboard (owner: Nowrin)."""
from datetime import date, datetime, timedelta

from app.models import (
    AcceptanceStatus,
    BinType,
    CollectionCentre,
    CollectionRecord,
    MaterialCategory,
    QualityStatus,
    Role,
    ServiceZone,
)

TODAY = date.today()


def _setup_data(db, make_user):
    z_moh = ServiceZone(name="Mohakhali", area_description="Mohakhali area")
    z_ban = ServiceZone(name="Banani", area_description="Banani area")
    db.add_all([z_moh, z_ban])

    b_y = BinType(name="Yellow bin", colour="#f2c200")
    db.add(b_y)
    db.flush()

    pet = MaterialCategory(name="PET Bottles", is_recyclable=True, points_per_kg=8, bin_type=b_y)
    db.add(pet)
    db.flush()

    centre = CollectionCentre(
        name="Mohakhali Hub",
        address="Plot 7",
        opening_hours="9-5",
        processing_capacity_kg=1000,
        materials=[pet],
    )
    db.add(centre)

    r1 = make_user(Role.RESIDENT, name="Household One")
    r2 = make_user(Role.RESIDENT, name="Household Two")
    make_user(Role.RESIDENT, name="Inactive Household")  # 3 total residents -> 2 participating = 67%

    # Record 1 (Mohakhali): 10 kg collected, 10 kg accepted, properly sorted
    rec1 = CollectionRecord(
        resident_id=r1.id,
        zone=z_moh,
        centre=centre,
        collected_at=datetime.combine(TODAY - timedelta(days=5), datetime.min.time().replace(hour=9)),
        acceptance_status=AcceptanceStatus.ACCEPTED.value,
    )
    rec1.add_item(pet, 10.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
    rec1.refresh_overall_quality()
    rec1.refresh_acceptance_status()

    # Record 2 (Banani): 8 kg collected, 4 kg accepted, partially contaminated
    rec2 = CollectionRecord(
        resident_id=r2.id,
        zone=z_ban,
        centre=centre,
        collected_at=datetime.combine(TODAY - timedelta(days=2), datetime.min.time().replace(hour=10)),
        acceptance_status=AcceptanceStatus.PARTIALLY_ACCEPTED.value,
    )
    rec2.add_item(pet, 8.0, quality_status=QualityStatus.PARTIALLY_CONTAMINATED.value, accepted_weight_kg=4.0)
    rec2.refresh_overall_quality()
    rec2.refresh_acceptance_status()

    # Record 3 (Banani): 5 kg collected, 0 kg accepted (pending centre acceptance), properly sorted
    rec3 = CollectionRecord(
        resident_id=r2.id,
        zone=z_ban,
        collected_at=datetime.combine(TODAY, datetime.min.time().replace(hour=11)),
        acceptance_status=AcceptanceStatus.PENDING.value,
    )
    rec3.add_item(pet, 5.0, quality_status=QualityStatus.PROPERLY_SORTED.value)
    rec3.refresh_overall_quality()

    db.add_all([rec1, rec2, rec3])
    db.commit()
    return z_moh, z_ban, pet, centre, rec1, rec2, rec3


def test_analytics_totals_area_insights_and_traceability(client, db, make_user, as_role):
    z_moh, z_ban, pet, _, rec1, rec2, rec3 = _setup_data(db, make_user)

    as_role(Role.MANAGER)
    dash = client.get("/analytics").text
    # Totals: 10 + 8 + 5 = 23.00 kg collected; 10 + 4 + 0 = 14.00 kg accepted; 1/3 = 33% incorrect; 2/3 = 67% participation
    assert "23.00" in dash and "14.00" in dash
    assert "33%" in dash and "67%" in dash
    assert "Mohakhali" in dash and "Banani" in dash
    assert "Top performing area: Mohakhali" in dash
    assert "Sorting attention needed: Banani" in dash
    assert "Total waste collected" in client.get("/dashboard").text

    # SRS T13: Tracing total collected lists all 3 exact handovers whose weights sum to 23.00 kg
    traced_all = client.get("/analytics/records").text
    assert "Sum collected:" in traced_all and "23.00 kg" in traced_all and "14.00 kg" in traced_all
    assert "Household One" in traced_all and "Household Two" in traced_all

    # Filtering by area (Banani) traces 8 + 5 = 13.00 kg collected, 4.00 kg accepted
    banani_dash = client.get("/analytics", params={"zone_id": str(z_ban.id)}).text
    assert "13.00" in banani_dash and "4.00" in banani_dash
    banani_trace = client.get("/analytics/records", params={"zone_id": str(z_ban.id)}).text
    assert "13.00 kg" in banani_trace and "Household One" not in banani_trace

    # Filtering by incorrect sorting traces only rec2 (8.00 kg)
    incorrect_trace = client.get("/analytics/records", params={"sorting": "incorrect"}).text
    assert "8.00 kg" in incorrect_trace and f"/history/records/{rec2.id}" in incorrect_trace
    assert f"/history/records/{rec1.id}" not in incorrect_trace

    # Filtering by material traces all 3 records
    mat_trace = client.get("/analytics/records", params={"material_id": str(pet.id)}).text
    assert "23.00 kg" in mat_trace

    # Invalid date range shows friendly error
    bad_dates = client.get(
        "/analytics",
        params={"date_from": TODAY.isoformat(), "date_to": (TODAY - timedelta(days=3)).isoformat()},
    ).text
    assert "cannot be after" in bad_dates


def test_analytics_access_control_and_acceptance_update(client, db, make_user, as_role):
    _, _, _, centre, _, _, rec3 = _setup_data(db, make_user)

    # Admin can view analytics and update acceptance on pending rec3 -> accepted kg increases from 14 to 19
    as_role(Role.ADMINISTRATOR)
    assert client.get("/analytics").status_code == 200
    assert client.get("/analytics/records").status_code == 200
    r = client.post(
        f"/history/records/{rec3.id}/acceptance",
        data={
            "centre_id": str(centre.id),
            "acceptance_status": AcceptanceStatus.ACCEPTED.value,
            f"accepted_{rec3.items[0].id}": "5.0",
        },
    )
    assert "Updated centre acceptance" in r.text
    assert "19.00" in client.get("/analytics").text

    # Only Manager and Administrator can access /analytics
    for role in (Role.RESIDENT, Role.COLLECTOR, Role.RECYCLER, Role.SPONSOR, Role.CENTRE_STAFF):
        as_role(role)
        assert client.get("/analytics").status_code == 403
        assert client.get("/analytics/records").status_code == 403

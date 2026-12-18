"""Feature #19: Eco-Points Wallet & Dispute Management (owner: Rifa)."""
import pytest
from sqlalchemy import select

from app.models import (
    AuditLog,
    DisputeStatus,
    EcoPointsWallet,
    PointsDispute,
    PointsEntry,
    PointsEntryStatus,
    PointsEntryType,
    Role,
)
from app.services import points_service
from app.services.validation import ServiceError
from tests.conftest import login


def test_wallet_distinguishes_pending_and_issued_and_blocks_spending_pending(client, db, as_role):
    resident = as_role(Role.RESIDENT)

    # First visit auto-creates the wallet; dashboard shows issued points
    page = client.get("/wallet").text
    assert "Officially issued (spendable)" in page and "Pending verification" in page

    e_issued = points_service.award_points(
        db,
        resident,
        points=60,
        description="6 kg Metal Cans",
        status=PointsEntryStatus.ISSUED,
        reference="HANDOVER-1",
    )
    e_pending = points_service.award_points(
        db,
        resident,
        points=100,
        description="20 kg Paper",
        status=PointsEntryStatus.PENDING,
        reference="HANDOVER-2",
    )

    wallet = points_service.get_or_create_wallet(db, resident)
    assert wallet.issued_balance == 60
    assert wallet.pending_balance == 100

    # SRS T19: pending points cannot be spent
    with pytest.raises(ServiceError, match="pending points cannot be spent"):
        points_service.spend_points(db, resident, points=80, description="Reward redemption")

    # Spending within issued balance succeeds
    points_service.spend_points(db, resident, points=40, description="Jute bag redemption")
    db.expire_all()
    wallet = points_service.get_or_create_wallet(db, resident)
    assert wallet.issued_balance == 20
    assert wallet.pending_balance == 100

    # Filtering by status on /wallet works
    issued_page = client.get("/wallet", params={"status": "issued"}).text
    assert "6 kg Metal Cans" in issued_page and "20 kg Paper" not in issued_page
    pending_page = client.get("/wallet", params={"status": "pending"}).text
    assert "20 kg Paper" in pending_page and "6 kg Metal Cans" not in pending_page
    assert "Eco-points (issued)" in client.get("/dashboard").text
    assert e_issued.is_issued and e_pending.is_pending


def test_dispute_submission_validation_and_cancellation(client, db, as_role):
    resident = as_role(Role.RESIDENT)
    entry = points_service.award_points(
        db, resident, points=25, description="5 kg Metal Cans", status=PointsEntryStatus.ISSUED
    )
    reversed_entry = points_service.award_points(
        db, resident, points=15, description="Mistaken credit", status=PointsEntryStatus.PENDING
    )
    reversed_entry.reverse("Duplicate")
    db.commit()

    # Empty reason refused; reversed entry refused
    r = client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(entry.id), "expected_points": "50", "reason": "  "},
    )
    assert r.status_code == 400 and "Reason is required" in r.text

    r = client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(reversed_entry.id), "expected_points": "", "reason": "Reversed"},
    )
    assert r.status_code == 400 and "already been reversed" in r.text

    # Valid dispute succeeds
    r = client.post(
        "/wallet/disputes/new",
        data={
            "entry_id": str(entry.id),
            "expected_points": "50",
            "reason": "Weight was 5 kg (50 pts), only 25 pts recorded.",
        },
    )
    assert r.status_code == 200 and "Waiting for administrator review" in r.text
    dispute = db.scalar(select(PointsDispute))
    assert (dispute.resident_id, dispute.entry_id, dispute.expected_points, dispute.status) == (
        resident.id,
        entry.id,
        50,
        DisputeStatus.PENDING,
    )

    # Duplicate pending dispute on same entry is refused
    r = client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(entry.id), "expected_points": "50", "reason": "Again"},
    )
    assert r.status_code == 400 and "already exists" in r.text

    # Resident can cancel their pending dispute and then re-submit
    assert "cancelled" in client.post(f"/wallet/disputes/{dispute.id}/cancel").text
    db.expire_all()
    assert db.get(PointsDispute, dispute.id).status == DisputeStatus.CANCELLED
    r = client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(entry.id), "expected_points": "50", "reason": "Re-submitted"},
    )
    assert r.status_code == 200 and "Waiting for administrator review" in r.text


def test_security_and_role_restrictions(client, db, make_user, as_role):
    resident1 = make_user(Role.RESIDENT)
    entry1 = points_service.award_points(
        db, resident1, points=30, description="Handover A", status=PointsEntryStatus.ISSUED
    )
    login(client, resident1.email)
    client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(entry1.id), "expected_points": "60", "reason": "Wrong weight"},
    )
    dispute_id = db.scalar(select(PointsDispute.id))

    # Another resident cannot dispute resident1's entry or view/cancel their dispute -> 403
    as_role(Role.RESIDENT)
    assert client.get(f"/wallet/disputes/new?entry_id={entry1.id}").status_code == 403
    assert client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(entry1.id), "expected_points": "60", "reason": "Steal"},
    ).status_code == 403
    assert db.scalar(select(PointsDispute.id).where(PointsDispute.reason == "Steal")) is None
    assert client.get(f"/wallet/disputes/{dispute_id}").status_code == 403
    assert client.post(f"/wallet/disputes/{dispute_id}/cancel").status_code == 403

    # Resident cannot perform admin actions or open admin pages -> 403
    assert client.get("/wallet/audit-log").status_code == 403
    assert client.get(f"/wallet/residents/{resident1.id}").status_code == 403
    assert client.post(
        f"/wallet/disputes/{dispute_id}/resolve",
        data={"adjustment_points": "30", "note": "Self approve"},
    ).status_code == 403
    assert client.post(f"/wallet/disputes/{dispute_id}/reject", data={"note": "x"}).status_code == 403
    assert client.post(f"/wallet/entries/{entry1.id}/reverse", data={"reason": "x"}).status_code == 403

    # Manager, Collector, Recycler, Sponsor, CentreStaff cannot access /wallet
    for role in (Role.MANAGER, Role.COLLECTOR, Role.RECYCLER, Role.SPONSOR, Role.CENTRE_STAFF):
        as_role(role)
        assert client.get("/wallet").status_code == 403
        assert client.get("/wallet/disputes").status_code == 403
        assert client.get("/wallet/audit-log").status_code == 403


def test_admin_resolves_dispute_with_adjustment_and_audit_log(client, db, make_user, as_role):
    resident = make_user(Role.RESIDENT, name="Amina Begum")
    e_issued = points_service.award_points(
        db, resident, points=25, description="Metal Cans handover", status=PointsEntryStatus.ISSUED
    )
    e_pending = points_service.award_points(
        db, resident, points=40, description="Plastic Bottles pending", status=PointsEntryStatus.PENDING
    )

    login(client, resident.email)
    client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(e_issued.id), "expected_points": "50", "reason": "Should be 50 pts"},
    )
    client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(e_pending.id), "expected_points": "55", "reason": "Should be 55 and issued"},
    )
    d1_id, d2_id = db.scalars(select(PointsDispute.id).order_by(PointsDispute.id)).all()

    admin = as_role(Role.ADMINISTRATOR)
    assert "Pending points disputes" in client.get("/dashboard").text

    # Negative adjustment exceeding issued balance (25) is refused (pending 40 cannot be deducted)
    r = client.post(
        f"/wallet/disputes/{d1_id}/resolve",
        data={"adjustment_points": "-30", "note": "Trying to over-deduct"},
    )
    assert "issued balance negative" in r.text

    # SRS T19: Resolve d1 with +25 adjustment -> wallet corrected & AuditLog recorded
    r = client.post(
        f"/wallet/disputes/{d1_id}/resolve",
        data={"adjustment_points": "25", "note": "Verified 5 kg receipt; added +25 pts."},
    )
    assert "resolved and recorded in the audit log" in r.text

    # Resolve d2 while also officially issuing the pending entry + adding +15 pts
    client.post(
        f"/wallet/disputes/{d2_id}/resolve",
        data={"adjustment_points": "15", "issue_pending": "true", "note": "Confirmed & issued."},
    )

    db.expire_all()
    d1 = db.get(PointsDispute, d1_id)
    d2 = db.get(PointsDispute, d2_id)
    wallet = points_service.get_or_create_wallet(db, resident)
    assert (d1.status, d1.adjustment_points, d1.reviewed_by_id) == (DisputeStatus.RESOLVED, 25, admin.id)
    assert d1.adjustment_entry is not None and d1.adjustment_entry.points == 25
    assert (d2.status, d2.adjustment_points) == (DisputeStatus.RESOLVED, 15)
    assert wallet.issued_balance == 25 + 25 + 40 + 15  # 105 issued
    assert wallet.pending_balance == 0

    # Audit log contains entry_issued + two dispute_resolved records
    logs = db.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert [l.action for l in logs] == ["dispute_resolved", "entry_issued", "dispute_resolved"]
    audit_page = client.get("/wallet/audit-log").text
    assert "Verified 5 kg receipt" in audit_page and "Amina Begum" in audit_page

    # Cannot resolve or reject an already resolved dispute
    assert "already resolved" in client.post(f"/wallet/disputes/{d1_id}/reject", data={"note": "x"}).text


def test_admin_rejects_dispute_and_manages_wallet_with_audit_log(client, db, make_user, as_role):
    resident = make_user(Role.RESIDENT, name="Tariq Hasan")
    e_issued = points_service.award_points(
        db, resident, points=30, description="Glass jars", status=PointsEntryStatus.ISSUED
    )
    e_pending = points_service.award_points(
        db, resident, points=20, description="Cardboard", status=PointsEntryStatus.PENDING
    )

    login(client, resident.email)
    client.post(
        "/wallet/disputes/new",
        data={"entry_id": str(e_issued.id), "expected_points": "90", "reason": "Want more"},
    )
    dispute_id = db.scalar(select(PointsDispute.id))

    as_role(Role.ADMINISTRATOR)
    # Rejection needs reason
    assert "Reason for rejection is required" in client.post(
        f"/wallet/disputes/{dispute_id}/reject", data={"note": ""}
    ).text
    client.post(f"/wallet/disputes/{dispute_id}/reject", data={"note": "Weight confirmed at 10 kg."})
    db.expire_all()
    assert db.get(PointsDispute, dispute_id).status == DisputeStatus.REJECTED

    # Admin issues pending entry directly
    assert "officially issued" in client.post(f"/wallet/entries/{e_pending.id}/issue").text
    db.expire_all()
    wallet = points_service.get_or_create_wallet(db, resident)
    assert wallet.issued_balance == 50 and wallet.pending_balance == 0

    # Manual adjustments: negative pending refused, negative > issued refused, valid +10 and -15 work
    assert "cannot be pending" in client.post(
        f"/wallet/residents/{resident.id}/adjust",
        data={"points": "-10", "status": "pending", "description": "bad"},
    ).text
    assert "only has 50 issued points" in client.post(
        f"/wallet/residents/{resident.id}/adjust",
        data={"points": "-60", "status": "issued", "description": "too much"},
    ).text
    client.post(
        f"/wallet/residents/{resident.id}/adjust",
        data={"points": "10", "status": "issued", "description": "Bonus for clean sorting"},
    )
    client.post(
        f"/wallet/residents/{resident.id}/adjust",
        data={"points": "-15", "status": "issued", "description": "Contamination penalty"},
    )
    db.expire_all()
    wallet = points_service.get_or_create_wallet(db, resident)
    assert wallet.issued_balance == 45  # 30 + 20 + 10 - 15

    # Reversing e_issued (+30) is allowed while 45 >= 30 -> leaves 15
    assert "reversed" in client.post(
        f"/wallet/entries/{e_issued.id}/reverse", data={"reason": "Duplicate submission"}
    ).text
    db.expire_all()
    wallet = points_service.get_or_create_wallet(db, resident)
    assert wallet.issued_balance == 15

    # Reversing e_pending (+20) would go below 0 (15 < 20) -> refused
    assert "only 15 issued points remain" in client.post(
        f"/wallet/entries/{e_pending.id}/reverse", data={"reason": "Too late"}
    ).text

    # Every action is recorded in the audit log
    actions = [l.action for l in db.scalars(select(AuditLog).order_by(AuditLog.id))]
    assert actions == [
        "dispute_rejected",
        "entry_issued",
        "manual_adjustment",
        "manual_adjustment",
        "entry_reversed",
    ]

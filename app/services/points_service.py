"""Business rules for #19 Eco-Points Wallet & Dispute Management (owner: Rifa).

Rules:
- Each resident has one EcoPointsWallet recording pending, issued, and reversed entries.
- Pending points are visible in the wallet but CANNOT be spent or deducted; only
  officially issued points count toward the spendable issued balance.
- Residents can submit disputes only against their own non-reversed points entries
  (attempting to dispute another resident's entry raises PermissionError -> 403).
- Only administrators review and resolve/reject disputes, issue pending entries,
  reverse entries, or make manual wallet adjustments.
- Every points adjustment and administrative action writes an immutable AuditLog entry.
"""
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AuditLog,
    DisputeStatus,
    EcoPointsWallet,
    PointsDispute,
    PointsEntry,
    PointsEntryStatus,
    PointsEntryType,
    Resident,
    Role,
    User,
)
from app.services import validation as v
from app.services.validation import ServiceError


def _require_admin(user: User) -> None:
    if user.role != Role.ADMINISTRATOR:
        raise PermissionError("Only administrators can perform this action.")


def can_view_dispute(user: User, dispute: PointsDispute) -> bool:
    return user.role == Role.ADMINISTRATOR or dispute.resident_id == user.id


# ---------- Wallets & Entries ----------


def get_or_create_wallet(db: Session, resident: Resident) -> EcoPointsWallet:
    stmt = (
        select(EcoPointsWallet)
        .where(EcoPointsWallet.resident_id == resident.id)
        .options(selectinload(EcoPointsWallet.entries).selectinload(PointsEntry.disputes))
    )
    wallet = db.scalar(stmt)
    if wallet is None:
        wallet = EcoPointsWallet(resident_id=resident.id)
        db.add(wallet)
        db.commit()
        wallet = db.scalar(stmt)
    return wallet


def list_residents_with_wallets(db: Session) -> list[tuple[Resident, EcoPointsWallet | None]]:
    residents = list(db.scalars(select(Resident).order_by(Resident.name)))
    wallets = {
        w.resident_id: w
        for w in db.scalars(
            select(EcoPointsWallet).options(selectinload(EcoPointsWallet.entries))
        )
    }
    return [(r, wallets.get(r.id)) for r in residents]


def get_entry(db: Session, entry_id: int) -> PointsEntry | None:
    return db.scalar(
        select(PointsEntry)
        .where(PointsEntry.id == entry_id)
        .options(
            selectinload(PointsEntry.wallet).selectinload(EcoPointsWallet.resident),
            selectinload(PointsEntry.wallet).selectinload(EcoPointsWallet.entries),
            selectinload(PointsEntry.disputes),
        )
    )


def award_points(
    db: Session,
    resident: Resident,
    *,
    points: int,
    description: str,
    status: PointsEntryStatus = PointsEntryStatus.PENDING,
    entry_type: PointsEntryType = PointsEntryType.EARNED,
    reference: str | None = None,
) -> PointsEntry:
    wallet = get_or_create_wallet(db, resident)
    try:
        entry = wallet.credit(
            points,
            entry_type=entry_type,
            status=status,
            description=v.text(description, "Description"),
            reference=reference,
        )
    except ValueError as e:
        raise ServiceError(str(e)) from None
    db.commit()
    return entry


def spend_points(
    db: Session,
    resident: Resident,
    *,
    points: int,
    description: str,
    reference: str | None = None,
) -> PointsEntry:
    wallet = get_or_create_wallet(db, resident)
    try:
        entry = wallet.debit(
            points,
            entry_type=PointsEntryType.REDEEMED,
            description=v.text(description, "Description"),
            reference=reference,
        )
    except ValueError as e:
        raise ServiceError(str(e)) from None
    db.commit()
    return entry


# ---------- Disputes ----------


def list_disputes(
    db: Session, *, resident: Resident | None = None, status: str = ""
) -> list[PointsDispute]:
    stmt = (
        select(PointsDispute)
        .options(
            selectinload(PointsDispute.resident),
            selectinload(PointsDispute.entry),
            selectinload(PointsDispute.reviewed_by),
            selectinload(PointsDispute.adjustment_entry),
        )
        .order_by(PointsDispute.submitted_at.desc(), PointsDispute.id.desc())
    )
    if resident is not None:
        stmt = stmt.where(PointsDispute.resident_id == resident.id)
    if status:
        stmt = stmt.where(PointsDispute.status == status)
    return list(db.scalars(stmt))


def count_disputes_by_status(db: Session, resident: Resident | None = None) -> dict[str, int]:
    stmt = select(PointsDispute.status, func.count()).group_by(PointsDispute.status)
    if resident is not None:
        stmt = stmt.where(PointsDispute.resident_id == resident.id)
    counts = {s.value: 0 for s in DisputeStatus}
    counts.update({status: n for status, n in db.execute(stmt)})
    return counts


def get_dispute(db: Session, dispute_id: int) -> PointsDispute | None:
    return db.scalar(
        select(PointsDispute)
        .where(PointsDispute.id == dispute_id)
        .options(
            selectinload(PointsDispute.resident),
            selectinload(PointsDispute.entry)
            .selectinload(PointsEntry.wallet)
            .selectinload(EcoPointsWallet.entries),
            selectinload(PointsDispute.reviewed_by),
            selectinload(PointsDispute.adjustment_entry),
        )
    )


def disputable_entries(db: Session, resident: Resident) -> list[PointsEntry]:
    wallet = get_or_create_wallet(db, resident)
    return [e for e in wallet.entries if not e.is_reversed and not e.has_open_dispute]


def check_entry_for_dispute(entry: PointsEntry, resident: Resident) -> None:
    if entry.wallet.resident_id != resident.id:
        raise PermissionError("You can only dispute points entries in your own wallet.")
    if entry.is_reversed:
        raise ServiceError("This entry has already been reversed and cannot be disputed.")
    if entry.has_open_dispute:
        raise ServiceError("A pending dispute already exists for this points entry.")


def submit_dispute(
    db: Session,
    resident: Resident,
    *,
    entry_id: str | int,
    expected_points: str = "",
    reason: str,
) -> PointsDispute:
    eid = v.integer(entry_id, "Points entry")
    entry = get_entry(db, eid)
    if entry is None:
        raise ServiceError("Please choose a valid points entry.")
    check_entry_for_dispute(entry, resident)

    expected = v.integer(expected_points, "Expected points", required=False, min_value=0, max_value=1_000_000)
    clean_reason = v.text(reason, "Reason", max_len=2000)

    dispute = PointsDispute(
        resident_id=resident.id,
        entry_id=entry.id,
        expected_points=expected,
        reason=clean_reason,
        status=DisputeStatus.PENDING.value,
    )
    db.add(dispute)
    db.commit()
    return dispute


def cancel_dispute(db: Session, dispute: PointsDispute, user: User) -> None:
    if dispute.resident_id != user.id:
        raise PermissionError("You can only cancel your own disputes.")
    if not dispute.is_pending:
        raise ServiceError("Only pending disputes can be cancelled.")
    dispute.cancel()
    db.commit()


# ---------- Administrator review & accountability ----------


def resolve_dispute(
    db: Session,
    dispute: PointsDispute,
    admin: User,
    *,
    adjustment_points: str = "0",
    issue_pending: bool = False,
    note: str,
) -> None:
    _require_admin(admin)
    if not dispute.is_pending:
        raise ServiceError(f"This dispute is already {dispute.status}.")

    delta = v.integer(
        adjustment_points if str(adjustment_points).strip() else "0",
        "Points adjustment",
        min_value=-1_000_000,
        max_value=1_000_000,
    )
    clean_note = v.text(note, "Resolution note", max_len=2000)
    wallet = dispute.entry.wallet

    if delta < 0 and wallet.issued_balance + delta < 0:
        raise ServiceError(
            f"An adjustment of {delta} points would make the resident's issued balance negative "
            f"({wallet.issued_balance} issued points available; pending points cannot be deducted)."
        )

    if issue_pending and dispute.entry.is_pending:
        dispute.entry.issue()
        db.add(
            AuditLog.record(
                actor=admin,
                action="entry_issued",
                wallet=wallet,
                dispute=dispute,
                entry=dispute.entry,
                points_delta=dispute.entry.points,
                details=(
                    f"Issued pending entry #{dispute.entry.id} ({dispute.entry.points:+d} pts) "
                    f"while resolving dispute #{dispute.id}."
                ),
            )
        )

    adj_entry: PointsEntry | None = None
    if delta != 0:
        adj_entry = PointsEntry(
            wallet=wallet,
            points=delta,
            entry_type=PointsEntryType.ADJUSTMENT.value,
            status=PointsEntryStatus.ISSUED.value,
            description=f"Dispute #{dispute.id} adjustment (entry #{dispute.entry_id})",
            reference=f"DISPUTE-{dispute.id}",
            issued_at=datetime.now(),
        )
        db.add(adj_entry)
        db.flush()

    dispute.resolve(clean_note, admin, adjustment_points=delta, adjustment_entry=adj_entry)
    db.add(
        AuditLog.record(
            actor=admin,
            action="dispute_resolved",
            wallet=wallet,
            dispute=dispute,
            entry=adj_entry or dispute.entry,
            points_delta=delta,
            details=(
                f"Resolved dispute #{dispute.id} for {dispute.resident.name} "
                f"(entry #{dispute.entry_id}, adjustment {delta:+d} pts): {clean_note}"
            ),
        )
    )
    db.commit()


def reject_dispute(db: Session, dispute: PointsDispute, admin: User, *, note: str) -> None:
    _require_admin(admin)
    if not dispute.is_pending:
        raise ServiceError(f"This dispute is already {dispute.status}.")
    clean_note = v.text(note, "Reason for rejection", max_len=2000)
    dispute.reject(clean_note, admin)
    db.add(
        AuditLog.record(
            actor=admin,
            action="dispute_rejected",
            wallet=dispute.entry.wallet,
            dispute=dispute,
            entry=dispute.entry,
            points_delta=0,
            details=(
                f"Rejected dispute #{dispute.id} for {dispute.resident.name} "
                f"(entry #{dispute.entry_id}): {clean_note}"
            ),
        )
    )
    db.commit()


def manual_adjustment(
    db: Session,
    wallet: EcoPointsWallet,
    admin: User,
    *,
    points: str,
    status: str,
    description: str,
) -> PointsEntry:
    _require_admin(admin)
    pts = v.integer(points, "Points", min_value=-1_000_000, max_value=1_000_000)
    if pts == 0:
        raise ServiceError("Points adjustment cannot be 0.")
    entry_status = PointsEntryStatus(
        v.choice(status, "Status", [PointsEntryStatus.ISSUED.value, PointsEntryStatus.PENDING.value])
    )
    if pts < 0 and entry_status == PointsEntryStatus.PENDING:
        raise ServiceError("Negative adjustments cannot be pending; deduct from officially issued points.")
    if pts < 0 and wallet.issued_balance + pts < 0:
        raise ServiceError(
            f"Cannot deduct {-pts} points; resident only has {wallet.issued_balance} issued points "
            "(pending points cannot be spent)."
        )
    clean_desc = v.text(description, "Reason / description", max_len=255)

    entry = PointsEntry(
        wallet=wallet,
        points=pts,
        entry_type=PointsEntryType.ADJUSTMENT.value,
        status=entry_status.value,
        description=clean_desc,
        reference="ADMIN-ADJ",
        issued_at=datetime.now() if entry_status == PointsEntryStatus.ISSUED else None,
    )
    db.add(entry)
    db.flush()
    db.add(
        AuditLog.record(
            actor=admin,
            action="manual_adjustment",
            wallet=wallet,
            entry=entry,
            points_delta=pts,
            details=(
                f"Manual {entry_status.value} adjustment of {pts:+d} pts for {wallet.resident.name}: "
                f"{clean_desc}"
            ),
        )
    )
    db.commit()
    return entry


def issue_entry(db: Session, entry: PointsEntry, admin: User, *, note: str = "") -> None:
    _require_admin(admin)
    if not entry.is_pending:
        raise ServiceError("Only pending entries can be issued.")
    clean_note = v.text(note, "Note", required=False, max_len=500)
    entry.issue()
    suffix = f": {clean_note}" if clean_note else "."
    db.add(
        AuditLog.record(
            actor=admin,
            action="entry_issued",
            wallet=entry.wallet,
            entry=entry,
            points_delta=entry.points,
            details=(
                f"Officially issued entry #{entry.id} ({entry.points:+d} pts) for {entry.wallet.resident.name}"
                f"{suffix}"
            ),
        )
    )
    db.commit()


def reverse_entry(db: Session, entry: PointsEntry, admin: User, *, reason: str) -> None:
    _require_admin(admin)
    if entry.is_reversed:
        raise ServiceError("This entry is already reversed.")
    clean_reason = v.text(reason, "Reason for reversal", max_len=255)
    if entry.is_issued and entry.points > 0 and entry.wallet.issued_balance - entry.points < 0:
        raise ServiceError(
            f"Cannot reverse +{entry.points} points because only {entry.wallet.issued_balance} issued points remain."
        )
    delta = -entry.points if entry.is_issued else 0
    entry.reverse(clean_reason)
    db.add(
        AuditLog.record(
            actor=admin,
            action="entry_reversed",
            wallet=entry.wallet,
            entry=entry,
            points_delta=delta,
            details=(
                f"Reversed entry #{entry.id} ({entry.points:+d} pts) for {entry.wallet.resident.name}: "
                f"{clean_reason}"
            ),
        )
    )
    db.commit()


def list_audit_logs(
    db: Session, *, action: str = "", wallet_id: int | None = None, dispute_id: int | None = None
) -> list[AuditLog]:
    stmt = (
        select(AuditLog)
        .options(
            selectinload(AuditLog.actor),
            selectinload(AuditLog.wallet).selectinload(EcoPointsWallet.resident),
        )
        .order_by(AuditLog.performed_at.desc(), AuditLog.id.desc())
    )
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if wallet_id is not None:
        stmt = stmt.where(AuditLog.wallet_id == wallet_id)
    if dispute_id is not None:
        stmt = stmt.where(AuditLog.dispute_id == dispute_id)
    return list(db.scalars(stmt))

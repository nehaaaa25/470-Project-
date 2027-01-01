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
- The points of a weighed handover (#15) go into the resident's wallet, pending or issued like the handover itself.
  When a handover is corrected (#11), a pending entry changes with it; for issued points the difference is added or
  taken back, but never more than the resident still has.
- Reversing the points entry of a reward redemption (#16) also cancels the redemption and returns the unit to stock.
  That is refused once the reward was collected.
- Everything that changes a balance locks the resident first, so two changes at once cannot make it negative.
"""
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AuditLog,
    CollectionRecord,
    DisputeStatus,
    EcoPointsWallet,
    PointsDispute,
    PointsEntry,
    PointsEntryStatus,
    PointsEntryType,
    Resident,
    Reward,
    Role,
    User,
)
from app.services import reward_service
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


def read_wallet(db: Session, resident_id: int) -> EcoPointsWallet:
    """Read the wallet again after lock()."""
    return db.scalar(select(EcoPointsWallet).where(EcoPointsWallet.resident_id == resident_id)
                     .options(selectinload(EcoPointsWallet.entries)).execution_options(populate_existing=True))


def lock(db: Session, resident_id: int, *, record_id: int | None = None, reward_id: int | None = None) -> None:
    """Lock everything a points change touches, always in this order: handover, resident, reward.

    Take all locks before reading anything. MySQL fixes what a transaction sees at its first normal read, so a value
    read after a later lock could still be the old one.
    """
    db.commit()  # end the old MySQL snapshot
    for model, row_id in ((CollectionRecord, record_id), (Resident, resident_id), (Reward, reward_id)):
        if row_id is not None:
            table = model.__table__
            db.execute(select(table.c.id).where(table.c.id == row_id).with_for_update())


def _lock_entry(db: Session, entry: PointsEntry) -> EcoPointsWallet:
    """Lock an entry's wallet, with the handover it came from or the reward it paid for."""
    resident_id = entry.wallet.resident_id
    lock(db, resident_id, record_id=entry.record_id, reward_id=entry.redemption.reward_id if entry.redemption else None)
    if entry.record is not None:
        db.refresh(entry.record)
    return read_wallet(db, resident_id)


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
    get_or_create_wallet(db, resident)
    lock(db, resident.id)
    wallet = read_wallet(db, resident.id)
    try:
        entry = wallet.debit(
            points,
            entry_type=PointsEntryType.REDEEMED,
            description=v.text(description, "Description"),
            reference=reference,
        )
    except ValueError as e:
        db.rollback()
        raise ServiceError(str(e)) from None
    db.commit()
    return entry


# ---------- Points of weighed handovers (#15, #11) ----------
# These run inside the transaction of the handover's own service, which locks first (see lock) and commits.


def credit_handover(wallet: EcoPointsWallet, record: CollectionRecord) -> None:
    """Put the points of a handover in the wallet, with the same status as the handover. Needs record.id."""
    if record.earned_points > 0:
        record.points_entries.append(wallet.credit(
            record.earned_points,
            status=PointsEntryStatus.ISSUED if record.is_points_issued else PointsEntryStatus.PENDING,
            description=f"{record.total_weight_kg:g} kg collected on {record.collected_at:%d %b %Y}",
            reference=f"HANDOVER-{record.id}"))


def issue_handover(db: Session, record: CollectionRecord, actor: User) -> None:
    """The handover's points became official. Handovers from before this link get their wallet entry now."""
    wallet = read_wallet(db, record.resident_id)
    if not record.points_entries:
        credit_handover(wallet, record)
    for entry in record.points_entries:
        if entry.is_pending:
            entry.issue()
    if record.earned_points:
        db.add(AuditLog.record(
            actor=actor, action="entry_issued", wallet=wallet, points_delta=record.earned_points,
            entry=record.points_entries[0],
            details=f"Officially issued the points of handover #{record.id} ({record.earned_points:+d} pts)."))


def correct_handover(db: Session, record: CollectionRecord, actor: User, *, points_before: int) -> str | None:
    """The handover now earns another number of points. Returns a remark when not all could be taken back."""
    entries = record.points_entries
    if (not entries and points_before) or any(e.is_reversed for e in entries):
        return None  # from before this link, or an administrator already decided about these points
    wallet = read_wallet(db, record.resident_id)
    if not entries:
        credit_handover(wallet, record)
        return None
    if entries[0].is_pending:
        entries[0].points = record.earned_points
        entries[0].description = f"{record.total_weight_kg:g} kg collected on {record.collected_at:%d %b %Y}"
        return None
    difference = record.earned_points - sum(e.points for e in entries)
    change = max(difference, -wallet.issued_balance)
    if change:
        text = {"description": f"Correction of handover #{record.id}", "reference": f"HANDOVER-{record.id}",
                "entry_type": PointsEntryType.ADJUSTMENT}
        entry = wallet.credit(change, **text) if change > 0 else wallet.debit(-change, **text)
        entries.append(entry)
        db.add(AuditLog.record(
            actor=actor, action="handover_corrected", wallet=wallet, entry=entry, points_delta=change,
            details=f"Handover #{record.id} was corrected from {points_before} to {record.earned_points} pts."))
    if change != difference:
        return f"{change - difference} points could not be taken back, because they were already spent"
    return None


def _issue(entry: PointsEntry) -> None:
    """Issue a pending entry, and the handover it came from with it."""
    if entry.record is not None:
        if entry.record.is_disputed:
            raise ServiceError("The resident disputes this handover. Answer that dispute before issuing its points.")
        entry.record.issue_points()
    entry.issue()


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
    wallet = _lock_entry(db, dispute.entry)
    db.refresh(dispute)
    if not dispute.is_pending:
        db.rollback()
        raise ServiceError(f"This dispute is already {dispute.status}.")

    if delta < 0 and wallet.issued_balance + delta < 0:
        raise ServiceError(
            f"An adjustment of {delta} points would make the resident's issued balance negative "
            f"({wallet.issued_balance} issued points available; pending points cannot be deducted)."
        )

    if issue_pending and dispute.entry.is_pending:
        _issue(dispute.entry)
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
    clean_desc = v.text(description, "Reason / description", max_len=255)
    lock(db, wallet.resident_id)
    read_wallet(db, wallet.resident_id)
    if pts < 0 and wallet.issued_balance + pts < 0:
        raise ServiceError(
            f"Cannot deduct {-pts} points; resident only has {wallet.issued_balance} issued points "
            "(pending points cannot be spent)."
        )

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
    _lock_entry(db, entry)
    if not entry.is_pending:
        raise ServiceError("Only pending entries can be issued.")
    _issue(entry)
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


def _undo_redemption(db: Session, entry: PointsEntry) -> None:
    """The points of a reward go back to the resident, so the code must stop working and the unit returns to stock."""
    db.refresh(entry.redemption)
    if not entry.redemption.is_ready:
        raise ServiceError("The sponsor already handed over this reward, so its points cannot be given back. "
                           "Use a manual adjustment if the resident should get points.")
    reward = reward_service.read_reward(db, entry.redemption.reward_id)
    reward.stock_quantity += 1
    entry.redemption.cancel()


def reverse_entry(db: Session, entry: PointsEntry, admin: User, *, reason: str) -> None:
    _require_admin(admin)
    if entry.is_reversed:
        raise ServiceError("This entry is already reversed.")
    clean_reason = v.text(reason, "Reason for reversal", max_len=255)
    _lock_entry(db, entry)
    if entry.is_reversed:
        raise ServiceError("This entry is already reversed.")
    if entry.redemption is not None:
        _undo_redemption(db, entry)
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

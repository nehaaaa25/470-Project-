"""Business rules for #11 Weighed Waste Handover & Quality Inspection (owner: Nowrin).

Rules:
- Collectors record the weight and sorting quality of each material at pickup (history_service.record_collection).
  Every recorded handover then waits for the resident's review.
- Only the resident of the household can confirm or dispute a handover. A dispute needs a reason.
  Confirming is final.
- A dispute is answered by the collector of that handover, by whoever recorded it, or by a manager or administrator.
  They always explain their answer, and can correct weights and quality, remove a material or add one.
  The handover then goes back to the resident, who can confirm it or dispute it again.
- Corrected materials get new points and a new accepted weight; the others keep theirs. The resident's wallet (#19)
  follows the new points.
- A material that was sent to a centre in a batch (#12) cannot be removed any more, only corrected.
- Every answer is kept in the handover's log, with old and new values for a correction.
- Residents see their own handovers, collectors the ones they collected or recorded, managers and administrators all.

Every change first locks the handover's row, so an answer is never based on values that were just changed.
"""
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    CollectionRecord,
    CollectionRecordItem,
    HandoverEvent,
    HandoverStatus,
    MaterialCategory,
    QualityStatus,
    Role,
    User,
)
from app.models.handover import HandoverAction
from app.services import points_service
from app.services import validation as v
from app.services.validation import ServiceError

MANAGER_ROLES = (Role.MANAGER, Role.ADMINISTRATOR)


def can_answer(user: User, record: CollectionRecord) -> bool:
    return user.role in MANAGER_ROLES or (
        user.role == Role.COLLECTOR and user.id in (record.collector_id, record.recorded_by_id))


def can_view(user: User, record: CollectionRecord) -> bool:
    return can_answer(user, record) or (user.role == Role.RESIDENT and user.id == record.resident_id)


# ---------- Queries ----------


def _visible_to(user: User) -> list:
    if user.role in MANAGER_ROLES:
        return []
    if user.role == Role.COLLECTOR:
        return [or_(CollectionRecord.collector_id == user.id, CollectionRecord.recorded_by_id == user.id)]
    return [CollectionRecord.resident_id == user.id]


def list_handovers(db: Session, user: User, *, status: str = "") -> list[CollectionRecord]:
    stmt = select(CollectionRecord).where(*_visible_to(user)).options(
        selectinload(CollectionRecord.resident), selectinload(CollectionRecord.collector),
        selectinload(CollectionRecord.items).selectinload(CollectionRecordItem.material))
    if status:
        stmt = stmt.where(CollectionRecord.handover_status == status)
    return list(db.scalars(stmt.order_by(CollectionRecord.collected_at.desc(), CollectionRecord.id.desc())))


def count_by_status(db: Session, user: User) -> dict[str, int]:
    counts = {s.value: 0 for s in HandoverStatus}
    rows = db.execute(select(CollectionRecord.handover_status, func.count()).where(*_visible_to(user))
                      .group_by(CollectionRecord.handover_status))
    counts.update({status: n for status, n in rows})
    return counts


def _handover(record_id: int):
    return select(CollectionRecord).where(CollectionRecord.id == record_id).options(
        selectinload(CollectionRecord.resident), selectinload(CollectionRecord.collector),
        selectinload(CollectionRecord.recorded_by), selectinload(CollectionRecord.booking),
        selectinload(CollectionRecord.items).selectinload(CollectionRecordItem.material),
        selectinload(CollectionRecord.items).selectinload(CollectionRecordItem.batch),
        selectinload(CollectionRecord.items).selectinload(CollectionRecordItem.decision),
        selectinload(CollectionRecord.events).selectinload(HandoverEvent.actor))


def get_handover(db: Session, record_id: int) -> CollectionRecord | None:
    return db.scalar(_handover(record_id))


def _lock(db: Session, record: CollectionRecord) -> None:
    points_service.lock(db, record.resident_id, record_id=record.id)  # a correction can change the wallet too
    if db.scalar(_handover(record.id).execution_options(populate_existing=True)) is None:
        raise ServiceError("This handover no longer exists.")


# ---------- Resident ----------


def _check_reviewable(record: CollectionRecord) -> None:
    if record.is_disputed:
        raise ServiceError("You already disputed this handover. Please wait for an answer.")
    if not record.is_awaiting_review:
        raise ServiceError("You already confirmed this handover, so it can no longer be changed.")


def _check_own(record: CollectionRecord, resident: User) -> None:
    if resident.role != Role.RESIDENT or record.resident_id != resident.id:
        raise PermissionError("You can only review handovers of your own household.")


def version_of(record: CollectionRecord) -> str:
    """Changes with every answer, so a resident cannot confirm values that were corrected after they opened the page."""
    return str(len(record.events))


def confirm(db: Session, record: CollectionRecord, resident: User, *, version: str) -> None:
    """WasteHandover.confirm()"""
    _check_own(record, resident)
    try:
        _lock(db, record)
        _check_reviewable(record)
        if version != version_of(record):
            raise ServiceError("This handover was changed after you opened it. Please check it again.")
    except ServiceError:
        db.rollback()
        raise
    record.confirm()
    record.events.append(HandoverEvent(actor_id=resident.id, action=HandoverAction.CONFIRMED.value))
    db.commit()


def dispute(db: Session, record: CollectionRecord, resident: User, *, reason: str) -> None:
    """WasteHandover.dispute(reason)"""
    _check_own(record, resident)
    reason = v.text(reason, "Reason for the dispute", max_len=2000)
    try:
        _lock(db, record)
        _check_reviewable(record)
    except ServiceError:
        db.rollback()
        raise
    record.dispute(reason)
    record.events.append(HandoverEvent(actor_id=resident.id, action=HandoverAction.DISPUTED.value, note=reason))
    db.commit()


# ---------- Collector / manager: answer a dispute ----------


def _read_result(raw: dict, name: str) -> tuple[float, str, str | None]:
    weight = v.number(raw.get("weight_kg"), f"Weight of {name}", min_value=0, max_value=10_000, exclusive_min=True)
    weight = round(weight, 2)
    if weight == 0:
        raise ServiceError(f"Weight of {name} must be at least 0.01 kg.")
    quality = v.choice(raw.get("quality_status"), f"Quality of {name}", [q.value for q in QualityStatus])
    return weight, quality, v.text(raw.get("quality_note"), f"Note for {name}", required=False)


def _describe(weight: float, quality: str, note: str | None) -> str:
    return f"{weight:.2f} kg, {QualityStatus(quality).label.lower()}" + (f" ({note})" if note else "")


def _apply_corrections(db: Session, record: CollectionRecord, actor: User, items: dict[int, dict],
                       added: dict) -> list[str]:
    """Returns one line for each change; an empty list means the record stays as it was."""
    changes = []
    points_before = record.earned_points
    for item in list(record.items):
        raw = items.get(item.id)
        if raw is None:
            continue
        name = item.material.name
        old = (item.weight_kg, item.quality_status, item.quality_note or None)
        if raw.get("remove"):
            if item.batch and not item.batch.is_open:
                raise ServiceError(f"{name} was already sent to a centre in batch #{item.batch_id}, so it cannot be "
                                   "removed. Correct its weight instead.")
            record.items.remove(item)
            changes.append(f"{name}: removed (was {_describe(*old)})")
            continue
        new = _read_result(raw, name)
        if new != old:
            item.correct(*new)
            changes.append(f"{name}: {_describe(*old)} → {_describe(*new)}")
    if str(added.get("material_id") or "").strip() or str(added.get("weight_kg") or "").strip():
        material = db.get(MaterialCategory, v.integer(added.get("material_id"), "Material to add"))
        if material is None:
            raise ServiceError("Please choose a valid material to add.")
        weight, quality, note = _read_result(added, material.name)
        record.add_item(material, weight, quality_status=quality, quality_note=note)
        changes.append(f"{material.name}: added, {_describe(weight, quality, note)}")
    if not record.items:
        raise ServiceError("A handover needs at least one material.")
    if changes:
        record.refresh_overall_quality()
        record.refresh_acceptance_status()
        if record.earned_points != points_before:
            changes.append(f"Points: {points_before} → {record.earned_points}")
            remark = points_service.correct_handover(db, record, actor, points_before=points_before)
            if remark:
                changes.append(remark)
    return changes


def answer_dispute(db: Session, record: CollectionRecord, actor: User, *, note: str, items: dict[int, dict] | None = None,
                   added: dict | None = None) -> bool:
    """Answer the resident and ask for their review again. Returns True when the record was corrected."""
    if not can_answer(actor, record):
        raise PermissionError("Only the collector of this handover or a manager can answer the dispute.")
    note = v.text(note, "Answer to the resident", max_len=2000)
    try:
        _lock(db, record)
        if not record.is_disputed:
            raise ServiceError("This handover has no open dispute.")
        with db.no_autoflush:
            changes = _apply_corrections(db, record, actor, items or {}, added or {})
    except ServiceError:
        db.rollback()
        raise
    action = HandoverAction.CORRECTED if changes else HandoverAction.EXPLAINED
    record.reopen_review()
    record.events.append(HandoverEvent(actor_id=actor.id, action=action.value, note=note,
                                       changes="\n".join(changes) or None))
    db.commit()
    return bool(changes)

"""Business rules for #12 Waste Batch Transfer & Centre Acceptance (owner: Nowrin).

Rules:
- Collectors group the materials they collected into a batch for one centre; managers and administrators can batch
  everyone's. A material is in at most one batch, the centre must accept it, and its handover must not be disputed.
- While a batch is open, materials can be added and removed, or the batch deleted. Transferring it fixes its contents.
- Centre staff inspect batches sent to the centre they work at; managers and administrators can do it for every centre.
  They weigh the whole batch once and accept or reject each portion. An inspection is final.
- If the measured weight differs from the collectors' recorded weight, the difference must be explained.
  Rejecting a portion, or accepting less of it than was recorded, needs a reason.
- The decisions become the accepted weights that #13 and #15 show. Eco-points do not change.
- A handover that waits for the centre stays pending until all of its materials were inspected.

Locks are always taken in the same order: the batch, then the handovers in it (handover_service locks those too).
"""
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AcceptanceStatus,
    BatchInspection,
    BatchStatus,
    CollectionCentre,
    CollectionRecord,
    CollectionRecordItem,
    HandoverStatus,
    PortionDecision,
    Role,
    User,
    WasteBatch,
)
from app.models.batch import Decision
from app.services import dropoff_service
from app.services import validation as v
from app.services.validation import ServiceError

MANAGER_ROLES = (Role.MANAGER, Role.ADMINISTRATOR)


# ---------- Who may do what ----------


def _own_records(user: User):
    return or_(CollectionRecord.collector_id == user.id, CollectionRecord.recorded_by_id == user.id)


def _visible_to(user: User) -> list:
    if user.role in MANAGER_ROLES:
        return []
    if user.role == Role.CENTRE_STAFF:
        return [WasteBatch.centre_id == user.centre_id, WasteBatch.status != BatchStatus.OPEN]
    return [or_(WasteBatch.created_by_id == user.id,
                WasteBatch.items.any(CollectionRecordItem.record.has(_own_records(user))))]


def can_view(db: Session, user: User, batch: WasteBatch) -> bool:
    return db.scalar(select(WasteBatch.id).where(WasteBatch.id == batch.id, *_visible_to(user))) is not None


def can_edit(user: User, batch: WasteBatch) -> bool:
    return user.role in MANAGER_ROLES or (user.role == Role.COLLECTOR and batch.created_by_id == user.id)


def can_inspect(user: User, batch: WasteBatch) -> bool:
    return dropoff_service.can_manage(user, batch.centre_id)


def _check_editor(user: User, batch: WasteBatch) -> None:
    if not can_edit(user, batch):
        raise PermissionError("You can only change batches you created.")


# ---------- Queries ----------


def _batches():
    items = selectinload(WasteBatch.items)
    record = items.selectinload(CollectionRecordItem.record)
    inspection = selectinload(WasteBatch.inspection)
    return select(WasteBatch).options(
        selectinload(WasteBatch.centre).selectinload(CollectionCentre.materials),
        selectinload(WasteBatch.created_by), selectinload(WasteBatch.transferred_by),
        items.selectinload(CollectionRecordItem.material), items.selectinload(CollectionRecordItem.decision),
        record.selectinload(CollectionRecord.resident), record.selectinload(CollectionRecord.collector),
        inspection.selectinload(BatchInspection.inspected_by), inspection.selectinload(BatchInspection.decisions))


def get_batch(db: Session, batch_id: int) -> WasteBatch | None:
    return db.scalar(_batches().where(WasteBatch.id == batch_id))


def list_batches(db: Session, user: User, *, status: str = "") -> list[WasteBatch]:
    stmt = _batches().where(*_visible_to(user))
    if status:
        stmt = stmt.where(WasteBatch.status == status)
    return list(db.scalars(stmt.order_by(WasteBatch.id.desc())))


def count_by_status(db: Session, user: User) -> dict[str, int]:
    counts = {s.value: 0 for s in BatchStatus}
    rows = db.execute(select(WasteBatch.status, func.count()).where(*_visible_to(user)).group_by(WasteBatch.status))
    counts.update({status: n for status, n in rows})
    return counts


def waiting_items(db: Session, user: User, centre: CollectionCentre | None = None) -> list[CollectionRecordItem]:
    """Collected materials this user can still batch, for one centre: only what that centre accepts.

    Handovers that were given to a centre without a batch, and decided there, are left out.
    """
    stmt = select(CollectionRecordItem).join(CollectionRecordItem.record).options(
        selectinload(CollectionRecordItem.material),
        selectinload(CollectionRecordItem.record).selectinload(CollectionRecord.resident),
        selectinload(CollectionRecordItem.record).selectinload(CollectionRecord.collector),
    ).where(
        CollectionRecordItem.batch_id.is_(None),
        CollectionRecord.handover_status != HandoverStatus.DISPUTED,
        or_(CollectionRecord.centre_id.is_(None), CollectionRecord.acceptance_status == AcceptanceStatus.PENDING,
            CollectionRecord.items.any(CollectionRecordItem.batch_id.is_not(None))))
    if user.role not in MANAGER_ROLES:
        stmt = stmt.where(_own_records(user))
    if centre is not None:
        stmt = stmt.where(CollectionRecordItem.material_id.in_([m.id for m in centre.materials]))
    stmt = stmt.order_by(CollectionRecord.collected_at, CollectionRecord.id, CollectionRecordItem.id)
    return list(db.scalars(stmt.execution_options(populate_existing=True)))


# ---------- Locking ----------


def _lock_records(db: Session, item_filter) -> None:
    ids = sorted(set(db.scalars(select(CollectionRecordItem.record_id).where(item_filter))))
    table = CollectionRecord.__table__
    db.execute(select(table.c.id).where(table.c.id.in_(ids)).order_by(table.c.id).with_for_update())


def _lock(db: Session, batch: WasteBatch, status: BatchStatus) -> None:
    """Lock the batch and its handovers, read them again and check nobody moved the batch on meanwhile."""
    db.commit()  # end the old MySQL snapshot, so the checks see what was saved while we waited
    table = WasteBatch.__table__
    db.execute(select(table.c.id).where(table.c.id == batch.id).with_for_update())
    _lock_records(db, CollectionRecordItem.batch_id == batch.id)
    if db.scalar(_batches().where(WasteBatch.id == batch.id).execution_options(populate_existing=True)) is None:
        raise ServiceError("This batch no longer exists.")
    if batch.status != status:
        raise ServiceError(f"This batch is already {batch.status.replace('_', ' ')}."
                           if status == BatchStatus.OPEN or not batch.is_open
                           else "This batch was not transferred to the centre yet.")


# ---------- Collector: build and transfer a batch ----------


def _choose_items(db: Session, user: User, centre: CollectionCentre, item_ids: list[str]) -> list[CollectionRecordItem]:
    wanted = {v.integer(i, "Material") for i in item_ids}
    if not wanted:
        raise ServiceError("Choose at least one collected material.")
    _lock_records(db, CollectionRecordItem.id.in_(wanted))
    chosen = [i for i in waiting_items(db, user, centre) if i.id in wanted]
    if len(chosen) != len(wanted):
        raise ServiceError("Some of the chosen materials can no longer be added: they are in another batch, disputed, "
                           "or not accepted by this centre. Please check the list and choose again.")
    return chosen


def create_batch(db: Session, actor: User, *, centre_id: str, item_ids: list[str]) -> WasteBatch:
    """Collector.createBatch()"""
    centre = db.get(CollectionCentre, v.integer(centre_id, "Centre"))
    if centre is None or not centre.is_active:
        raise ServiceError("Please choose an active centre.")
    db.commit()
    try:
        items = _choose_items(db, actor, centre, item_ids)
    except ServiceError:
        db.rollback()
        raise
    batch = WasteBatch(centre=centre, created_by_id=actor.id, status=BatchStatus.OPEN.value, items=items)
    db.add(batch)
    db.commit()
    return batch


def add_items(db: Session, batch: WasteBatch, actor: User, *, item_ids: list[str]) -> int:
    """WasteBatch.addItem(i)"""
    _check_editor(actor, batch)
    try:
        _lock(db, batch, BatchStatus.OPEN)
        items = _choose_items(db, actor, batch.centre, item_ids)
    except ServiceError:
        db.rollback()
        raise
    batch.items.extend(items)
    db.commit()
    return len(items)


def remove_item(db: Session, batch: WasteBatch, actor: User, *, item_id: int) -> None:
    _check_editor(actor, batch)
    try:
        _lock(db, batch, BatchStatus.OPEN)
        item = next((i for i in batch.items if i.id == item_id), None)
        if item is None:
            raise ServiceError("This material is not in the batch any more.")
    except ServiceError:
        db.rollback()
        raise
    batch.items.remove(item)
    db.commit()


def delete_batch(db: Session, batch: WasteBatch, actor: User) -> None:
    _check_editor(actor, batch)
    try:
        _lock(db, batch, BatchStatus.OPEN)
    except ServiceError:
        db.rollback()
        raise
    batch.items.clear()  # they wait for a batch again
    db.flush()
    db.delete(batch)
    db.commit()


def transfer(db: Session, batch: WasteBatch, actor: User) -> None:
    """WasteBatch.transferTo(c)"""
    _check_editor(actor, batch)
    try:
        _lock(db, batch, BatchStatus.OPEN)
        if not batch.items:
            raise ServiceError("This batch is empty. Add a material first.")
        if not batch.centre.is_active:
            raise ServiceError(f"{batch.centre.name} is not active any more. Delete this batch and choose another centre.")
        refused = sorted({i.material.name for i in batch.items if not batch.centre.accepts_material(i.material)})
        if refused:
            raise ServiceError(f"{batch.centre.name} does not accept {', '.join(refused)} any more. Remove it first.")
        disputed = sorted({i.record_id for i in batch.items if i.record.is_disputed})
        if disputed:
            numbers = ", ".join(f"#{n}" for n in disputed)
            raise ServiceError(f"The resident disputes handover {numbers}. Answer the dispute or remove its materials first.")
    except ServiceError:
        db.rollback()
        raise
    batch.transfer(actor)
    for item in batch.items:
        item.record.centre_id = batch.centre_id
    db.commit()


# ---------- Centre: inspect ----------


def _decide(item: CollectionRecordItem, raw: dict) -> PortionDecision:
    """BatchInspection.decidePortion(i)"""
    name = f"{item.material.name} (handover #{item.record_id})"
    recorded = round(item.weight_kg, 2)
    choice = v.choice(raw.get("decision"), f"Decision for {name}", [Decision.ACCEPTED, Decision.REJECTED])
    accepted = 0.0
    if choice == Decision.ACCEPTED:
        accepted = round(v.number(raw.get("accepted_kg"), f"Accepted weight of {name}", min_value=0,
                                  max_value=recorded), 2)
        if accepted == 0:
            raise ServiceError(f"Accepted weight of {name} must be at least 0.01 kg. Reject the portion instead.")
        if accepted < recorded:
            choice = Decision.PARTIALLY_ACCEPTED
    reason = v.text(raw.get("reason"), f"Reason for {name}", required=False)
    if choice != Decision.ACCEPTED and not reason:
        raise ServiceError(f"Please give a reason for {name}: " + (
            "it is rejected." if choice == Decision.REJECTED
            else f"you accept {accepted:.2f} kg of {recorded:.2f} kg."))
    return PortionDecision(item=item, decision=str(choice), recorded_weight_kg=recorded, accepted_weight_kg=accepted,
                           reason=reason)


def inspect(db: Session, batch: WasteBatch, actor: User, *, measured_weight_kg: str, discrepancy_reason: str,
            portions: dict[int, dict]) -> BatchInspection:
    """CentreStaff.inspectBatch(b). `portions` holds decision, accepted_kg and reason for each item id."""
    if not can_inspect(actor, batch):
        raise PermissionError("You can only inspect batches sent to your own centre.")
    try:
        _lock(db, batch, BatchStatus.IN_TRANSIT)
        recorded = batch.recorded_weight_kg
        measured = round(v.number(measured_weight_kg, "Measured weight", min_value=0, max_value=1_000_000,
                                  exclusive_min=True), 2)
        reason = v.text(discrepancy_reason, "Explanation", required=False, max_len=2000)
        if measured != recorded and not reason:
            raise ServiceError(f"The collectors recorded {recorded:.2f} kg and you measured {measured:.2f} kg. "
                               "Please explain the difference.")
        with db.no_autoflush:
            decisions = [_decide(item, portions.get(item.id, {})) for item in batch.items]
        accepted = round(sum(d.accepted_weight_kg for d in decisions), 2)
        if accepted > measured:
            raise ServiceError(f"You accept {accepted:.2f} kg, but the batch weighs only {measured:.2f} kg. "
                               "Please lower the accepted weight of a portion.")
    except ServiceError:
        db.rollback()
        raise
    inspection = BatchInspection(inspected_by_id=actor.id, recorded_weight_kg=recorded, measured_weight_kg=measured,
                                 discrepancy_reason=reason if measured != recorded else None, decisions=decisions)
    batch.finish(inspection)
    for decision in decisions:
        decision.item.accepted_weight_kg = decision.accepted_weight_kg
    for record in {d.item.record for d in decisions}:
        record.refresh_acceptance_status()
    db.commit()
    return inspection

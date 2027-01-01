"""Business rules for #15 Household Waste Collection History (owner: Nowrin).

Rules:
- Residents can only view their own household's collection history and records
  (opening another household's history URL raises PermissionError -> 403).
- Collectors, managers, and administrators can record household waste collection
  activities (weighed materials, quality inspection results, and earned points)
  and view household histories.
- Collection weights must be > 0; non-recyclable or contaminated items earn 0 points,
  partially contaminated items earn 50%, and properly sorted recyclable items earn
  round(weight_kg * points_per_kg).
- Recording a collection linked to a PickupBooking marks that booking completed, and its stop on an
  open collection round as collected (#8). A booking is weighed once.
- Every recorded collection is a handover that waits for the resident's review (#11, handover_service.py).
  Points of a disputed handover cannot be issued until the dispute is answered.
- Only managers and administrators can issue points. What a collector records stays pending until one of them does.
- The earned points go into the resident's eco-points wallet (#19), pending or issued like the handover.
"""
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AcceptanceStatus,
    BookingStatus,
    CollectionCentre,
    CollectionHistory,
    CollectionRecord,
    CollectionRecordItem,
    Collector,
    MaterialCategory,
    PickupBooking,
    PointsIssueStatus,
    QualityStatus,
    Resident,
    Role,
    ServiceZone,
    User,
)
from app.services import points_service, round_service
from app.services import validation as v
from app.services.validation import ServiceError

RECORDER_ROLES = (Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR)
ISSUER_ROLES = (Role.MANAGER, Role.ADMINISTRATOR)


def is_recorder(user: User) -> bool:
    return user.role in {r.value for r in RECORDER_ROLES}


def is_issuer(user: User) -> bool:
    return user.role in {r.value for r in ISSUER_ROLES}


def can_view_resident_history(user: User, resident_id: int) -> bool:
    return is_recorder(user) or (user.role == Role.RESIDENT and user.id == resident_id)


def can_view_record(user: User, record: CollectionRecord) -> bool:
    return can_view_resident_history(user, record.resident_id)


# ---------- Queries ----------


def get_history(db: Session, resident: Resident) -> CollectionHistory:
    records = list(
        db.scalars(
            select(CollectionRecord)
            .where(CollectionRecord.resident_id == resident.id)
            .options(
                selectinload(CollectionRecord.items)
                .selectinload(CollectionRecordItem.material)
                .selectinload(MaterialCategory.bin_type),
                selectinload(CollectionRecord.collector),
                selectinload(CollectionRecord.booking),
                selectinload(CollectionRecord.zone),
                selectinload(CollectionRecord.centre),
                selectinload(CollectionRecord.recorded_by),
            )
            .order_by(CollectionRecord.collected_at.desc(), CollectionRecord.id.desc())
        )
    )
    bookings = list(
        db.scalars(
            select(PickupBooking)
            .where(PickupBooking.resident_id == resident.id)
            .order_by(PickupBooking.scheduled_date.desc(), PickupBooking.id.desc())
        )
    )
    return CollectionHistory(resident, records, bookings)


def filter_records(
    records: list[CollectionRecord], *, quality: str = "", material_id: int | None = None
) -> list[CollectionRecord]:
    out = records
    if quality:
        out = [r for r in out if r.quality_status == quality]
    if material_id is not None:
        out = [r for r in out if any(item.material_id == material_id for item in r.items)]
    return out


def get_record(db: Session, record_id: int) -> CollectionRecord | None:
    return db.scalar(
        select(CollectionRecord)
        .where(CollectionRecord.id == record_id)
        .options(
            selectinload(CollectionRecord.resident),
            selectinload(CollectionRecord.collector),
            selectinload(CollectionRecord.booking),
            selectinload(CollectionRecord.zone),
            selectinload(CollectionRecord.centre),
            selectinload(CollectionRecord.recorded_by),
            selectinload(CollectionRecord.items)
            .selectinload(CollectionRecordItem.material)
            .selectinload(MaterialCategory.bin_type),
            selectinload(CollectionRecord.items).selectinload(CollectionRecordItem.decision),
        )
    )


def list_recent_records(db: Session, limit: int = 30) -> list[CollectionRecord]:
    return list(
        db.scalars(
            select(CollectionRecord)
            .options(
                selectinload(CollectionRecord.resident),
                selectinload(CollectionRecord.collector),
                selectinload(CollectionRecord.items).selectinload(CollectionRecordItem.material),
            )
            .order_by(CollectionRecord.collected_at.desc(), CollectionRecord.id.desc())
            .limit(limit)
        )
    )


def list_household_summaries(db: Session) -> list[dict]:
    residents = list(db.scalars(select(Resident).order_by(Resident.name)))
    records = list(
        db.scalars(
            select(CollectionRecord).options(selectinload(CollectionRecord.items))
        )
    )
    by_res: dict[int, list[CollectionRecord]] = {}
    for rec in records:
        by_res.setdefault(rec.resident_id, []).append(rec)

    summaries = []
    for res in residents:
        recs = by_res.get(res.id, [])
        clean = sum(1 for r in recs if r.quality_status == QualityStatus.PROPERLY_SORTED)
        summaries.append(
            {
                "resident": res,
                "collections": len(recs),
                "total_kg": round(sum(r.total_weight_kg for r in recs), 2),
                "points": sum(r.earned_points for r in recs),
                "clean_rate": round(clean * 100 / len(recs)) if recs else 0,
            }
        )
    return summaries


def eligible_bookings_for_resident(db: Session, resident_id: int) -> list[PickupBooking]:
    """Scheduled pickups, and ones the collector already marked on the round sheet (#8) but did not weigh yet."""
    weighed = select(CollectionRecord.booking_id).where(CollectionRecord.booking_id.is_not(None))
    return list(
        db.scalars(
            select(PickupBooking)
            .where(
                PickupBooking.resident_id == resident_id,
                PickupBooking.status.in_([BookingStatus.SCHEDULED, BookingStatus.DELAYED, BookingStatus.COMPLETED]),
                PickupBooking.id.not_in(weighed),
            )
            .order_by(PickupBooking.scheduled_date.desc(), PickupBooking.id.desc())
        )
    )


# ---------- Recording & Issuing ----------


def record_collection(
    db: Session,
    actor: User,
    *,
    resident_id: str | int,
    collected_date: str,
    booking_id: str = "",
    zone_id: str = "",
    centre_id: str = "",
    collector_id: str = "",
    quality_note: str = "",
    points_status: str = PointsIssueStatus.ISSUED.value,
    acceptance_status: str = "",
    items_data: list[dict],
    today: date | None = None,
) -> CollectionRecord:
    if not is_recorder(actor):
        raise PermissionError("Only collectors, managers, and administrators can record collections.")

    today = today or date.today()
    rid = v.integer(resident_id, "Household / resident")
    resident = db.get(Resident, rid)
    if resident is None:
        raise ServiceError("Please choose a valid household.")

    c_day = v.date_value(collected_date, "Collection date")
    if c_day > today:
        raise ServiceError("Collection date cannot be in the future.")

    booking: PickupBooking | None = None
    if str(booking_id or "").strip():
        bid = v.integer(booking_id, "Pickup booking")
        booking = db.get(PickupBooking, bid)
        if booking is None or booking.resident_id != resident.id:
            raise ServiceError("The selected pickup booking does not belong to this household.")
        if db.scalar(select(CollectionRecord.id).where(CollectionRecord.booking_id == booking.id).limit(1)):
            raise ServiceError("This pickup was already weighed and recorded.")

    zone: ServiceZone | None = None
    if str(zone_id or "").strip():
        zid = v.integer(zone_id, "Service zone")
        zone = db.get(ServiceZone, zid)
        if zone is None:
            raise ServiceError("Please choose a valid service zone.")

    centre: CollectionCentre | None = None
    if str(centre_id or "").strip():
        cid_centre = v.integer(centre_id, "Collection centre")
        centre = db.get(CollectionCentre, cid_centre)
        if centre is None:
            raise ServiceError("Please choose a valid collection centre.")

    collector: Collector | None = None
    if actor.role == Role.COLLECTOR:
        collector = db.get(Collector, actor.id)
    elif str(collector_id or "").strip():
        cid = v.integer(collector_id, "Collector")
        collector = db.get(Collector, cid)
        if collector is None:
            raise ServiceError("Please choose a valid collector.")

    p_status = PointsIssueStatus(
        v.choice(points_status, "Points status", [s.value for s in PointsIssueStatus])
    )
    if str(acceptance_status or "").strip():
        a_status = AcceptanceStatus(
            v.choice(acceptance_status, "Acceptance status", [s.value for s in AcceptanceStatus])
        )
    else:
        a_status = AcceptanceStatus.PENDING if p_status == PointsIssueStatus.PENDING else AcceptanceStatus.ACCEPTED
    if not is_issuer(actor):
        p_status = PointsIssueStatus.PENDING  # only the points wait for a manager; the accepted weight does not change

    clean_note = v.text(quality_note, "Inspection note", required=False, max_len=2000)

    if not items_data:
        raise ServiceError("Please record at least one weighed material item.")

    points_service.get_or_create_wallet(db, resident)
    record = CollectionRecord(
        resident_id=resident.id,
        booking=booking,
        zone=zone,
        centre=centre,
        collector=collector,
        recorded_by=actor,
        collected_at=datetime.combine(c_day, datetime.now().time().replace(microsecond=0)),
        quality_note=clean_note,
        acceptance_status=a_status.value,
        points_status=p_status.value,
    )

    for idx, raw in enumerate(items_data, 1):
        mid = v.integer(raw.get("material_id"), f"Material (row {idx})")
        material = db.get(MaterialCategory, mid)
        if material is None:
            raise ServiceError(f"Material in row {idx} was not found.")
        weight = v.number(
            raw.get("weight_kg"),
            f"Weight in kg (row {idx})",
            min_value=0,
            max_value=10_000,
            exclusive_min=True,
        )
        q_status = QualityStatus(
            v.choice(
                raw.get("quality_status") or QualityStatus.PROPERLY_SORTED.value,
                f"Quality status (row {idx})",
                [s.value for s in QualityStatus],
            )
        )
        item_note = v.text(raw.get("quality_note"), f"Item note (row {idx})", required=False, max_len=255)
        accepted_kg = None
        if raw.get("accepted_weight_kg") is not None and str(raw.get("accepted_weight_kg")).strip() != "":
            accepted_kg = v.number(
                raw.get("accepted_weight_kg"),
                f"Accepted weight in kg (row {idx})",
                min_value=0,
                max_value=weight,
            )
        record.add_item(
            material,
            weight,
            quality_status=q_status.value,
            quality_note=item_note,
            accepted_weight_kg=accepted_kg,
        )

    record.refresh_overall_quality()
    record.refresh_acceptance_status()
    if booking is not None:
        round_service.booking_was_weighed(booking)
    if booking is not None and booking.status in (BookingStatus.SCHEDULED, BookingStatus.DELAYED, BookingStatus.MISSED):
        booking.status = BookingStatus.COMPLETED.value

    db.add(record)
    db.flush()
    points_service.credit_handover(points_service.get_or_create_wallet(db, resident), record)
    db.commit()
    return record


def issue_record_points(db: Session, record: CollectionRecord, actor: User) -> None:
    if not is_issuer(actor):
        raise PermissionError("Only managers and administrators can issue pending points.")
    points_service.get_or_create_wallet(db, record.resident)
    points_service.lock(db, record.resident_id, record_id=record.id)
    db.expire_all()  # the checks see what was saved while we waited
    if record.is_points_issued:
        raise ServiceError("Points for this collection are already officially issued.")
    if record.is_disputed:
        raise ServiceError("The resident disputes this handover. Answer the dispute before issuing its points.")
    record.issue_points()
    points_service.issue_handover(db, record, actor)
    db.commit()

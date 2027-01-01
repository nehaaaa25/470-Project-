"""Business rules for #13 Environmental Impact & Collection Analytics Dashboard (owner: Nowrin).

Rules:
- Only managers and administrators can view the analytics dashboard and trace records.
- Total waste collected (kg) and total waste accepted (kg) are always computed directly
  from persisted CollectionRecord and CollectionRecordItem rows so every dashboard
  figure matches the traced handover records behind it.
- Incorrect sorting frequency tracks records/items that were partially contaminated or
  contaminated; participation tracks distinct active households relative to total residents.
"""
from datetime import date, datetime, time

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    AcceptanceStatus,
    AnalyticsDashboard,
    CollectionCentre,
    CollectionRecord,
    CollectionRecordItem,
    MaterialCategory,
    Resident,
    ServiceZone,
)
from app.services import validation as v
from app.services.validation import ServiceError


def _parse_filters(
    *,
    zone_id: str = "",
    date_from: str = "",
    date_to: str = "",
    material_id: str = "",
    sorting: str = "",
    acceptance: str = "",
) -> dict:
    raw_zone = (zone_id or "").strip()
    parsed_zone: int | str | None = None
    if raw_zone == "unassigned":
        parsed_zone = "unassigned"
    elif raw_zone:
        parsed_zone = v.integer(raw_zone, "Service zone", min_value=1)

    parsed_from: date | None = None
    if (date_from or "").strip():
        parsed_from = v.date_value(date_from, "From date")

    parsed_to: date | None = None
    if (date_to or "").strip():
        parsed_to = v.date_value(date_to, "To date")

    if parsed_from and parsed_to and parsed_from > parsed_to:
        raise ServiceError("'From date' cannot be after 'To date'.")

    parsed_mat: int | None = None
    if (material_id or "").strip():
        parsed_mat = v.integer(material_id, "Material", min_value=1)

    clean_sorting = sorting if sorting in ("clean", "incorrect") else ""
    clean_acceptance = acceptance if acceptance in ("accepted", "pending", "rejected") else ""

    return {
        "zone_id": parsed_zone,
        "zone_raw": raw_zone,
        "date_from": parsed_from,
        "date_from_raw": parsed_from.isoformat() if parsed_from else "",
        "date_to": parsed_to,
        "date_to_raw": parsed_to.isoformat() if parsed_to else "",
        "material_id": parsed_mat,
        "material_raw": str(parsed_mat) if parsed_mat else "",
        "sorting": clean_sorting,
        "acceptance": clean_acceptance,
    }


def _query_records(db: Session, filters: dict) -> list[CollectionRecord]:
    stmt = (
        select(CollectionRecord)
        .options(
            selectinload(CollectionRecord.resident),
            selectinload(CollectionRecord.zone),
            selectinload(CollectionRecord.centre),
            selectinload(CollectionRecord.collector),
            selectinload(CollectionRecord.items)
            .selectinload(CollectionRecordItem.material)
            .selectinload(MaterialCategory.bin_type),
        )
        .order_by(CollectionRecord.collected_at.desc(), CollectionRecord.id.desc())
    )
    if filters["zone_id"] == "unassigned":
        stmt = stmt.where(CollectionRecord.zone_id.is_(None))
    elif filters["zone_id"] is not None:
        stmt = stmt.where(CollectionRecord.zone_id == filters["zone_id"])

    if filters["date_from"] is not None:
        stmt = stmt.where(CollectionRecord.collected_at >= datetime.combine(filters["date_from"], time.min))
    if filters["date_to"] is not None:
        stmt = stmt.where(CollectionRecord.collected_at <= datetime.combine(filters["date_to"], time.max))

    records = list(db.scalars(stmt))

    if filters["material_id"] is not None:
        mid = filters["material_id"]
        records = [r for r in records if any(item.material_id == mid for item in r.items)]
    if filters["sorting"] == "clean":
        records = [r for r in records if not r.has_incorrect_sorting]
    elif filters["sorting"] == "incorrect":
        records = [r for r in records if r.has_incorrect_sorting]

    if filters["acceptance"] == "accepted":
        records = [
            r
            for r in records
            if r.acceptance_status in (AcceptanceStatus.ACCEPTED, AcceptanceStatus.PARTIALLY_ACCEPTED)
        ]
    elif filters["acceptance"] == "pending":
        records = [r for r in records if r.acceptance_status == AcceptanceStatus.PENDING]
    elif filters["acceptance"] == "rejected":
        records = [r for r in records if r.acceptance_status == AcceptanceStatus.REJECTED]

    return records


def build_dashboard(
    db: Session, *, zone_id: str = "", date_from: str = "", date_to: str = ""
) -> tuple[AnalyticsDashboard, dict]:
    filters = _parse_filters(zone_id=zone_id, date_from=date_from, date_to=date_to)
    records = _query_records(db, filters)
    zones = list(db.scalars(select(ServiceZone).order_by(ServiceZone.name)))
    total_residents = db.scalar(select(func.count()).select_from(Resident)) or 0
    return AnalyticsDashboard(records, zones, total_residents), filters


def trace_handovers(
    db: Session,
    *,
    zone_id: str = "",
    date_from: str = "",
    date_to: str = "",
    material_id: str = "",
    sorting: str = "",
    acceptance: str = "",
) -> tuple[list[CollectionRecord], dict, dict]:
    filters = _parse_filters(
        zone_id=zone_id,
        date_from=date_from,
        date_to=date_to,
        material_id=material_id,
        sorting=sorting,
        acceptance=acceptance,
    )
    records = _query_records(db, filters)
    summary = {
        "count": len(records),
        "collected_kg": round(sum(r.total_weight_kg for r in records), 2),
        "accepted_kg": round(sum(r.total_accepted_kg for r in records), 2),
        "incorrect_count": sum(1 for r in records if r.has_incorrect_sorting),
        "households": len({r.resident_id for r in records}),
    }
    return records, filters, summary


def update_record_acceptance(
    db: Session,
    record: CollectionRecord,
    *,
    centre_id: str = "",
    acceptance_status: str,
    accepted_weights: dict[int, str] | None = None,
) -> None:
    if any(item.batch_id for item in record.items):
        raise ServiceError("Materials of this collection are in a batch, so the centre's inspection decides what is "
                           "accepted (#12).")
    if str(centre_id or "").strip():
        cid = v.integer(centre_id, "Collection centre")
        centre = db.get(CollectionCentre, cid)
        if centre is None:
            raise ServiceError("Please choose a valid collection centre.")
        record.centre = centre
    else:
        record.centre = None

    status = AcceptanceStatus(
        v.choice(acceptance_status, "Acceptance status", [s.value for s in AcceptanceStatus])
    )
    record.acceptance_status = status.value

    if status == AcceptanceStatus.REJECTED:
        for item in record.items:
            item.accepted_weight_kg = 0.0
    elif status == AcceptanceStatus.PENDING:
        for item in record.items:
            item.accepted_weight_kg = None
    elif accepted_weights:
        for item in record.items:
            if item.id in accepted_weights and str(accepted_weights[item.id]).strip() != "":
                val = v.number(
                    accepted_weights[item.id],
                    f"Accepted weight for {item.material.name}",
                    min_value=0,
                    max_value=item.weight_kg,
                )
                item.accepted_weight_kg = round(val, 2)
        record.refresh_acceptance_status()

    db.commit()

"""Feature #15: Household Waste Collection History (owner: Nowrin)

MVC files for this feature:
    Model      -> app/models/history.py           CollectionRecord, CollectionRecordItem, CollectionHistory
    Service    -> app/services/history_service.py rules (household privacy, points calculation, recording)
    Controller -> this file                       URLs under /history
    View       -> app/templates/history/          HTML pages

Residents see their own household's collection history: pickups, weighed materials,
quality inspection results, earned points, and monthly/material recycling progress.
Collectors, managers, and administrators can record collections and inspect household histories.
"""
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, StaffUser, found, require_roles
from app.models import AcceptanceStatus, CollectionCentre, Collector, PointsIssueStatus, QualityStatus, Resident, Role, ServiceZone, User
from app.services import analytics_service, handover_service
from app.services import history_service as svc
from app.services import material_service
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/history",
    tags=["#15 Collection history"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
RecorderUser = Annotated[User, Depends(require_roles(Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR))]

ITEM_ROWS = 4


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _render_resident_history(
    request: Request,
    db: DbSession,
    resident: Resident,
    *,
    quality: str = "",
    material_id: str = "",
    viewing_as_staff: bool = False,
):
    history = svc.get_history(db, resident)
    valid_qualities = {q.value for q in QualityStatus}
    quality = quality if quality in valid_qualities else ""
    mat_id = int(material_id) if material_id.isdigit() else None

    filtered_records = svc.filter_records(history.records, quality=quality, material_id=mat_id)
    materials = material_service.list_categories(db)
    monthly = history.monthly_progress()
    breakdown = history.material_breakdown()

    return render(
        request,
        "history/index.html",
        {
            "resident": resident,
            "history": history,
            "records": filtered_records,
            "bookings": history.get_pickup_history(),
            "materials": materials,
            "quality": quality,
            "material_id": mat_id,
            "qualities": list(QualityStatus),
            "breakdown": breakdown,
            "monthly": monthly,
            "viewing_as_staff": viewing_as_staff,
            "can_issue": svc.is_issuer(request.state.user),
        },
    )


@router.get("")
def history_index(request: Request, db: DbSession, user: LoggedInUser, quality: str = "", material_id: str = ""):
    if user.role == Role.RESIDENT:
        return _render_resident_history(
            request, db, user, quality=quality, material_id=material_id, viewing_as_staff=False
        )

    return render(
        request,
        "history/staff.html",
        {
            "summaries": svc.list_household_summaries(db),
            "recent_records": svc.list_recent_records(db),
        },
    )


@router.get("/residents/{resident_id}")
def resident_history(
    request: Request,
    db: DbSession,
    user: LoggedInUser,
    resident_id: int,
    quality: str = "",
    material_id: str = "",
):
    if not svc.can_view_resident_history(user, resident_id):
        raise HTTPException(status_code=403, detail="You can only view your own household collection history.")
    resident = found(db.get(Resident, resident_id), "Resident")
    return _render_resident_history(
        request,
        db,
        resident,
        quality=quality,
        material_id=material_id,
        viewing_as_staff=svc.is_recorder(user),
    )


# ---------- Record collection (collector / manager / admin) ----------


def _record_form_ctx(
    db: DbSession,
    user: User,
    *,
    form: dict | None = None,
    rows: list[dict] | None = None,
    error: str | None = None,
) -> dict:
    from sqlalchemy import select

    residents = list(db.scalars(select(Resident).order_by(Resident.name)))
    collectors = list(db.scalars(select(Collector).order_by(Collector.name)))
    zones = list(db.scalars(select(ServiceZone).order_by(ServiceZone.name)))
    centres = list(db.scalars(select(CollectionCentre).order_by(CollectionCentre.name)))
    materials = material_service.list_categories(db)

    form = form or {
        "resident_id": str(residents[0].id) if residents else "",
        "collected_date": date.today().isoformat(),
        "booking_id": "",
        "zone_id": "",
        "centre_id": "",
        "collector_id": str(user.id) if user.role == Role.COLLECTOR else "",
        "points_status": PointsIssueStatus.ISSUED.value,
        "quality_note": "",
    }
    bookings = (
        svc.eligible_bookings_for_resident(db, int(form["resident_id"]))
        if str(form.get("resident_id", "")).isdigit()
        else []
    )
    if rows is None:
        rows = [
            {
                "material_id": str(materials[0].id) if i == 0 and materials else "",
                "weight_kg": "",
                "quality_status": QualityStatus.PROPERLY_SORTED.value,
                "quality_note": "",
            }
            for i in range(ITEM_ROWS)
        ]

    return {
        "form": form,
        "rows": rows,
        "residents": [(r.id, f"{r.name} ({r.address})") for r in residents],
        "collectors": [(c.id, f"{c.name} ({c.vehicle_no or 'No vehicle'})") for c in collectors],
        "zones": [(z.id, z.name) for z in zones],
        "centres": [(c.id, c.name) for c in centres],
        "bookings": [(b.id, f"#{b.id} · {b.scheduled_date:%d %b %Y} · {b.type_label}") for b in bookings],
        "materials": [(m.id, f"{m.name} ({m.points_per_kg} pts/kg)") for m in materials],
        "qualities": [(q.value, q.label) for q in QualityStatus],
        "points_statuses": [(PointsIssueStatus.ISSUED.value, "Officially issued"),
                            (PointsIssueStatus.PENDING.value, "Pending verification")],
        "is_collector": user.role == Role.COLLECTOR,
        "error": error,
    }


@router.get("/record")
def record_page(request: Request, db: DbSession, actor: RecorderUser, resident_id: int | None = None,
                booking_id: int | None = None):
    form = None
    if resident_id is not None:
        res = found(db.get(Resident, resident_id), "Resident")
        form = {
            "resident_id": str(res.id),
            "collected_date": date.today().isoformat(),
            "booking_id": str(booking_id or ""),  # the round sheet (#8) links here with its booking
            "collector_id": str(actor.id) if actor.role == Role.COLLECTOR else "",
            "points_status": PointsIssueStatus.ISSUED.value,
            "quality_note": "",
        }
    return render(request, "history/record_form.html", _record_form_ctx(db, actor, form=form))


@router.post("/record")
async def record_submit(request: Request, db: DbSession, actor: RecorderUser):
    data = await request.form()
    form = {
        "resident_id": str(data.get("resident_id", "")),
        "collected_date": str(data.get("collected_date", "")),
        "booking_id": str(data.get("booking_id", "")),
        "zone_id": str(data.get("zone_id", "")),
        "centre_id": str(data.get("centre_id", "")),
        "collector_id": str(data.get("collector_id", "")),
        "points_status": str(data.get("points_status", PointsIssueStatus.ISSUED.value)),
        "quality_note": str(data.get("quality_note", "")),
    }

    material_ids = data.getlist("material_id")
    weights = data.getlist("weight_kg")
    qualities = data.getlist("item_quality")
    item_notes = data.getlist("item_note")

    rows = []
    items_data = []
    for i in range(max(len(material_ids), len(weights), ITEM_ROWS)):
        mid = str(material_ids[i]) if i < len(material_ids) else ""
        wt = str(weights[i]) if i < len(weights) else ""
        qs = str(qualities[i]) if i < len(qualities) else QualityStatus.PROPERLY_SORTED.value
        note = str(item_notes[i]) if i < len(item_notes) else ""
        rows.append({"material_id": mid, "weight_kg": wt, "quality_status": qs, "quality_note": note})
        if mid.strip() or wt.strip():
            items_data.append({"material_id": mid, "weight_kg": wt, "quality_status": qs, "quality_note": note})

    try:
        record = svc.record_collection(
            db,
            actor,
            resident_id=form["resident_id"],
            collected_date=form["collected_date"],
            booking_id=form["booking_id"],
            zone_id=form["zone_id"],
            centre_id=form["centre_id"],
            collector_id=form["collector_id"],
            quality_note=form["quality_note"],
            points_status=form["points_status"],
            items_data=items_data,
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        ctx = _record_form_ctx(db, actor, form=form, rows=rows, error=str(e))
        return render(request, "history/record_form.html", ctx, status_code=400)

    flash(
        request,
        f"Collection #{record.id} recorded ({record.total_weight_kg:g} kg, {record.earned_points} pts).",
    )
    return _go(f"/history/records/{record.id}")


# ---------- Single collection record ----------


@router.get("/records/{record_id}")
def record_detail(request: Request, db: DbSession, user: LoggedInUser, record_id: int):
    record = found(svc.get_record(db, record_id), "Collection record")
    if not svc.can_view_record(user, record):
        raise HTTPException(status_code=403, detail="You can only view your own household collection records.")
    from sqlalchemy import select
    centres = list(db.scalars(select(CollectionCentre).order_by(CollectionCentre.name)))
    return render(
        request,
        "history/detail.html",
        {
            "record": record,
            "is_staff": svc.is_recorder(user),
            "can_issue": svc.is_issuer(user),
            "can_open_handover": handover_service.can_view(user, record),
            "centres": [(c.id, c.name) for c in centres],
            "acceptance_statuses": [(s.value, s.label) for s in AcceptanceStatus],
        },
    )


@router.post("/records/{record_id}/acceptance")
async def record_update_acceptance(request: Request, db: DbSession, staff: StaffUser, record_id: int):
    record = found(svc.get_record(db, record_id), "Collection record")
    data = await request.form()
    weights = {item.id: str(data.get(f"accepted_{item.id}", "")) for item in record.items}
    try:
        analytics_service.update_record_acceptance(
            db,
            record,
            centre_id=str(data.get("centre_id", "")),
            acceptance_status=str(data.get("acceptance_status", "")),
            accepted_weights=weights,
        )
        flash(request, f"Updated centre acceptance for collection #{record.id}.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/history/records/{record.id}")


@router.post("/records/{record_id}/issue-points")
def record_issue_points(request: Request, db: DbSession, staff: StaffUser, record_id: int):
    record = found(svc.get_record(db, record_id), "Collection record")
    try:
        svc.issue_record_points(db, record, staff)
        flash(request, f"Points for collection #{record.id} ({record.earned_points} pts) are now officially issued.")
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/history/records/{record.id}")

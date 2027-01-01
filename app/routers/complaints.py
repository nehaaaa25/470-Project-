"""Feature #9: Missed Pickup Complaints (owner: Esha)

MVC files for this feature:
    Model      -> app/models/complaint.py          MissedPickupComplaint, ComplaintStatus
    Service    -> app/services/complaint_service.py rules (booking eligibility, slot offers, resolution)
    Controller -> this file                         URLs under /complaints
    View       -> app/templates/complaints/         HTML pages

Residents submit missed-pickup complaints linked to one of their pickup bookings.
Managers and administrators review complaints and can offer a new pickup time slot,
resolve directly, or reject with a reason.
"""
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, StaffUser, found, require_roles
from app.models import ComplaintStatus, Role, TIME_SLOTS, User
from app.services import complaint_service as svc
from app.services import plan_service
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/complaints",
    tags=["#9 Missed pickup complaints"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load_complaint(db, complaint_id: int, user: User):
    complaint = found(svc.get_complaint(db, complaint_id), "Complaint")
    if not svc.can_view(user, complaint):
        raise HTTPException(status_code=403, detail="You can only view your own complaints.")
    return complaint


def _booking_options(bookings) -> list[tuple[int, str]]:
    return [
        (
            b.id,
            f"#{b.id} · {b.scheduled_date:%a %d %b %Y}{f', {b.time_label}' if b.slot else ''} · {b.type_label} · {b.address}",
        )
        for b in bookings
    ]


@router.get("")
def complaints_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    status = status if status in {s.value for s in ComplaintStatus} else ""
    if svc.is_reviewer(user):
        ctx = {
            "complaints": svc.list_complaints(db, status=status),
            "counts": svc.count_by_status(db),
            "status": status,
            "reviewer": True,
        }
    else:
        ctx = {
            "complaints": svc.list_complaints(db, resident=user, status=status),
            "counts": svc.count_by_status(db, resident=user),
            "status": status,
            "reviewer": False,
        }
    return render(request, "complaints/index.html", ctx)


# ---------- Resident: file a complaint ----------


@router.get("/new")
def complaint_new_page(request: Request, db: DbSession, user: ResidentUser, booking_id: int | None = None):
    error = None
    selected_booking = None
    if booking_id is not None:
        selected_booking = found(plan_service.get_booking(db, booking_id), "Pickup booking")
        try:
            svc.check_booking_for_complaint(db, selected_booking, user)
        except PermissionError as e:
            raise HTTPException(status_code=403, detail=str(e))
        except ServiceError as e:
            error = str(e)
            selected_booking = None

    bookings = svc.eligible_bookings(db, user)
    form = {"booking_id": str(selected_booking.id) if selected_booking else (str(bookings[0].id) if bookings else "")}
    return render(
        request,
        "complaints/new.html",
        {
            "form": form,
            "bookings": bookings,
            "booking_options": _booking_options(bookings),
            "error": error,
        },
    )


@router.post("/new")
def complaint_create(
    request: Request,
    db: DbSession,
    user: ResidentUser,
    booking_id: Text = "",
    description: Text = "",
):
    form = {"booking_id": booking_id, "description": description}
    try:
        complaint = svc.submit_complaint(db, user, booking_id=booking_id, description=description)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        bookings = svc.eligible_bookings(db, user)
        ctx = {
            "form": form,
            "bookings": bookings,
            "booking_options": _booking_options(bookings),
            "error": str(e),
        }
        return render(request, "complaints/new.html", ctx, status_code=400)

    flash(request, f"Complaint #{complaint.id} submitted. Management will review it shortly.")
    return _go(f"/complaints/{complaint.id}")


# ---------- One complaint ----------


@router.get("/{complaint_id}")
def complaint_detail(request: Request, db: DbSession, user: LoggedInUser, complaint_id: int):
    complaint = _load_complaint(db, complaint_id, user)
    today = date.today()
    ctx = {
        "complaint": complaint,
        "reviewer": svc.is_reviewer(user),
        "time_slots": TIME_SLOTS,
        "min_offer_date": (today + timedelta(days=1)).isoformat(),
        "max_offer_date": (today + timedelta(days=svc.MAX_OFFER_DAYS)).isoformat(),
        "offer_form": {
            "offered_date": (
                complaint.offered_date.isoformat()
                if complaint.offered_date
                else (today + timedelta(days=1)).isoformat()
            ),
            "time_slot": complaint.offered_time_slot or TIME_SLOTS[0][0],
            "note": complaint.resolution_note or "",
        },
    }
    return render(request, "complaints/detail.html", ctx)


@router.post("/{complaint_id}/offer-slot")
def complaint_offer_slot(
    request: Request,
    db: DbSession,
    staff: StaffUser,
    complaint_id: int,
    offered_date: Text = "",
    time_slot: Text = "",
    note: Text = "",
):
    complaint = _load_complaint(db, complaint_id, staff)
    try:
        svc.offer_new_slot(db, complaint, staff, offered_date=offered_date, time_slot=time_slot, note=note)
        flash(
            request,
            f"Offered new pickup slot on {complaint.offered_date:%d %b %Y} ({complaint.offered_slot_label}).",
        )
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/complaints/{complaint.id}")


@router.post("/{complaint_id}/resolve")
def complaint_resolve(
    request: Request, db: DbSession, staff: StaffUser, complaint_id: int, note: Text = ""
):
    complaint = _load_complaint(db, complaint_id, staff)
    try:
        svc.resolve(db, complaint, staff, note=note)
        flash(request, f"Complaint #{complaint.id} marked as resolved.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/complaints/{complaint.id}")


@router.post("/{complaint_id}/reject")
def complaint_reject(
    request: Request, db: DbSession, staff: StaffUser, complaint_id: int, note: Text = ""
):
    complaint = _load_complaint(db, complaint_id, staff)
    try:
        svc.reject(db, complaint, staff, note=note)
        flash(request, f"Complaint #{complaint.id} rejected.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/complaints/{complaint.id}")


@router.post("/{complaint_id}/accept-slot")
def complaint_accept_slot(request: Request, db: DbSession, user: ResidentUser, complaint_id: int):
    complaint = _load_complaint(db, complaint_id, user)
    try:
        replacement = svc.accept_offered_slot(db, complaint, user)
        flash(
            request,
            f"Replacement pickup #{replacement.id} confirmed for {replacement.scheduled_date:%d %b %Y} "
            f"({complaint.offered_slot_label}).",
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/complaints/{complaint.id}")


@router.post("/{complaint_id}/decline-slot")
def complaint_decline_slot(
    request: Request, db: DbSession, user: ResidentUser, complaint_id: int, note: Text = ""
):
    complaint = _load_complaint(db, complaint_id, user)
    try:
        svc.decline_offered_slot(db, complaint, user, note=note)
        flash(request, "Slot declined. Management can offer you a different pickup time.", "info")
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/complaints/{complaint.id}")


@router.post("/{complaint_id}/cancel")
def complaint_cancel(request: Request, db: DbSession, user: ResidentUser, complaint_id: int):
    complaint = _load_complaint(db, complaint_id, user)
    try:
        svc.cancel(db, complaint, user)
        flash(request, f"Complaint #{complaint.id} cancelled.", "info")
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/complaints/{complaint.id}")

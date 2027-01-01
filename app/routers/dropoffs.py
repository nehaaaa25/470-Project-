"""Feature #7: Recycling Centre Drop-off Appointments (owner: Esha)

MVC files for this feature:
    Model      -> app/models/dropoff.py             DropOffSlot, DropOffAppointment
    Service    -> app/services/dropoff_service.py   rules (capacity, cancelling, check-in, who manages which centre)
    Controller -> this file                         URLs under /dropoffs
    View       -> app/templates/dropoffs/           HTML pages

Residents reserve a time to bring waste to a centre. Centre staff check them in at the centre they work at.
Managers and administrators can do the same for every centre, and assign staff to centres.
"""
from datetime import date, timedelta
from itertools import groupby
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, StaffUser, found, require_roles
from app.models import AppointmentStatus, CentreStaff, Role, User
from app.models.plan import WEEKDAY_LABELS
from app.services import dropoff_service as svc
from app.services import slot_windows
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/dropoffs",
    tags=["#7 Drop-off appointments"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.CENTRE_STAFF, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
Checkbox = Annotated[bool, Form()]
Days = Annotated[list[str], Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]
CentreUser = Annotated[User, Depends(require_roles(Role.CENTRE_STAFF, Role.MANAGER, Role.ADMINISTRATOR))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return date.today()


# ---------- Main page: book (residents) or check in (centre) ----------


def _book_page(request, db, user, *, centre: int | None, form=None, error=None, status_code=200):
    centres = svc.active_centres(db)
    by_id = {c.id: c for c in centres}
    chosen = by_id.get(centre) or by_id.get(svc.last_centre_id(db, user)) or (centres[0] if centres else None)
    slots = svc.bookable_slots(db, chosen) if chosen else []
    ctx = {
        "centres": centres, "centre": chosen, "error": error, "form": form or {"slot_id": "", "notes": ""},
        "days": [(day, list(group)) for day, group in groupby(slots, key=lambda s: s.slot_date)],
        "can_book": any(s.available_spots for s in slots), "book_ahead_days": svc.BOOK_AHEAD_DAYS,
    }
    return render(request, "dropoffs/book.html", ctx, status_code=status_code)


@router.get("")
def dropoffs_index(request: Request, db: DbSession, user: LoggedInUser, centre: int | None = None, day: str = ""):
    if user.role == Role.RESIDENT:
        return _book_page(request, db, user, centre=centre)
    centres = svc.managed_centres(db, user)
    chosen = centre if centre in {c.id for c in centres} else None
    shown = _parse_day(day)
    appointments = svc.appointments_on(db, shown, [chosen] if chosen else [c.id for c in centres])
    ctx = {
        "centres": centres, "centre": chosen, "day": shown, "appointments": appointments,
        "previous_day": shown - timedelta(days=1), "next_day": shown + timedelta(days=1),
        "expected": sum(a.status != AppointmentStatus.CANCELLED for a in appointments),
        "arrived": sum(a.status == AppointmentStatus.CHECKED_IN for a in appointments),
    }
    return render(request, "dropoffs/check_in.html", ctx)


# ---------- Resident ----------


@router.post("/book")
def book(request: Request, db: DbSession, user: ResidentUser, slot_id: Text = "", notes: Text = "",
         centre: int | None = None):
    try:
        appointment = svc.book(db, user, slot_id=slot_id, notes=notes)
    except ServiceError as e:
        return _book_page(request, db, user, centre=centre, form={"slot_id": slot_id, "notes": notes}, error=str(e),
                          status_code=400)
    slot = appointment.slot
    flash(request, f"Drop-off booked at {slot.centre.name} for {slot.slot_date:%a %d %b}, {slot.time_label}.")
    return _go("/dropoffs/my")


@router.get("/my")
def my_appointments(request: Request, db: DbSession, user: ResidentUser):
    appointments = svc.my_appointments(db, user)
    upcoming = [a for a in appointments if svc.is_upcoming(a)]
    ctx = {"upcoming": upcoming[::-1], "earlier": [a for a in appointments if a not in upcoming],
           "cancellable": {a.id for a in upcoming if svc.can_cancel(a)}}
    return render(request, "dropoffs/my_appointments.html", ctx)


@router.post("/{appointment_id}/cancel")
def cancel(request: Request, db: DbSession, user: ResidentUser, appointment_id: int):
    appointment = found(svc.get_appointment(db, appointment_id), "Appointment")
    if appointment.resident_id != user.id:
        raise HTTPException(status_code=403, detail="You can only cancel your own appointments.")
    try:
        svc.cancel(db, appointment)
        flash(request, "Appointment cancelled.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/dropoffs/my")


# ---------- Centre staff, managers and administrators ----------


@router.post("/{appointment_id}/check-in")
def check_in(request: Request, db: DbSession, user: CentreUser, appointment_id: int):
    appointment = found(svc.get_appointment(db, appointment_id), "Appointment")
    try:
        svc.check_in(db, appointment, user)
        flash(request, f"{appointment.resident.name} checked in at {appointment.checked_in_at:%H:%M}.")
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/dropoffs?day={appointment.slot.slot_date.isoformat()}")


def _slots_page(request, db, user, *, form=None, error=None, status_code=200):
    centres = svc.managed_centres(db, user)
    tomorrow = date.today() + timedelta(days=1)
    is_manager = user.role in (Role.MANAGER, Role.ADMINISTRATOR)
    ctx = {
        "centres": [c for c in centres if c.is_active], "all_centres": centres, "error": error,
        "slots": svc.list_slots(db, [c.id for c in centres]), "weekdays": WEEKDAY_LABELS,
        "staff": svc.list_staff(db) if is_manager else None, "max_capacity": slot_windows.MAX_CAPACITY,
        "form": form or {"centre_id": "", "first_date": tomorrow.isoformat(),
                         "last_date": (tomorrow + timedelta(days=6)).isoformat(), "days": list(WEEKDAY_LABELS),
                         "start_time": "10:00", "end_time": "12:00", "capacity": "8"},
        "min_date": date.today().isoformat(),
        "max_date": (date.today() + timedelta(days=slot_windows.OPEN_AHEAD_DAYS)).isoformat(),
    }
    return render(request, "dropoffs/slots.html", ctx, status_code=status_code)


@router.get("/slots")
def slots_page(request: Request, db: DbSession, user: CentreUser):
    return _slots_page(request, db, user)


@router.post("/slots")
def slots_open(
    request: Request, db: DbSession, user: CentreUser, centre_id: Text = "", first_date: Text = "",
    last_date: Text = "", days: Days = [], start_time: Text = "", end_time: Text = "", capacity: Text = "",
):
    form = {"centre_id": centre_id, "first_date": first_date, "last_date": last_date, "days": days,
            "start_time": start_time, "end_time": end_time, "capacity": capacity}
    try:
        opened, skipped = svc.open_slots(db, user, **form)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        return _slots_page(request, db, user, form=form, error=str(e), status_code=400)
    note = f" {skipped} day(s) skipped: already started, or a slot already covers that time." if skipped else ""
    flash(request, f"{opened} slot(s) opened.{note}")
    return _go("/dropoffs/slots")


def _managed_slot(db, slot_id: int, user: User):
    slot = found(svc.get_slot(db, slot_id), "Time slot")
    if not svc.can_manage(user, slot.centre_id):
        raise HTTPException(status_code=403, detail="You can only manage slots of your own centre.")
    return slot


@router.post("/slots/{slot_id}")
def slot_update(request: Request, db: DbSession, user: CentreUser, slot_id: int, capacity: Text = "",
                is_active: Checkbox = False):
    slot = _managed_slot(db, slot_id, user)
    try:
        svc.update_slot(db, slot, capacity=capacity, is_active=is_active)
        flash(request, "Time slot updated.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/dropoffs/slots")


@router.post("/slots/{slot_id}/delete")
def slot_delete(request: Request, db: DbSession, user: CentreUser, slot_id: int):
    slot = _managed_slot(db, slot_id, user)
    try:
        svc.delete_slot(db, slot)
        flash(request, "Time slot deleted.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/dropoffs/slots")


@router.post("/staff/{staff_id}")
def staff_assign(request: Request, db: DbSession, manager: StaffUser, staff_id: int, centre_id: Text = ""):
    staff = found(db.get(CentreStaff, staff_id), "Centre staff member")
    try:
        svc.assign_staff(db, staff, centre_id)
        flash(request, f"{staff.name} now works at {staff.centre.name}." if staff.centre
              else f"{staff.name} is no longer assigned to a centre.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/dropoffs/slots#staff")

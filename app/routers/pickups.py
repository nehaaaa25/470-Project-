"""Feature #6: Waste Pickup Booking (owner: Esha)

MVC files for this feature:
    Model      -> app/models/pickup.py             PickupSlot (PickupBooking is in plan.py, shared with #1)
    Service    -> app/services/pickup_service.py   rules (capacity, cut-off, moving and cancelling)
    Controller -> this file                        URLs under /pickups
    View       -> app/templates/pickups/           HTML pages

Residents book a time slot for their sorted waste and can move or cancel it before the cut-off.
Managers and administrators open the slots and see who booked them.
"""
from datetime import date, timedelta
from itertools import groupby
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, StaffUser, found, require_roles
from app.models import Role, User
from app.models.plan import WEEKDAY_LABELS
from app.services import pickup_service as svc
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/pickups",
    tags=["#6 Waste pickup booking"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
Checkbox = Annotated[bool, Form()]
Days = Annotated[list[str], Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _own_booking(db, booking_id: int, user: User):
    booking = found(svc.get_booking(db, booking_id), "Pickup")
    if booking.resident_id != user.id:
        raise HTTPException(status_code=403, detail="You can only manage your own pickups.")
    return booking


def _slots_page(request, db, user, *, zone: int | None, booking=None, form=None, error=None, status_code=200):
    """The list of open slots: for a new booking, or for moving `booking` to another slot."""
    zones = svc.active_zones(db)
    chosen = next((z for z in zones if z.id == zone), None) or svc.preferred_zone(db, user, zones)
    slots = svc.bookable_slots(db, chosen) if chosen else []
    ctx = {
        "zones": zones, "zone": chosen, "booking": booking, "error": error,
        "days": [(day, list(group)) for day, group in groupby(slots, key=lambda s: s.slot_date)],
        "can_book": any(s.available_spots and not (booking and s.id == booking.slot_id) for s in slots),
        "form": form or {"slot_id": "", "address": user.address, "notes": ""},
        "book_ahead_days": svc.BOOK_AHEAD_DAYS,
    }
    return render(request, "pickups/slots.html", ctx, status_code=status_code)


def _manage_page(request, db, *, zone: int | None = None, past: bool = False, form=None, error=None, status_code=200):
    tomorrow = date.today() + timedelta(days=1)
    ctx = {
        "zones": svc.active_zones(db), "zone": zone, "past": past, "error": error,
        "slots": svc.list_slots(db, zone_id=zone, past=past), "weekdays": WEEKDAY_LABELS,
        "form": form or {
            "zone_id": zone or "", "first_date": tomorrow.isoformat(),
            "last_date": (tomorrow + timedelta(days=6)).isoformat(), "days": list(WEEKDAY_LABELS),
            "start_time": "08:00", "end_time": "11:00", "capacity": "10", "cutoff_hours": svc.DEFAULT_CUTOFF_HOURS,
        },
        "min_date": date.today().isoformat(),
        "max_date": (date.today() + timedelta(days=svc.OPEN_AHEAD_DAYS)).isoformat(),
    }
    return render(request, "pickups/manage.html", ctx, status_code=status_code)


@router.get("")
def pickups_index(request: Request, db: DbSession, user: LoggedInUser, zone: int | None = None, past: bool = False):
    if user.role == Role.RESIDENT:
        return _slots_page(request, db, user, zone=zone)
    return _manage_page(request, db, zone=zone, past=past)


# ---------- Resident ----------


@router.post("/book")
def book(request: Request, db: DbSession, user: ResidentUser, slot_id: Text = "", address: Text = "",
         notes: Text = "", zone: int | None = None):
    try:
        booking = svc.book(db, user, slot_id=slot_id, address=address, notes=notes)
    except ServiceError as e:
        form = {"slot_id": slot_id, "address": address, "notes": notes}
        return _slots_page(request, db, user, zone=zone, form=form, error=str(e), status_code=400)
    flash(request, f"Pickup booked for {booking.scheduled_date:%a %d %b}, {booking.time_label}. "
                   f"You can move or cancel it until {booking.slot.cutoff_at:%a %d %b, %H:%M}.")
    return _go("/pickups/my")


@router.get("/my")
def my_bookings(request: Request, db: DbSession, user: ResidentUser):
    bookings = svc.list_bookings(db, user)
    upcoming = svc.upcoming_bookings(db, user)
    ids = {b.id for b in upcoming}
    ctx = {"upcoming": upcoming, "earlier": [b for b in bookings if b.id not in ids],
           "changeable": {b.id for b in upcoming if svc.can_change(b)}}
    return render(request, "pickups/my_bookings.html", ctx)


@router.get("/bookings/{booking_id}/reschedule")
def reschedule_page(request: Request, db: DbSession, user: ResidentUser, booking_id: int, zone: int | None = None):
    booking = _own_booking(db, booking_id, user)
    if not svc.can_change(booking):
        flash(request, "This pickup can no longer be changed.", "danger")
        return _go("/pickups/my")
    return _slots_page(request, db, user, zone=zone or booking.slot.zone_id, booking=booking)


@router.post("/bookings/{booking_id}/reschedule")
def reschedule(request: Request, db: DbSession, user: ResidentUser, booking_id: int, slot_id: Text = ""):
    booking = _own_booking(db, booking_id, user)
    try:
        svc.reschedule(db, booking, slot_id=slot_id)
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go(f"/pickups/bookings/{booking_id}/reschedule")
    flash(request, f"Pickup moved to {booking.scheduled_date:%a %d %b}, {booking.time_label}.")
    return _go("/pickups/my")


@router.post("/bookings/{booking_id}/cancel")
def cancel(request: Request, db: DbSession, user: ResidentUser, booking_id: int):
    booking = _own_booking(db, booking_id, user)
    try:
        svc.cancel(db, booking)
        flash(request, "Pickup cancelled. Its place is free for someone else.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/pickups/my")


# ---------- Manager / administrator ----------


@router.post("/slots")
def slots_open(
    request: Request, db: DbSession, staff: StaffUser, zone_id: Text = "", first_date: Text = "", last_date: Text = "",
    days: Days = [], start_time: Text = "", end_time: Text = "", capacity: Text = "", cutoff_hours: Text = "",
):
    form = {"zone_id": zone_id, "first_date": first_date, "last_date": last_date, "days": days,
            "start_time": start_time, "end_time": end_time, "capacity": capacity, "cutoff_hours": cutoff_hours}
    try:
        opened, skipped = svc.open_slots(db, **form)
    except ServiceError as e:
        return _manage_page(request, db, form=form, error=str(e), status_code=400)
    note = f" {skipped} day(s) skipped: past the cut-off, or a slot already covers that time." if skipped else ""
    flash(request, f"{opened} slot(s) opened.{note}")
    return _go(f"/pickups?zone={int(zone_id)}")


@router.get("/slots/{slot_id}")
def slot_page(request: Request, db: DbSession, staff: StaffUser, slot_id: int):
    slot = found(svc.get_slot(db, slot_id), "Time slot")
    return render(request, "pickups/slot.html", {
        "slot": slot, "max_cutoff": svc.MAX_CUTOFF_HOURS, "max_capacity": svc.MAX_CAPACITY,
        "form": {"capacity": slot.capacity, "cutoff_hours": slot.cutoff_hours, "is_active": slot.is_active},
    })


@router.post("/slots/{slot_id}")
def slot_update(request: Request, db: DbSession, staff: StaffUser, slot_id: int, capacity: Text = "",
                cutoff_hours: Text = "", is_active: Checkbox = False):
    slot = found(svc.get_slot(db, slot_id), "Time slot")
    try:
        svc.update_slot(db, slot, capacity=capacity, cutoff_hours=cutoff_hours, is_active=is_active)
        flash(request, "Time slot updated.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/pickups/slots/{slot_id}")


@router.post("/slots/{slot_id}/delete")
def slot_delete(request: Request, db: DbSession, staff: StaffUser, slot_id: int):
    slot = found(svc.get_slot(db, slot_id), "Time slot")
    try:
        svc.delete_slot(db, slot)
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go(f"/pickups/slots/{slot_id}")
    flash(request, "Time slot deleted.", "info")
    return _go("/pickups")

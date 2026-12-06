"""Feature #1: Waste Pickup Plans & Online Payment (owner: Neha)

MVC files for this feature:
    Model      -> app/models/plan.py, app/models/payment.py   PickupPlan, Subscription, PickupBooking, payments
    Service    -> app/services/plan_service.py               rules (grace period, pausing, schedule, fees)
                  app/services/payment_service.py            sandbox payments and receipts (shared with #2)
    Controller -> this file (URLs under /plans) and routers/payments.py (gateway pages, receipts)
    View       -> app/templates/plans/                        HTML pages

Residents choose a plan and pickup days, pay the monthly fee, and book and pay for extra pickups.
Managers and administrators see every subscription; administrators also manage the plans.
"""
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import AdminUser, DbSession, LoggedInUser, found, require_roles
from app.models import PlanFrequency, Role, SubscriptionStatus, User
from app.models.plan import WEEKDAY_LABELS
from app.services import payment_service, plan_service
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/plans",
    tags=["#1 Pickup plans"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
Checkbox = Annotated[bool, Form()]
Days = Annotated[list[str], Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _own_subscription(db, user):
    subscription = plan_service.current_subscription(db, user)
    if subscription is None:
        raise ServiceError("You do not have a plan yet.")
    return subscription


def _own_booking(db, booking_id: int, user):
    booking = found(plan_service.get_booking(db, booking_id), "Pickup")
    if booking.resident_id != user.id:
        raise HTTPException(status_code=403, detail="You can only manage your own pickups.")
    return booking


# ---------- Main page (different for residents and staff) ----------


@router.get("")
def plans_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    if user.role == Role.RESIDENT:
        plan_service.sync_resident(db, user)
        subscription = plan_service.current_subscription(db, user)
        ctx = {
            "subscription": subscription,
            "plans": plan_service.list_plans(db, active_only=True),
            "pickups": plan_service.upcoming_pickups(db, user),
            "can_pay": subscription is not None and plan_service.can_pay(subscription),
            "methods": payment_service.method_choices(),
            "weekdays": WEEKDAY_LABELS,
            "fees": {"extra": plan_service.one_off_fee("extra"), "special": plan_service.one_off_fee("special")},
            "booking_form": {"pickup_type": "extra", "address": user.address},
            "min_date": date.today() + timedelta(days=1),
            "max_date": date.today() + timedelta(days=plan_service.MAX_BOOKING_DAYS),
            "grace_days": plan_service.GRACE_PERIOD_DAYS,
        }
        return render(request, "plans/resident.html", ctx)

    paused_now = plan_service.sync_all(db)
    if paused_now:
        flash(request, f"{paused_now} subscription(s) were paused because they are unpaid after the grace period.",
              "warning")
    status = status if status in {s.value for s in SubscriptionStatus} else ""
    ctx = {"subscriptions": plan_service.list_subscriptions(db, status), "counts": plan_service.count_subscriptions(db),
           "status": status, "plans": plan_service.list_plans(db)}
    return render(request, "plans/staff.html", ctx)


# ---------- Resident: subscription ----------


@router.post("/subscribe")
def subscribe(request: Request, db: DbSession, user: ResidentUser, plan_id: Text = "", days: Days = []):
    try:
        plan_service.subscribe(db, user, plan_id=plan_id, days=days)
        flash(request, "Plan chosen. Pay the first month to start your pickups.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/plans")


@router.post("/change")
def change(request: Request, db: DbSession, user: ResidentUser, plan_id: Text = "", days: Days = []):
    try:
        plan_service.change_plan(db, _own_subscription(db, user), plan_id=plan_id, days=days)
        flash(request, "Plan updated. The new fee applies from your next payment.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/plans")


@router.post("/cancel")
def cancel(request: Request, db: DbSession, user: ResidentUser):
    try:
        plan_service.cancel_subscription(db, _own_subscription(db, user))
        flash(request, "Your plan is cancelled. Upcoming plan pickups were removed.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/plans")


@router.post("/pay")
def pay_fee(request: Request, db: DbSession, user: ResidentUser, method: Text = ""):
    try:
        url = plan_service.start_subscription_payment(db, _own_subscription(db, user), method,
                                                      payment_service.base_url_of(request))
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go("/plans")
    return _go(url)


# ---------- Resident: extra / special pickups ----------


@router.post("/pickups")
def book_pickup(
    request: Request, db: DbSession, user: ResidentUser, pickup_type: Text = "", scheduled_date: Text = "",
    address: Text = "", notes: Text = "",
):
    try:
        booking = plan_service.book_one_off(db, user, pickup_type=pickup_type, scheduled_date=scheduled_date,
                                            address=address, notes=notes)
        flash(request, f"{booking.type_label} booked for {booking.scheduled_date:%d %b %Y}. "
                       "Pay for it to confirm the booking.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/plans#pickups")


@router.post("/pickups/{booking_id}/pay")
def pay_pickup(request: Request, db: DbSession, user: ResidentUser, booking_id: int, method: Text = ""):
    booking = _own_booking(db, booking_id, user)
    try:
        url = plan_service.start_pickup_payment(db, booking, method, payment_service.base_url_of(request))
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go("/plans#pickups")
    return _go(url)


@router.post("/pickups/{booking_id}/cancel")
def cancel_pickup(request: Request, db: DbSession, user: ResidentUser, booking_id: int):
    booking = _own_booking(db, booking_id, user)
    try:
        plan_service.cancel_booking(db, booking)
        flash(request, "Pickup cancelled.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/plans#pickups")


# ---------- Administrator: plans ----------


def _plan_form(request, db, *, plan=None, form=None, error=None, status_code=200):
    ctx = {"plan": plan, "form": form or {"frequency": "weekly", "is_active": True}, "error": error,
           "frequency_options": [(f.value, f"{f.label} ({f.pickups_per_week} a week)") for f in PlanFrequency],
           "plans": plan_service.list_plans(db)}
    return render(request, "plans/manage.html", ctx, status_code=status_code)


@router.get("/manage")
def manage_page(request: Request, db: DbSession, admin: AdminUser):
    return _plan_form(request, db)


@router.post("/manage")
def plan_create(
    request: Request, db: DbSession, admin: AdminUser, name: Text = "", frequency: Text = "", monthly_fee: Text = "",
    description: Text = "", is_active: Checkbox = False,
):
    form = {"name": name, "frequency": frequency, "monthly_fee": monthly_fee, "description": description,
            "is_active": is_active}
    try:
        plan = plan_service.save_plan(db, None, **form)
    except ServiceError as e:
        return _plan_form(request, db, form=form, error=str(e), status_code=400)
    flash(request, f"Plan '{plan.name}' added.")
    return _go("/plans/manage")


@router.get("/manage/{plan_id}/edit")
def plan_edit_page(request: Request, db: DbSession, admin: AdminUser, plan_id: int):
    p = found(plan_service.get_plan(db, plan_id), "Plan")
    form = {"name": p.name, "frequency": p.frequency, "monthly_fee": f"{p.monthly_fee:.2f}",
            "description": p.description or "", "is_active": p.is_active}
    return _plan_form(request, db, plan=p, form=form)


@router.post("/manage/{plan_id}/edit")
def plan_edit(
    request: Request, db: DbSession, admin: AdminUser, plan_id: int, name: Text = "", frequency: Text = "",
    monthly_fee: Text = "", description: Text = "", is_active: Checkbox = False,
):
    plan = found(plan_service.get_plan(db, plan_id), "Plan")
    form = {"name": name, "frequency": frequency, "monthly_fee": monthly_fee, "description": description,
            "is_active": is_active}
    try:
        plan_service.save_plan(db, plan, **form)
    except ServiceError as e:
        return _plan_form(request, db, plan=plan, form=form, error=str(e), status_code=400)
    flash(request, "Plan updated. Existing subscribers pay the new fee from their next payment.")
    return _go("/plans/manage")


@router.post("/manage/{plan_id}/delete")
def plan_delete(request: Request, db: DbSession, admin: AdminUser, plan_id: int):
    plan = found(plan_service.get_plan(db, plan_id), "Plan")
    try:
        plan_service.delete_plan(db, plan)
        flash(request, "Plan deleted.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/plans/manage")

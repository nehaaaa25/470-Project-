"""Feature #1: Waste Pickup Plans & Online Payment (subscriptions, grace period, extra pickups)."""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.models import (
    PickupBooking,
    PickupPlan,
    Role,
    Subscription,
    SubscriptionPayment,
)
from app.models.plan import WEEKDAYS, add_months
from app.services import plan_service
from tests.conftest import login

TODAY = date.today()


def _plan(db, name="Weekly Basic", frequency="weekly", fee="300.00", active=True):
    plan = PickupPlan(name=name, frequency=frequency, pickups_per_week=2 if frequency == "twice_weekly" else 1,
                      monthly_fee=Decimal(fee), is_active=active)
    db.add(plan)
    db.commit()
    return plan


def _day(offset=0):
    return WEEKDAYS[(TODAY + timedelta(days=offset)).weekday()]


def _pay_on_test_gateway(client, form_url, outcome="pay", **data):
    """Start a payment from a feature page, then press a button on the built-in test gateway."""
    start = client.post(form_url, data={"method": "bkash", **data}, follow_redirects=False)
    assert start.status_code == 303, start.text[:300]
    gateway_url = start.headers["location"]
    assert "/payments/test-gateway/" in gateway_url, gateway_url
    page = client.get(gateway_url)
    assert "Test gateway" in page.text
    return client.post(gateway_url, data={"outcome": outcome})


def _subscription(db, resident, plan, *, status="active", next_due=TODAY, days=None):
    sub = Subscription(resident_id=resident.id, plan=plan, pickup_days=days or _day(1), start_date=TODAY - timedelta(days=40),
                       next_due_date=next_due, grace_period_days=7, status=status)
    db.add(sub)
    db.commit()
    return sub


def test_add_months_clamps_to_month_end():
    assert add_months(date(2027, 1, 31)) == date(2027, 2, 28)
    assert add_months(date(2028, 1, 31)) == date(2028, 2, 29)
    assert add_months(date(2026, 12, 15)) == date(2027, 1, 15)
    assert add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


def test_admin_manages_plans(client, db, make_user, as_role):
    as_role(Role.ADMINISTRATOR)
    data = {"name": "Weekly Basic", "frequency": "weekly", "monthly_fee": "300", "description": "", "is_active": "true"}
    assert "Monthly fee must be at least 10" in client.post("/plans/manage", data={**data, "monthly_fee": "5"}).text
    assert "valid frequency" in client.post("/plans/manage", data={**data, "frequency": "daily"}).text
    assert "added" in client.post("/plans/manage", data=data).text
    assert "already exists" in client.post("/plans/manage", data={**data, "name": "WEEKLY basic"}).text
    plan = db.scalar(select(PickupPlan))
    assert (plan.pickups_per_week, plan.monthly_fee) == (1, Decimal("300.00"))

    client.post(f"/plans/manage/{plan.id}/edit", data={**data, "frequency": "twice_weekly", "monthly_fee": "550.5"})
    db.expire_all()
    assert (plan.frequency, plan.pickups_per_week, plan.monthly_fee) == ("twice_weekly", 2, Decimal("550.50"))

    # A plan with subscribers cannot be deleted
    _subscription(db, make_user(Role.RESIDENT), plan, days=f"{_day(1)},{_day(2)}")
    assert "cannot be deleted" in client.post(f"/plans/manage/{plan.id}/delete").text

    as_role(Role.MANAGER)
    assert client.get("/plans/manage").status_code == 403
    assert client.get("/plans").status_code == 200  # managers see subscriptions
    as_role(Role.COLLECTOR)
    assert client.get("/plans").status_code == 403


def test_subscribe_pay_first_month_and_schedule(client, db, as_role):
    plan = _plan(db)
    _plan(db, "Old plan", active=False)
    resident = as_role(Role.RESIDENT)
    page = client.get("/plans").text
    assert "Weekly Basic" in page and "Old plan" not in page
    assert ">Not yet</div>" in client.get("/dashboard").text  # dashboard tile before any plan

    assert "needs 1 pickup day" in client.post("/plans/subscribe", data={"plan_id": plan.id, "days": ["sat", "sun"]}).text
    assert "needs 1 pickup day" in client.post("/plans/subscribe", data={"plan_id": plan.id, "days": ["funday"]}).text
    r = client.post("/plans/subscribe", data={"plan_id": plan.id, "days": [_day(2)]})
    assert "Pay the first month" in r.text
    sub = db.scalar(select(Subscription))
    assert (sub.status, sub.pickup_days, sub.resident_id) == ("pending", _day(2), resident.id)
    assert db.scalar(select(PickupBooking)) is None  # nothing scheduled before payment
    assert "already have a plan" in client.post("/plans/subscribe", data={"plan_id": plan.id, "days": [_day(2)]}).text

    r = _pay_on_test_gateway(client, "/plans/pay")
    assert "Payment successful" in r.text and "View receipt" in r.text
    db.expire_all()
    payment = db.scalar(select(SubscriptionPayment))
    assert (payment.status, payment.amount, payment.billing_month) == ("paid", Decimal("300.00"), TODAY)
    assert payment.receipt.receipt_no.startswith("EW-") and payment.receipt.amount == Decimal("300.00")
    assert (sub.status, sub.next_due_date) == ("active", add_months(TODAY))
    pickups = db.scalars(select(PickupBooking).order_by(PickupBooking.scheduled_date)).all()
    assert len(pickups) == 2  # one per week, 14 days ahead
    assert all(WEEKDAYS[p.scheduled_date.weekday()] == _day(2) and p.status == "scheduled" for p in pickups)
    assert pickups[0].address == "House 1, Road 2, Dhaka"

    receipt = client.get(f"/payments/receipts/{payment.receipt.receipt_no}")
    assert "PAID" in receipt.text and "৳300.00" in receipt.text and "Weekly Basic" in receipt.text
    # Paying again so early is not allowed (next month is not due for about 30 days)
    assert "not due until" in client.post("/plans/pay", data={"method": "bkash"}).text


def test_failed_and_cancelled_payments_change_nothing(client, db, make_user, as_role):
    plan = _plan(db)
    resident = as_role(Role.RESIDENT)
    client.post("/plans/subscribe", data={"plan_id": plan.id, "days": [_day(1)]})
    assert "did not go through" in _pay_on_test_gateway(client, "/plans/pay", outcome="fail").text
    assert "was cancelled" in _pay_on_test_gateway(client, "/plans/pay", outcome="cancel").text
    db.expire_all()
    assert db.scalar(select(Subscription)).status == "pending"
    assert [p.status for p in db.scalars(select(SubscriptionPayment).order_by(SubscriptionPayment.id))] == ["failed", "cancelled"]
    assert all(p.receipt is None for p in db.scalars(select(SubscriptionPayment)))

    # Someone else cannot open or press the resident's test checkout
    start = client.post("/plans/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    gateway_url = start.headers["location"]
    other = make_user(Role.RESIDENT)
    login(client, other.email)
    assert client.get(gateway_url).status_code == 403
    assert client.post(gateway_url, data={"outcome": "pay"}).status_code == 403
    login(client, resident.email)
    assert "Payment successful" in client.post(gateway_url, data={"outcome": "pay"}).text
    # A finished payment cannot be paid twice
    assert "already paid" in client.post(gateway_url, data={"outcome": "pay"}).text


def test_grace_period_then_pause_then_resume(client, db, as_role):
    plan = _plan(db)
    resident = as_role(Role.RESIDENT)
    # Due 3 days ago: inside the 7-day grace period, pickups keep running.
    sub = _subscription(db, resident, plan, next_due=TODAY - timedelta(days=3), days=_day(1))
    page = client.get("/plans").text
    assert "Payment overdue" in page
    db.expire_all()
    assert sub.status == "active"
    future = db.scalar(select(PickupBooking).where(PickupBooking.scheduled_date == TODAY + timedelta(days=1)))
    assert future.status == "scheduled"
    past = PickupBooking(resident_id=resident.id, subscription_id=sub.id, scheduled_date=TODAY - timedelta(days=1),
                         address="x", status="scheduled")
    db.add(past)
    db.commit()

    # Due 8 days ago: grace period over, the subscription and its upcoming pickups are paused automatically.
    sub.next_due_date = TODAY - timedelta(days=8)
    db.commit()
    page = client.get("/plans").text
    assert "Pickups paused" in page
    db.expire_all()
    assert sub.status == "paused" and future.status == "paused"
    assert past.status == "scheduled"  # history is not touched

    # Paying resumes it; the new month starts today (paused time is not charged).
    db.execute(PickupBooking.__table__.update().where(PickupBooking.id == past.id).values(status="paused"))
    db.commit()
    r = _pay_on_test_gateway(client, "/plans/pay")
    assert "Payment successful" in r.text
    db.expire_all()
    assert (sub.status, sub.next_due_date) == ("active", add_months(TODAY))
    assert db.scalar(select(SubscriptionPayment)).billing_month == TODAY
    assert future.status == "scheduled" and past.status == "skipped"


def test_paying_while_active_continues_from_due_date(client, db, as_role):
    plan = _plan(db)
    resident = as_role(Role.RESIDENT)
    due = TODAY + timedelta(days=5)  # within the 7 days you may pay ahead
    sub = _subscription(db, resident, plan, next_due=due)
    _pay_on_test_gateway(client, "/plans/pay")
    db.expire_all()
    assert db.scalar(select(SubscriptionPayment)).billing_month == due
    assert sub.next_due_date == add_months(due)

    sub.next_due_date = TODAY + timedelta(days=20)
    db.commit()
    assert "not due until" in client.post("/plans/pay", data={"method": "bkash"}).text


def test_change_and_cancel_plan(client, db, as_role):
    weekly = _plan(db)
    twice = _plan(db, "Twice Weekly", "twice_weekly", "550.00")
    resident = as_role(Role.RESIDENT)
    sub = _subscription(db, resident, weekly, next_due=TODAY + timedelta(days=20), days=_day(1))
    client.get("/plans")  # schedules the plan pickups

    assert "needs 2 pickup different days" in client.post("/plans/change", data={"plan_id": twice.id, "days": [_day(3)]}).text
    r = client.post("/plans/change", data={"plan_id": twice.id, "days": [_day(3), _day(5)]})
    assert "new fee applies" in r.text
    db.expire_all()
    assert sub.plan_id == twice.id
    days = {WEEKDAYS[b.scheduled_date.weekday()] for b in db.scalars(select(PickupBooking))}
    assert days == {_day(3), _day(5)}

    r = client.post("/plans/cancel")
    assert "cancelled" in r.text
    db.expire_all()
    assert sub.status == "cancelled" and sub.cancelled_at is not None
    assert {b.status for b in db.scalars(select(PickupBooking))} == {"cancelled"}
    assert "Choose a plan" in client.get("/plans").text  # can subscribe again


def test_payment_finished_after_cancelling_is_kept_for_refund(client, db, as_role):
    plan = _plan(db)
    as_role(Role.RESIDENT)
    client.post("/plans/subscribe", data={"plan_id": plan.id, "days": [_day(1)]})
    gateway_url = client.post("/plans/pay", data={"method": "bkash"}, follow_redirects=False).headers["location"]
    client.post("/plans/cancel")
    r = client.post(gateway_url, data={"outcome": "pay"})
    assert "staff will refund it" in r.text
    db.expire_all()
    payment = db.scalar(select(SubscriptionPayment))
    assert payment.status == "refund_due" and payment.receipt is not None
    assert db.scalar(select(Subscription)).status == "cancelled"


def test_extra_pickup_booked_and_paid(client, db, as_role):
    as_role(Role.RESIDENT)  # no plan needed for one-off pickups
    data = {"pickup_type": "special", "scheduled_date": (TODAY + timedelta(days=3)).isoformat(),
            "address": "House 1, Dhaka", "notes": "Moving out: 10 bags"}
    assert "at least one day ahead" in client.post("/plans/pickups", data={**data, "scheduled_date": TODAY.isoformat()}).text
    assert "at most 60 days" in client.post("/plans/pickups", data={**data, "scheduled_date": (TODAY + timedelta(days=61)).isoformat()}).text
    assert "valid pickup type" in client.post("/plans/pickups", data={**data, "pickup_type": "regular"}).text
    r = client.post("/plans/pickups", data=data)
    assert "Special pickup booked" in r.text and "Pay ৳400.00" in r.text
    booking = db.scalar(select(PickupBooking))
    assert booking.status == "awaiting_payment" and booking.subscription_id is None

    r = _pay_on_test_gateway(client, f"/plans/pickups/{booking.id}/pay")
    assert "Payment successful" in r.text
    db.expire_all()
    assert booking.status == "scheduled"
    assert booking.paid_payment.amount == Decimal("400.00") and booking.paid_payment.pickup_type == "special"
    assert "does not need a payment" in client.post(f"/plans/pickups/{booking.id}/pay", data={"method": "bkash"}).text
    assert "Only unpaid" in client.post(f"/plans/pickups/{booking.id}/cancel").text


def test_unpaid_extra_pickup_cancel_and_expiry(client, db, make_user, as_role):
    resident = as_role(Role.RESIDENT)
    client.post("/plans/pickups", data={"pickup_type": "extra", "scheduled_date": (TODAY + timedelta(days=2)).isoformat(),
                                        "address": "House 1", "notes": ""})
    booking = db.scalar(select(PickupBooking))

    other = make_user(Role.RESIDENT)
    login(client, other.email)
    assert client.post(f"/plans/pickups/{booking.id}/cancel").status_code == 403
    assert client.post(f"/plans/pickups/{booking.id}/pay", data={"method": "bkash"}).status_code == 403

    login(client, resident.email)
    assert "Pickup cancelled" in client.post(f"/plans/pickups/{booking.id}/cancel").text
    db.expire_all()
    assert booking.status == "cancelled"

    # An unpaid booking whose date has passed is cancelled automatically
    old = PickupBooking(resident_id=resident.id, pickup_type="extra", scheduled_date=TODAY, address="x",
                        status="awaiting_payment")
    db.add(old)
    db.commit()
    client.get("/plans")
    db.expire_all()
    assert old.status == "cancelled"


def test_staff_view_and_daily_check(client, db, make_user, as_role):
    plan = _plan(db)
    overdue = _subscription(db, make_user(Role.RESIDENT, name="Late Payer"), plan, next_due=TODAY - timedelta(days=9))
    _subscription(db, make_user(Role.RESIDENT, name="Good Payer"), plan, next_due=TODAY + timedelta(days=9))

    assert plan_service.sync_all(db, TODAY) == 1
    assert plan_service.sync_all(db, TODAY) == 0  # already paused
    db.expire_all()
    assert overdue.status == "paused"

    as_role(Role.MANAGER)
    page = client.get("/plans?status=paused").text
    assert "Late Payer" in page and "Good Payer" not in page
    assert "Paused (unpaid) plans" in client.get("/dashboard").text

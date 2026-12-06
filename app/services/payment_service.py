"""Business rules for online payments (#1 pickup plans, #2 marketplace), owner: Neha

Flow (Post/Redirect/Get, like the rest of the app):
  1. A feature creates a Payment (SubscriptionPayment / PickupPayment / MarketplacePayment) and calls
     initiate_sandbox_payment(), which asks the gateway for a checkout page and returns its address.
  2. The payer pays (or gives up) on the gateway's page.
  3. The gateway sends the browser back to one of our return URLs. We confirm the result with the
     gateway server-to-server (never trusting the browser), then complete() the payment:
     it is marked paid, a Receipt is generated and the thing that was paid for is updated.

Rules:
- Amount must be between 10 and 500,000 taka (SSLCommerz's limits; used for every method).
- Only the payer can open the test gateway page; only a pending payment can be paid.
- A confirmed payment is never lost: if the thing it pays for was already paid or cancelled
  (e.g. two browser tabs), the payment is kept as `refund_due` for staff to refund.
"""
import secrets
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    BookingStatus,
    ListingStatus,
    MarketPickupStatus,
    MarketplaceListing,
    MarketplacePayment,
    MarketplacePickup,
    Payment,
    PaymentMethod,
    PaymentStatus,
    PickupPayment,
    PurchaseOffer,
    Receipt,
    Role,
    SubscriptionPayment,
    User,
)
from app.services import validation as v
from app.services.payment_gateways import ReturnUrls, gateway_for, uses_test_gateway
from app.services.validation import ServiceError

MIN_AMOUNT = Decimal("10.00")
MAX_AMOUNT = Decimal("500000.00")
STAFF_ROLES = (Role.MANAGER.value, Role.ADMINISTRATOR.value)


def method_choices() -> list[tuple[str, str]]:
    """(value, label) pairs for the payment method buttons, noting which ones use the test gateway."""
    return [(m.value, m.label + (" (test gateway)" if uses_test_gateway(m) else " sandbox")) for m in PaymentMethod]


def new_transaction_id() -> str:
    return "EW" + secrets.token_hex(10).upper()  # 22 characters; SSLCommerz allows 30


def base_url_of(request) -> str:
    return (settings.public_base_url or str(request.base_url)).rstrip("/")


# ---------- Start a payment ----------


def initiate_sandbox_payment(db: Session, payment: Payment, method: str, base_url: str) -> str:
    """Save the payment as pending and return the gateway checkout address to redirect the payer to."""
    payment.method = v.choice(method, "Payment method", list(PaymentMethod))
    amount = Decimal(payment.amount).quantize(Decimal("0.01"))
    if not MIN_AMOUNT <= amount <= MAX_AMOUNT:
        raise ServiceError(f"Online payments must be between ৳{MIN_AMOUNT:,.2f} and ৳{MAX_AMOUNT:,.2f}.")
    payment.amount = amount
    payment.transaction_id = new_transaction_id()
    payment.status = PaymentStatus.PENDING.value
    db.add(payment)
    db.flush()

    urls = ReturnUrls(
        success=f"{base_url}/payments/return/{payment.method}/success",
        fail=f"{base_url}/payments/return/{payment.method}/fail",
        cancel=f"{base_url}/payments/return/{payment.method}/cancel",
    )
    try:
        checkout = gateway_for(payment.method).start(payment, urls, base_url)
    except ServiceError:
        payment.status = PaymentStatus.FAILED.value
        db.commit()
        raise
    payment.gateway_session = checkout.session
    db.commit()
    return checkout.redirect_url


# ---------- Finish a payment ----------


def complete(db: Session, payment: Payment, gateway_ref: str | None) -> None:
    """The gateway confirmed the money. Mark it paid, issue the receipt and update what was paid for."""
    if payment.verify_payment():
        return  # already handled (e.g. the gateway called us twice)
    duplicate = not _apply(payment)
    payment.mark_paid(gateway_ref, duplicate=duplicate)
    db.commit()


def _apply(payment: Payment) -> bool:
    """Update the thing that was paid for. Returns False if it no longer needs this money."""
    if isinstance(payment, SubscriptionPayment):
        from app.services import plan_service  # imported here: plan_service imports this module
        return plan_service.apply_payment(payment, date.today())

    if isinstance(payment, PickupPayment):
        booking = payment.booking
        if booking.paid_payment is not None or booking.status != BookingStatus.AWAITING_PAYMENT:
            return False
        booking.status = BookingStatus.SCHEDULED.value
        return True

    if isinstance(payment, MarketplacePayment):
        pickup = payment.pickup
        if pickup.paid_payment is not None or pickup.status != MarketPickupStatus.WEIGHT_CONFIRMED:
            return False
        pickup.status = MarketPickupStatus.PAID.value
        pickup.offer.listing.status = ListingStatus.SOLD.value
        if pickup.offer.chat:
            pickup.offer.chat.close()
        return True
    raise TypeError(f"Unknown payment kind {type(payment).__name__}")


def fail(db: Session, payment: Payment, status: PaymentStatus = PaymentStatus.FAILED) -> None:
    payment.mark_unsuccessful(status)
    db.commit()


def finish_test_payment(db: Session, payment: Payment, user: User, outcome: str) -> None:
    """The payer pressed Pay / Fail / Cancel on the built-in test gateway page."""
    check_test_payable(payment, user)
    if outcome == "pay":
        complete(db, payment, "TEST-" + secrets.token_hex(5).upper())
    elif outcome == "fail":
        fail(db, payment, PaymentStatus.FAILED)
    else:
        fail(db, payment, PaymentStatus.CANCELLED)


def check_test_payable(payment: Payment, user: User) -> None:
    if not uses_test_gateway(payment.method):
        raise ServiceError("This payment uses the real sandbox gateway, not the test gateway.")
    if payment.payer_id != user.id:
        raise ServiceError("Only the payer can complete this payment.")
    if not payment.is_pending:
        raise ServiceError(f"This payment is already {payment.status.replace('_', ' ')}.")


def handle_sslcommerz_return(db: Session, outcome: str, tran_id: str, val_id: str) -> Payment | None:
    """SSLCommerz sent the browser back. Success is only believed after the validation API agrees."""
    from app.services.payment_gateways import SSLCommerzGateway

    payment = get_by_transaction(db, tran_id)
    if payment is None or payment.method != PaymentMethod.SSLCOMMERZ or uses_test_gateway(payment.method):
        return None
    if outcome == "success" and val_id:
        result = SSLCommerzGateway().validate(payment, val_id)
        if result.ok:
            complete(db, payment, result.gateway_ref)
            return payment
    fail(db, payment, PaymentStatus.CANCELLED if outcome == "cancel" else PaymentStatus.FAILED)
    return payment


def handle_bkash_return(db: Session, payment_id: str, status: str) -> Payment | None:
    """bKash sent the browser back with ?paymentID=..&status=success|failure|cancel."""
    from app.services.payment_gateways import BkashGateway

    if not payment_id:
        return None
    payment = db.scalar(select(Payment).where(Payment.gateway_session == payment_id))
    if payment is None or payment.method != PaymentMethod.BKASH or uses_test_gateway(payment.method):
        return None
    if status == "success":
        if payment.verify_payment():
            return payment
        result = BkashGateway().execute(payment)
        if result.ok:
            complete(db, payment, result.gateway_ref)
            return payment
    fail(db, payment, PaymentStatus.CANCELLED if status == "cancel" else PaymentStatus.FAILED)
    return payment


# ---------- Looking up payments and receipts ----------


def get_payment(db: Session, payment_id: int) -> Payment | None:
    return db.get(Payment, payment_id)


def get_by_transaction(db: Session, tran_id: str) -> Payment | None:
    if not tran_id:
        return None
    return db.scalar(select(Payment).where(Payment.transaction_id == tran_id))


def get_receipt(db: Session, receipt_no: str) -> Receipt | None:
    return db.scalar(select(Receipt).where(Receipt.receipt_no == receipt_no))


def is_staff(user: User) -> bool:
    return user.role in STAFF_ROLES


def payee_id(payment: Payment) -> int | None:
    """Who receives the money: the seller for marketplace payments, EcoWaste otherwise (None)."""
    if isinstance(payment, MarketplacePayment):
        return payment.pickup.offer.listing.seller_id
    return None


def can_view(user: User, payment: Payment) -> bool:
    return is_staff(user) or payment.payer_id == user.id or payee_id(payment) == user.id


def list_payments(db: Session, user: User | None = None, status: str = "") -> list[Payment]:
    """Payments the user made or received (all payments when user is None, for staff)."""
    stmt = select(Payment).order_by(Payment.id.desc())
    if status:
        stmt = stmt.where(Payment.status == status)
    if user is not None:
        sold_by_user = (
            select(MarketplacePayment.id)
            .join(MarketplacePickup, MarketplacePayment.pickup_id == MarketplacePickup.id)
            .join(PurchaseOffer, MarketplacePickup.offer_id == PurchaseOffer.id)
            .join(MarketplaceListing, PurchaseOffer.listing_id == MarketplaceListing.id)
            .where(MarketplaceListing.seller_id == user.id)
        )
        stmt = stmt.where(or_(Payment.payer_id == user.id, Payment.id.in_(sold_by_user)))
    return list(db.scalars(stmt))

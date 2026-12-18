"""Payments for #1 (monthly fees, extra pickups) and #2 (marketplace), owner: Neha

Class diagram:
    Payment {abstract} <|-- SubscriptionPayment, PickupPayment, MarketplacePayment
    Payment 1 ◆---- 0..1 Receipt

Payment is abstract like User: shared columns live in `payments`, each kind adds its own table
(joined-table inheritance). One row = one attempt to pay through the sandbox gateway.

Status flow:   pending --gateway confirms--> paid  (a Receipt is generated)
               pending --failed / cancelled at the gateway--> failed / cancelled
               paid twice for the same pickup or deal (e.g. two browser tabs) --> refund_due
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Date, DateTime, Double, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.user import User

Money = Numeric(10, 2)


class PaymentMethod(StrEnum):
    BKASH = "bkash"
    SSLCOMMERZ = "sslcommerz"

    @property
    def label(self) -> str:
        return {"bkash": "bKash", "sslcommerz": "SSLCommerz"}[self.value]


class PaymentStatus(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REFUND_DUE = "refund_due"  # money taken twice for the same thing; staff must refund it


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), index=True)
    payer_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(Money)
    method: Mapped[str] = mapped_column(String(20))  # a PaymentMethod value
    transaction_id: Mapped[str] = mapped_column(String(40), unique=True)  # our id, sent to the gateway
    gateway_session: Mapped[str | None] = mapped_column(String(120))  # SSLCommerz sessionkey / bKash paymentId
    gateway_ref: Mapped[str | None] = mapped_column(String(120))  # bank_tran_id / bKash trxId once paid
    status: Mapped[str] = mapped_column(String(20), default=PaymentStatus.PENDING.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    paid_at: Mapped[datetime | None] = mapped_column(DateTime)

    payer: Mapped[User] = relationship()
    receipt: Mapped["Receipt | None"] = relationship(
        back_populates="payment", cascade="all, delete-orphan", uselist=False
    )

    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_abstract": True}

    @property
    def method_label(self) -> str:
        return PaymentMethod(self.method).label

    @property
    def is_paid(self) -> bool:
        return self.status == PaymentStatus.PAID

    @property
    def is_pending(self) -> bool:
        return self.status == PaymentStatus.PENDING

    @property
    def description(self) -> str:  # each kind says what was paid for
        raise NotImplementedError

    @property
    def back_url(self) -> str:  # where the payer continues after paying
        raise NotImplementedError

    def verify_payment(self) -> bool:
        """True once the gateway has confirmed the money (the services call the gateway first)."""
        return self.status in (PaymentStatus.PAID, PaymentStatus.REFUND_DUE)

    def mark_paid(self, gateway_ref: str | None, *, duplicate: bool = False) -> None:
        self.status = (PaymentStatus.REFUND_DUE if duplicate else PaymentStatus.PAID).value
        self.gateway_ref = gateway_ref
        self.paid_at = datetime.now()
        self.generate_receipt()

    def mark_unsuccessful(self, status: PaymentStatus) -> None:
        if self.is_pending:
            self.status = status.value

    def generate_receipt(self) -> "Receipt":
        if self.receipt is None:
            self.receipt = Receipt(amount=self.amount, issued_at=datetime.now(),
                                   receipt_no=Receipt.number_for(self))
        return self.receipt


class SubscriptionPayment(Payment):
    __tablename__ = "subscription_payments"

    id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id", ondelete="CASCADE"), index=True)
    # First day of the one-month billing period this payment covers (set when the payment succeeds).
    billing_month: Mapped[date | None] = mapped_column(Date)

    subscription: Mapped["Subscription"] = relationship(back_populates="payments")  # noqa: F821

    __mapper_args__ = {"polymorphic_identity": "subscription"}

    @property
    def description(self) -> str:
        text = f"Monthly fee: {self.subscription.plan.name}"
        if self.billing_month:
            text += f" ({self.period_label})"
        return text

    @property
    def period_label(self) -> str:
        from app.models.plan import add_months
        end = add_months(self.billing_month) - timedelta(days=1)
        return f"{self.billing_month:%d %b %Y} to {end:%d %b %Y}"

    @property
    def back_url(self) -> str:
        return "/plans"


class PickupPayment(Payment):
    __tablename__ = "pickup_payments"

    id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("pickup_bookings.id", ondelete="CASCADE"), index=True)
    pickup_type: Mapped[str] = mapped_column(String(20))

    booking: Mapped["PickupBooking"] = relationship(back_populates="payments")  # noqa: F821

    __mapper_args__ = {"polymorphic_identity": "pickup"}

    @property
    def description(self) -> str:
        from app.models.plan import PickupType
        return f"{PickupType(self.pickup_type).label} on {self.booking.scheduled_date:%d %b %Y}"

    @property
    def back_url(self) -> str:
        return "/plans"


class MarketplacePayment(Payment):
    __tablename__ = "marketplace_payments"

    id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), primary_key=True)
    pickup_id: Mapped[int] = mapped_column(ForeignKey("marketplace_pickups.id", ondelete="CASCADE"), index=True)
    billed_weight_kg: Mapped[float] = mapped_column(Double)

    pickup: Mapped["MarketplacePickup"] = relationship(back_populates="payments")  # noqa: F821

    __mapper_args__ = {"polymorphic_identity": "marketplace"}

    @property
    def description(self) -> str:
        listing = self.pickup.offer.listing
        return f"Marketplace: {self.billed_weight_kg:g} kg of {listing.category.name} ({listing.title})"

    @property
    def back_url(self) -> str:
        return f"/marketplace/offers/{self.pickup.offer_id}"


class Receipt(Base):
    __tablename__ = "receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), unique=True)
    receipt_no: Mapped[str] = mapped_column(String(30), unique=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime)
    amount: Mapped[Decimal] = mapped_column(Money)

    payment: Mapped[Payment] = relationship(back_populates="receipt")

    @staticmethod
    def number_for(payment: Payment) -> str:
        # The payment id is unique, so the receipt number is too. Needs payment.id, i.e. a flushed payment.
        return f"EW-{datetime.now():%Y}-{payment.id:06d}"

    def download(self) -> str:
        """File name used when the receipt is downloaded."""
        return f"{self.receipt_no}.html"

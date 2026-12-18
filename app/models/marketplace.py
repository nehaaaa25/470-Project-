"""Feature #2: Recyclables Marketplace (owner: Neha)

Class diagram:
    Resident 1 ---- * MarketplaceListing * ---- 1 MaterialCategory
    MarketplaceListing 1 ◆---- * PurchaseOffer * ---- 1 Recycler
    PurchaseOffer 1 ---- 0..1 MarketplacePickup 1 ---- 0..1 MarketplacePayment (see payment.py)
    PurchaseOffer 1 ---- 0..1 NegotiationChat (see chat.py)

Listing:  open --seller accepts an offer--> reserved --recycler pays--> sold
          open --seller closes it--> closed            reserved --deal cancelled--> open
Offer:    pending --> accepted / rejected / withdrawn;  accepted --deal cancelled--> cancelled
Pickup:   scheduled --recycler records the weight--> weight_recorded
          weight_recorded --seller confirms that weight--> weight_confirmed --recycler pays--> paid
          weight_recorded --seller disputes it--> scheduled (weigh again)
"""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from sqlalchemy import DateTime, Double, ForeignKey, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.material import MaterialCategory
from app.models.user import Recycler, Resident

Money = Numeric(10, 2)
CENT = Decimal("0.01")


class ListingStatus(StrEnum):
    OPEN = "open"
    RESERVED = "reserved"  # an offer was accepted; pickup and payment in progress
    SOLD = "sold"
    CLOSED = "closed"  # withdrawn by the seller or an administrator


class OfferStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    CANCELLED = "cancelled"  # accepted, then the deal was called off before payment


class MarketPickupStatus(StrEnum):
    SCHEDULED = "scheduled"
    WEIGHT_RECORDED = "weight_recorded"
    WEIGHT_CONFIRMED = "weight_confirmed"
    PAID = "paid"
    CANCELLED = "cancelled"


class MarketplaceListing(Base):
    __tablename__ = "marketplace_listings"

    id: Mapped[int] = mapped_column(primary_key=True)
    seller_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("material_categories.id", ondelete="RESTRICT"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    quantity_kg: Mapped[float] = mapped_column(Double)
    asking_price: Mapped[Decimal] = mapped_column(Money)  # taka per kg, so it compares directly with offers
    pickup_address: Mapped[str] = mapped_column(String(255))
    photo_path: Mapped[str | None] = mapped_column(String(255))  # file name inside uploads/marketplace/
    status: Mapped[str] = mapped_column(String(20), default=ListingStatus.OPEN.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime)

    seller: Mapped[Resident] = relationship()
    category: Mapped[MaterialCategory] = relationship()
    # Composition: offers belong to the listing.
    offers: Mapped[list["PurchaseOffer"]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", order_by="PurchaseOffer.id"
    )

    @property
    def is_open(self) -> bool:
        return self.status == ListingStatus.OPEN

    @property
    def asking_total(self) -> Decimal:
        return (self.asking_price * Decimal(str(self.quantity_kg))).quantize(CENT, ROUND_HALF_UP)

    @property
    def accepted_offer(self) -> "PurchaseOffer | None":
        return next((o for o in self.offers if o.status == OfferStatus.ACCEPTED), None)

    @property
    def pending_offers(self) -> list["PurchaseOffer"]:
        return [o for o in self.offers if o.status == OfferStatus.PENDING]

    def accept_offer(self, offer: "PurchaseOffer") -> None:
        """Accept one offer; every other pending offer is turned down (their chats close)."""
        offer.accept()
        for other in self.offers:
            if other is not offer and other.status == OfferStatus.PENDING:
                other.reject()
        self.status = ListingStatus.RESERVED.value

    def close(self) -> None:
        self.status = ListingStatus.CLOSED.value
        self.closed_at = datetime.now()
        for offer in self.offers:
            if offer.status == OfferStatus.PENDING:
                offer.reject()

    def __repr__(self) -> str:
        return f"<MarketplaceListing {self.title!r} {self.status}>"


class PurchaseOffer(Base):
    __tablename__ = "purchase_offers"

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("marketplace_listings.id", ondelete="CASCADE"), index=True)
    recycler_id: Mapped[int] = mapped_column(ForeignKey("recyclers.id", ondelete="CASCADE"), index=True)
    offered_price_per_kg: Mapped[Decimal] = mapped_column(Money)
    message: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default=OfferStatus.PENDING.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)

    listing: Mapped[MarketplaceListing] = relationship(back_populates="offers")
    recycler: Mapped[Recycler] = relationship()
    pickup: Mapped["MarketplacePickup | None"] = relationship(
        back_populates="offer", cascade="all, delete-orphan", uselist=False
    )
    chat: Mapped["NegotiationChat | None"] = relationship(  # noqa: F821 (chat.py)
        back_populates="offer", cascade="all, delete-orphan", uselist=False
    )

    @property
    def is_pending(self) -> bool:
        return self.status == OfferStatus.PENDING

    @property
    def estimated_total(self) -> Decimal:
        return (self.offered_price_per_kg * Decimal(str(self.listing.quantity_kg))).quantize(CENT, ROUND_HALF_UP)

    def is_party(self, user) -> bool:
        """The two people in this negotiation: the seller and this recycler."""
        return user is not None and user.id in (self.listing.seller_id, self.recycler_id)

    def accept(self) -> None:
        self._decide(OfferStatus.ACCEPTED)

    def reject(self) -> None:
        self._decide(OfferStatus.REJECTED)
        if self.chat:
            self.chat.close()

    def withdraw(self) -> None:
        self._decide(OfferStatus.WITHDRAWN)
        if self.chat:
            self.chat.close()

    def _decide(self, status: OfferStatus) -> None:
        self.status = status.value
        self.decided_at = datetime.now()


class MarketplacePickup(Base):
    __tablename__ = "marketplace_pickups"

    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("purchase_offers.id", ondelete="CASCADE"), unique=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime)
    confirmed_weight_kg: Mapped[float | None] = mapped_column(Double)
    final_amount: Mapped[Decimal | None] = mapped_column(Money)
    status: Mapped[str] = mapped_column(String(20), default=MarketPickupStatus.SCHEDULED.value, index=True)
    weight_recorded_at: Mapped[datetime | None] = mapped_column(DateTime)
    weight_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)

    offer: Mapped[PurchaseOffer] = relationship(back_populates="pickup")
    payments: Mapped[list["MarketplacePayment"]] = relationship(  # noqa: F821 (payment.py)
        back_populates="pickup", order_by="MarketplacePayment.id"
    )

    @property
    def paid_payment(self):
        """The one successful payment (MarketplacePickup 1 -- 0..1 MarketplacePayment)."""
        return next((p for p in self.payments if p.is_paid), None)

    def record_weight(self, kg: float) -> None:
        """Recycler: the weight measured at collection. The seller still has to confirm it."""
        self.confirmed_weight_kg = kg
        self.final_amount = None
        self.status = MarketPickupStatus.WEIGHT_RECORDED.value
        self.weight_recorded_at = datetime.now()

    def confirm_weight(self, kg: float) -> None:
        """Seller: agrees with the recorded weight `kg`. The amount to pay is fixed from here on."""
        self.confirmed_weight_kg = kg
        self.final_amount = (self.offer.offered_price_per_kg * Decimal(str(kg))).quantize(CENT, ROUND_HALF_UP)
        self.status = MarketPickupStatus.WEIGHT_CONFIRMED.value
        self.weight_confirmed_at = datetime.now()

    def dispute_weight(self) -> None:
        self.confirmed_weight_kg = None
        self.final_amount = None
        self.status = MarketPickupStatus.SCHEDULED.value
        self.weight_recorded_at = None

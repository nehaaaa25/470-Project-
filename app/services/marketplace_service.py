"""Business rules for #2 Recyclables Marketplace (owner: Neha)

Rules:
- Residents (households, shops, offices) list bulk recyclables: a recyclable material, quantity in kg,
  asking price per kg, pickup address and an optional photo. They see only their own listings.
- Registered recyclers browse open listings and make one offer each (making it again updates the price).
- Each offer has its own negotiation chat between the seller and that recycler (see chat_service).
- The seller accepts one pending offer; the other pending offers are turned down and the listing is reserved.
- The recycler schedules the pickup (a future time, within 60 days; can be moved until the weight is recorded).
- At collection the recycler records the weight; the seller confirms that exact weight (or disputes it).
- The amount = confirmed weight x offered price per kg. The recycler then pays online (sandbox);
  once paid the listing is sold and the chat closes.
- Until payment either side can call the deal off: the listing opens again for new offers.
- Sellers close their own open listings; administrators can close any listing (moderation).
"""
import secrets
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import UploadFile
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.config import UPLOAD_DIR
from app.models import (
    ListingStatus,
    MarketPickupStatus,
    MarketplaceListing,
    MarketplacePayment,
    MarketplacePickup,
    MaterialCategory,
    NegotiationChat,
    OfferStatus,
    PurchaseOffer,
    Recycler,
    Resident,
    Role,
    User,
)
from app.services import payment_service
from app.services import validation as v
from app.services.images import read_image
from app.services.validation import ServiceError

PHOTO_DIR = UPLOAD_DIR / "marketplace"
MAX_KG = 100_000
MAX_PRICE_PER_KG = 10_000
MAX_SCHEDULE_DAYS = 60


def _money(value: str, label: str) -> Decimal:
    number = v.number(value, label, min_value=0, exclusive_min=True, max_value=MAX_PRICE_PER_KG)
    amount = Decimal(str(number)).quantize(Decimal("0.01"))
    if amount <= 0:
        raise ServiceError(f"{label} must be at least ৳0.01.")
    return amount


def _kg(value: str, label: str) -> float:
    return round(v.number(value, label, min_value=0, exclusive_min=True, max_value=MAX_KG), 2)


def is_admin(user: User | None) -> bool:
    return user is not None and user.role == Role.ADMINISTRATOR


def can_view_listing(user: User, listing: MarketplaceListing) -> bool:
    """Seller and admins always; recyclers when it is open or they made an offer on it."""
    if is_admin(user) or listing.seller_id == user.id:
        return True
    if user.role == Role.RECYCLER:
        return listing.is_open or any(o.recycler_id == user.id for o in listing.offers)
    return False


# ---------- Listings ----------


def recyclable_categories(db: Session) -> list[MaterialCategory]:
    return list(db.scalars(select(MaterialCategory).where(MaterialCategory.is_recyclable.is_(True))
                           .order_by(MaterialCategory.name)))


def browse(db: Session, *, q: str = "", category_id: int | None = None) -> list[MarketplaceListing]:
    stmt = (select(MarketplaceListing).where(MarketplaceListing.status == ListingStatus.OPEN)
            .options(selectinload(MarketplaceListing.category), selectinload(MarketplaceListing.offers))
            .order_by(MarketplaceListing.created_at.desc(), MarketplaceListing.id.desc()))
    q = (q or "").strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(MarketplaceListing.title.ilike(like), MarketplaceListing.description.ilike(like),
                              MarketplaceListing.pickup_address.ilike(like)))
    if category_id:
        stmt = stmt.where(MarketplaceListing.category_id == category_id)
    return list(db.scalars(stmt))


def list_all(db: Session, status: str = "") -> list[MarketplaceListing]:
    stmt = select(MarketplaceListing).order_by(MarketplaceListing.id.desc())
    if status:
        stmt = stmt.where(MarketplaceListing.status == status)
    return list(db.scalars(stmt))


def seller_listings(db: Session, seller: User) -> list[MarketplaceListing]:
    return list(db.scalars(select(MarketplaceListing).where(MarketplaceListing.seller_id == seller.id)
                           .order_by(MarketplaceListing.id.desc())))


def recycler_offers(db: Session, recycler: User) -> list[PurchaseOffer]:
    return list(db.scalars(select(PurchaseOffer).where(PurchaseOffer.recycler_id == recycler.id)
                           .order_by(PurchaseOffer.id.desc())))


def get_listing(db: Session, listing_id: int) -> MarketplaceListing | None:
    return db.get(MarketplaceListing, listing_id)


def save_listing(
    db: Session, seller: Resident, listing: MarketplaceListing | None, *, category_id: str, title: str,
    description: str, quantity_kg: str, asking_price: str, pickup_address: str, photo: UploadFile | None = None,
) -> MarketplaceListing:
    """Resident.postListing(), and editing an open listing."""
    if listing is not None and (listing.seller_id != seller.id or not listing.is_open):
        raise ServiceError("Only open listings can be edited, by their seller.")
    category = db.get(MaterialCategory, v.integer(category_id, "Material"))
    if category is None or not category.is_recyclable:
        raise ServiceError("Please choose a recyclable material.")
    title = v.text(title, "Title", max_len=120)
    description = v.text(description, "Description", required=False, max_len=2000)
    quantity = _kg(quantity_kg, "Quantity (kg)")
    price = _money(asking_price, "Asking price per kg")
    address = v.text(pickup_address, "Pickup address")
    new_photo = _save_photo(photo) if photo is not None and photo.filename else None

    listing = listing or MarketplaceListing(seller_id=seller.id, status=ListingStatus.OPEN.value)
    old_photo = listing.photo_path if new_photo else None
    listing.category, listing.title, listing.description = category, title, description
    listing.quantity_kg, listing.asking_price, listing.pickup_address = quantity, price, address
    if new_photo:
        listing.photo_path = new_photo
    db.add(listing)
    try:
        db.commit()
    except Exception:
        db.rollback()
        _delete_photo(new_photo)
        raise
    _delete_photo(old_photo)
    return listing


def close_listing(db: Session, listing: MarketplaceListing, user: User) -> None:
    if listing.seller_id != user.id and not is_admin(user):
        raise ServiceError("Only the seller or an administrator can close this listing.")
    if not listing.is_open:
        raise ServiceError(f"This listing is {listing.status}; only open listings can be closed.")
    listing.close()
    db.commit()


# ---------- Offers ----------


def get_offer(db: Session, offer_id: int) -> PurchaseOffer | None:
    return db.get(PurchaseOffer, offer_id)


def make_offer(db: Session, recycler: Recycler, listing: MarketplaceListing, *, price_per_kg: str,
               message: str) -> PurchaseOffer:
    """Recycler.submitOffer(l). A second offer on the same listing updates the pending one."""
    if recycler.role != Role.RECYCLER:
        raise ServiceError("Only registered recyclers can make offers.")
    if not listing.is_open:
        raise ServiceError("This listing is no longer taking offers.")
    price = _money(price_per_kg, "Offered price per kg")
    message = v.text(message, "Message", required=False, max_len=500)

    offer = next((o for o in listing.offers if o.recycler_id == recycler.id and o.is_pending), None)
    if offer is None:
        offer = PurchaseOffer(recycler_id=recycler.id, status=OfferStatus.PENDING.value)
        offer.chat = NegotiationChat(is_closed=False)
        listing.offers.append(offer)
    offer.offered_price_per_kg, offer.message = price, message
    db.commit()
    return offer


def withdraw_offer(db: Session, offer: PurchaseOffer, user: User) -> None:
    if offer.recycler_id != user.id:
        raise ServiceError("You can only withdraw your own offers.")
    if not offer.is_pending:
        raise ServiceError(f"This offer is already {offer.status}.")
    offer.withdraw()
    db.commit()


def _seller_decides(offer: PurchaseOffer, user: User) -> None:
    if offer.listing.seller_id != user.id:
        raise ServiceError("Only the seller can accept or reject offers.")
    if not offer.listing.is_open:
        raise ServiceError("This listing is no longer open.")
    if not offer.is_pending:
        raise ServiceError(f"This offer is already {offer.status}.")


def accept_offer(db: Session, offer: PurchaseOffer, user: User) -> None:
    _seller_decides(offer, user)
    offer.listing.accept_offer(offer)
    db.commit()


def reject_offer(db: Session, offer: PurchaseOffer, user: User) -> None:
    _seller_decides(offer, user)
    offer.reject()
    db.commit()


def cancel_deal(db: Session, offer: PurchaseOffer, user: User) -> None:
    """Either side calls off an accepted deal before it is paid. The listing opens again."""
    if not offer.is_party(user):
        raise ServiceError("Only the seller or the buyer can cancel this deal.")
    if offer.status != OfferStatus.ACCEPTED or offer.listing.status != ListingStatus.RESERVED:
        raise ServiceError("Only an accepted, unpaid deal can be cancelled.")
    if offer.pickup and offer.pickup.paid_payment is not None:
        raise ServiceError("This deal is already paid.")
    offer.status = OfferStatus.CANCELLED.value
    offer.decided_at = datetime.now()
    if offer.pickup:
        offer.pickup.status = MarketPickupStatus.CANCELLED.value
    if offer.chat:
        offer.chat.close()
    offer.listing.status = ListingStatus.OPEN.value
    db.commit()


# ---------- Pickup, weight and payment ----------


def _accepted_for(offer: PurchaseOffer, user: User, who: str) -> None:
    owner = offer.recycler_id if who == "recycler" else offer.listing.seller_id
    if owner != user.id:
        raise ServiceError(f"Only the {'buyer' if who == 'recycler' else 'seller'} can do this.")
    if offer.status != OfferStatus.ACCEPTED or offer.listing.status != ListingStatus.RESERVED:
        raise ServiceError("This deal is not in progress.")


def schedule_pickup(db: Session, offer: PurchaseOffer, user: User, *, scheduled_at: str,
                    now: datetime | None = None) -> MarketplacePickup:
    """Recycler.schedulePickup(o). Can be moved until the weight is recorded."""
    now = now or datetime.now()
    _accepted_for(offer, user, "recycler")
    try:
        when = datetime.fromisoformat((scheduled_at or "").strip())
    except ValueError:
        raise ServiceError("Please choose a valid pickup date and time.") from None
    when = when.replace(second=0, microsecond=0, tzinfo=None)
    if when <= now:
        raise ServiceError("The pickup time must be in the future.")
    if when > now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise ServiceError(f"The pickup must be within {MAX_SCHEDULE_DAYS} days.")
    if offer.pickup is None:
        offer.pickup = MarketplacePickup(status=MarketPickupStatus.SCHEDULED.value, scheduled_at=when)
    elif offer.pickup.status == MarketPickupStatus.SCHEDULED:
        offer.pickup.scheduled_at = when
    else:
        raise ServiceError("The weight has already been recorded, so the pickup cannot be moved.")
    db.commit()
    return offer.pickup


def record_weight(db: Session, offer: PurchaseOffer, user: User, *, weight_kg: str) -> None:
    _accepted_for(offer, user, "recycler")
    pickup = offer.pickup
    if pickup is None or pickup.status not in (MarketPickupStatus.SCHEDULED, MarketPickupStatus.WEIGHT_RECORDED):
        raise ServiceError("Schedule the pickup first.")
    pickup.record_weight(_kg(weight_kg, "Collected weight (kg)"))
    db.commit()


def confirm_weight(db: Session, offer: PurchaseOffer, user: User, *, weight_kg: str) -> None:
    """Seller agrees with the recorded weight. weight_kg is the figure the seller saw, so a weight
    changed in between is never confirmed by mistake."""
    _accepted_for(offer, user, "seller")
    pickup = offer.pickup
    if pickup is None or pickup.status != MarketPickupStatus.WEIGHT_RECORDED:
        raise ServiceError("There is no recorded weight to confirm.")
    if _kg(weight_kg, "Weight") != pickup.confirmed_weight_kg:
        raise ServiceError("The recorded weight has changed. Please check it again.")
    pickup.confirm_weight(pickup.confirmed_weight_kg)
    db.commit()


def dispute_weight(db: Session, offer: PurchaseOffer, user: User) -> None:
    _accepted_for(offer, user, "seller")
    if offer.pickup is None or offer.pickup.status != MarketPickupStatus.WEIGHT_RECORDED:
        raise ServiceError("There is no recorded weight to dispute.")
    offer.pickup.dispute_weight()
    db.commit()


def amount_for(offer: PurchaseOffer, kg: float) -> Decimal:
    """What the buyer pays for kg at the offered price (same rounding as MarketplacePickup.confirm_weight)."""
    return (offer.offered_price_per_kg * Decimal(str(kg))).quantize(Decimal("0.01"), ROUND_HALF_UP)


def start_payment(db: Session, offer: PurchaseOffer, user: User, method: str, base_url: str) -> str:
    _accepted_for(offer, user, "recycler")
    pickup = offer.pickup
    if pickup is None or pickup.status != MarketPickupStatus.WEIGHT_CONFIRMED:
        raise ServiceError("The seller has to confirm the weight before you can pay.")
    payment = MarketplacePayment(pickup=pickup, payer_id=user.id, amount=pickup.final_amount,
                                 billed_weight_kg=pickup.confirmed_weight_kg)
    return payment_service.initiate_sandbox_payment(db, payment, method, base_url)


# ---------- Photos ----------


def photo_file(listing: MarketplaceListing):
    if not listing.photo_path:
        return None
    path = PHOTO_DIR / listing.photo_path
    return path if path.is_file() else None


def _save_photo(photo: UploadFile) -> str:
    image = read_image(photo)  # size limit + real file type check
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(16) + image.ext  # random name: never trust the uploaded file name
    (PHOTO_DIR / name).write_bytes(image.data)
    return name


def _delete_photo(name: str | None) -> None:
    if name:
        (PHOTO_DIR / name).unlink(missing_ok=True)

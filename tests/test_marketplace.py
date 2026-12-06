"""Feature #2: Recyclables Marketplace (listings, offers, deal steps, payment) and its negotiation chat."""
import re
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.models import (
    ChatMessage,
    MarketplaceListing,
    MarketplacePayment,
    MaterialCategory,
    NegotiationChat,
    PurchaseOffer,
    Role,
)
from tests.conftest import login

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _materials(db):
    cardboard = MaterialCategory(name="Paper & Cardboard", is_recyclable=True)
    soiled = MaterialCategory(name="Soiled Waste", is_recyclable=False)
    db.add_all([cardboard, soiled])
    db.commit()
    return cardboard, soiled


def _listing_data(category, **overrides):
    data = {"category_id": str(category.id), "title": "40 kg of cardboard", "description": "Flattened, dry",
            "quantity_kg": "40", "asking_price": "12.50", "pickup_address": "Shop 4, Banani"}
    data.update(overrides)
    return data


def _when(hours=24):
    return (datetime.now() + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M")


@pytest.fixture
def market(client, db, make_user):
    """A seller with one open listing and two recyclers."""
    cardboard, _ = _materials(db)
    seller = make_user(Role.RESIDENT, name="Shop Owner", resident_type="business")
    buyer = make_user(Role.RECYCLER, company_name="Green Recyclers")
    rival = make_user(Role.RECYCLER, company_name="Rival Recyclers")
    login(client, seller.email)
    client.post("/marketplace/new", data=_listing_data(cardboard))
    listing = db.scalar(select(MarketplaceListing))
    return {"seller": seller, "buyer": buyer, "rival": rival, "listing": listing, "cardboard": cardboard}


def _offer(client, db, user, listing, price="11.00"):
    login(client, user.email)
    client.post(f"/marketplace/listings/{listing.id}/offers", data={"price_per_kg": price, "message": "Can collect tomorrow"})
    db.expire_all()
    return db.scalar(select(PurchaseOffer).where(PurchaseOffer.recycler_id == user.id,
                                                 PurchaseOffer.listing_id == listing.id).order_by(PurchaseOffer.id.desc()))


def _stat(client, label: str) -> str:
    """The value shown above `label` on the dashboard."""
    m = re.search(r'fw-semibold text-eco">([^<]*)</div>\s*<div class="small text-body-secondary">' + re.escape(label) + "<",
                  client.get("/dashboard").text)
    return m.group(1) if m else ""


def test_seller_creates_listing_with_validation(client, db, make_user, as_role):
    cardboard, soiled = _materials(db)
    as_role(Role.RESIDENT)
    assert "House 1, Road 2, Dhaka" in client.get("/marketplace/new").text  # address pre-filled
    assert "recyclable material" in client.post("/marketplace/new", data=_listing_data(soiled)).text
    assert "Quantity (kg) must be greater than 0" in client.post("/marketplace/new", data=_listing_data(cardboard, quantity_kg="0")).text
    assert "Asking price per kg must be greater than 0" in client.post("/marketplace/new", data=_listing_data(cardboard, asking_price="-1")).text
    r = client.post("/marketplace/new", data=_listing_data(cardboard, photo=None),
                    files={"photo": ("not.png", b"MZ...", "image/png")})
    assert r.status_code == 400 and "JPG, PNG or WEBP" in r.text

    r = client.post("/marketplace/new", data=_listing_data(cardboard), files={"photo": ("box.png", PNG, "image/png")})
    assert "Listing published" in r.text and "≈ ৳500.00" in r.text  # 40 kg x 12.50
    listing = db.scalar(select(MarketplaceListing))
    assert (listing.status, listing.asking_price, listing.quantity_kg) == ("open", Decimal("12.50"), 40)
    assert client.get(f"/marketplace/listings/{listing.id}/photo").content == PNG
    assert "40 kg of cardboard" in client.get("/marketplace").text

    r = client.post(f"/marketplace/listings/{listing.id}/edit", data=_listing_data(cardboard, quantity_kg="45"))
    assert "Listing updated" in r.text
    db.expire_all()
    assert listing.quantity_kg == 45


def test_who_can_see_what(client, db, market, make_user, as_role):
    listing = market["listing"]
    as_role(Role.RESIDENT)  # another resident
    assert client.get(f"/marketplace/listings/{listing.id}").status_code == 403
    assert client.post(f"/marketplace/listings/{listing.id}/offers", data={"price_per_kg": "10"}).status_code == 403
    as_role(Role.COLLECTOR)
    assert client.get("/marketplace").status_code == 403
    as_role(Role.SPONSOR)
    assert client.get("/marketplace").status_code == 403

    login(client, market["buyer"].email)
    page = client.get("/marketplace").text
    assert "40 kg of cardboard" in page
    assert "40 kg of cardboard" not in client.get("/marketplace", params={"q": "plastic"}).text
    assert "Only the seller or an administrator" in client.post(f"/marketplace/listings/{listing.id}/close").text
    assert client.get(f"/marketplace/listings/{listing.id}/edit").status_code == 403


def test_offers_accept_and_full_deal_to_payment(client, db, market):
    listing, seller, buyer, rival = market["listing"], market["seller"], market["buyer"], market["rival"]
    offer = _offer(client, db, buyer, listing, "10.00")
    assert offer.chat is not None and offer.status == "pending"
    again = _offer(client, db, buyer, listing, "11.00")  # second offer updates the pending one
    assert again.id == offer.id and again.offered_price_per_kg == Decimal("11.00")
    assert "Offered price per kg must be greater than 0" in client.post(
        f"/marketplace/listings/{listing.id}/offers", data={"price_per_kg": "0"}).text
    rival_offer = _offer(client, db, rival, listing, "9.00")

    # Only the seller decides; the buyer cannot accept their own offer
    login(client, buyer.email)
    assert "Only the seller" in client.post(f"/marketplace/offers/{offer.id}/accept").text
    assert client.get(f"/marketplace/offers/{rival_offer.id}").status_code == 403  # not their deal

    login(client, seller.email)
    page = client.get(f"/marketplace/listings/{listing.id}").text
    assert "Green Recyclers" in page and "Rival Recyclers" in page and "about ৳440.00" in page
    r = client.post(f"/marketplace/offers/{offer.id}/accept")
    assert "Offer accepted" in r.text
    db.expire_all()
    assert (listing.status, offer.status, rival_offer.status) == ("reserved", "accepted", "rejected")
    assert rival_offer.chat.is_closed and not offer.chat.is_closed
    assert "no longer open" in client.post(f"/marketplace/offers/{offer.id}/accept").text

    # Buyer schedules the pickup (not in the past), records the weight
    login(client, buyer.email)
    assert _stat(client, "Deals in progress") == "1"
    assert "must be in the future" in client.post(f"/marketplace/offers/{offer.id}/schedule", data={"scheduled_at": _when(-2)}).text
    assert "within 60 days" in client.post(f"/marketplace/offers/{offer.id}/schedule", data={"scheduled_at": _when(24 * 61)}).text
    assert "Pickup scheduled" in client.post(f"/marketplace/offers/{offer.id}/schedule", data={"scheduled_at": _when()}).text
    assert "seller has to confirm" in client.post(f"/marketplace/offers/{offer.id}/pay", data={"method": "bkash"}).text
    client.post(f"/marketplace/offers/{offer.id}/weight", data={"weight_kg": "38.5"})
    db.expire_all()
    assert (offer.pickup.status, offer.pickup.confirmed_weight_kg) == ("weight_recorded", 38.5)
    assert "cannot be moved" in client.post(f"/marketplace/offers/{offer.id}/schedule", data={"scheduled_at": _when()}).text

    # Seller confirms exactly the weight they saw
    login(client, seller.email)
    page = client.get(f"/marketplace/offers/{offer.id}").text
    assert "= <strong>৳423.50</strong>" in page  # 38.5 kg x 11.00
    assert "has changed" in client.post(f"/marketplace/offers/{offer.id}/confirm-weight", data={"weight_kg": "40"}).text
    assert "Weight confirmed" in client.post(f"/marketplace/offers/{offer.id}/confirm-weight", data={"weight_kg": "38.5"}).text
    db.expire_all()
    assert (offer.pickup.status, offer.pickup.final_amount) == ("weight_confirmed", Decimal("423.50"))
    assert "Only the buyer" in client.post(f"/marketplace/offers/{offer.id}/pay", data={"method": "bkash"}).text

    # Buyer pays through the (test) gateway -> sold, chat closed, receipt for both sides
    login(client, buyer.email)
    start = client.post(f"/marketplace/offers/{offer.id}/pay", data={"method": "sslcommerz"}, follow_redirects=False)
    r = client.post(start.headers["location"], data={"outcome": "pay"})
    assert "Payment successful" in r.text
    db.expire_all()
    payment = db.scalar(select(MarketplacePayment))
    assert (payment.amount, payment.billed_weight_kg, payment.status) == (Decimal("423.50"), 38.5, "paid")
    assert (listing.status, offer.pickup.status, offer.chat.is_closed) == ("sold", "paid", True)
    assert "Only an accepted, unpaid deal" in client.post(f"/marketplace/offers/{offer.id}/cancel-deal").text
    assert _stat(client, "Deals in progress") == "0"  # a paid deal is finished

    login(client, seller.email)
    payments = client.get("/payments").text
    assert "received" in payments and "38.5 kg of Paper &amp; Cardboard" in payments
    receipt = client.get(f"/payments/receipts/{payment.receipt.receipt_no}").text
    assert "Shop Owner (seller)" in receipt and "38.5 kg × ৳11.00/kg" in receipt and "৳423.50" in receipt
    login(client, rival.email)
    assert client.get(f"/payments/receipts/{payment.receipt.receipt_no}").status_code == 403


def test_dispute_cancel_deal_and_reopen(client, db, market):
    listing, seller, buyer, rival = market["listing"], market["seller"], market["buyer"], market["rival"]
    offer = _offer(client, db, buyer, listing)
    login(client, seller.email)
    client.post(f"/marketplace/offers/{offer.id}/accept")
    login(client, buyer.email)
    client.post(f"/marketplace/offers/{offer.id}/schedule", data={"scheduled_at": _when()})
    client.post(f"/marketplace/offers/{offer.id}/weight", data={"weight_kg": "60"})

    login(client, seller.email)
    assert "Weight disputed" in client.post(f"/marketplace/offers/{offer.id}/dispute-weight").text
    db.expire_all()
    assert (offer.pickup.status, offer.pickup.confirmed_weight_kg) == ("scheduled", None)

    assert "Deal cancelled" in client.post(f"/marketplace/offers/{offer.id}/cancel-deal").text
    db.expire_all()
    assert (listing.status, offer.status, offer.pickup.status, offer.chat.is_closed) == ("open", "cancelled", "cancelled", True)

    # Open again: a new offer can be made and accepted
    second = _offer(client, db, rival, listing, "12.00")
    login(client, seller.email)
    assert "Offer accepted" in client.post(f"/marketplace/offers/{second.id}/accept").text


def test_withdraw_reject_and_close(client, db, market, as_role):
    listing, seller, buyer, rival = market["listing"], market["seller"], market["buyer"], market["rival"]
    offer = _offer(client, db, buyer, listing)
    assert "Offer withdrawn" in client.post(f"/marketplace/offers/{offer.id}/withdraw").text
    assert "already withdrawn" in client.post(f"/marketplace/offers/{offer.id}/withdraw").text

    rival_offer = _offer(client, db, rival, listing)
    login(client, seller.email)
    assert "Offer rejected" in client.post(f"/marketplace/offers/{rival_offer.id}/reject").text
    newer = _offer(client, db, buyer, listing)
    login(client, seller.email)
    assert "Listing closed" in client.post(f"/marketplace/listings/{listing.id}/close").text
    db.expire_all()
    assert (listing.status, newer.status, newer.chat.is_closed) == ("closed", "rejected", True)
    assert "no longer taking offers" in _offer_text(client, buyer, listing)

    # Administrators see every listing and can close open ones
    login(client, seller.email)
    client.post("/marketplace/new", data=_listing_data(market["cardboard"], title="Plastic crates"))
    as_role(Role.ADMINISTRATOR)
    assert "Plastic crates" in client.get("/marketplace").text
    crates = db.scalar(select(MarketplaceListing).where(MarketplaceListing.title == "Plastic crates"))
    assert "Listing closed" in client.post(f"/marketplace/listings/{crates.id}/close").text


def _offer_text(client, user, listing):
    login(client, user.email)
    return client.post(f"/marketplace/listings/{listing.id}/offers", data={"price_per_kg": "5"}).text


# ---------- Chat ----------


def test_chat_fallback_form_and_privacy(client, db, market, as_role):
    listing, seller, buyer = market["listing"], market["seller"], market["buyer"]
    offer = _offer(client, db, buyer, listing)
    r = client.post(f"/marketplace/offers/{offer.id}/chat", data={"text": "Is the cardboard dry?"})
    assert "Is the cardboard dry?" in r.text
    assert "Message is required" in client.post(f"/marketplace/offers/{offer.id}/chat", data={"text": "  "}).text
    assert "at most 1000" in client.post(f"/marketplace/offers/{offer.id}/chat", data={"text": "x" * 1001}).text

    login(client, seller.email)
    assert "Unread chat messages" in client.get("/dashboard").text
    listing_page = client.get(f"/marketplace/listings/{listing.id}").text
    assert 'text-bg-danger">1<' in listing_page  # unread badge on the offer
    client.get(f"/marketplace/offers/{offer.id}")  # opening the chat marks it read
    db.expire_all()
    assert db.scalar(select(ChatMessage)).is_read

    as_role(Role.ADMINISTRATOR)
    page = client.get(f"/marketplace/offers/{offer.id}").text
    assert "private to the seller and the buyer" in page and "Is the cardboard dry?" not in page
    assert "Only the seller and this recycler" in client.post(f"/marketplace/offers/{offer.id}/chat", data={"text": "hi"}).text


def test_live_chat_over_websocket(client, db, market):
    listing, seller, buyer = market["listing"], market["seller"], market["buyer"]
    offer = _offer(client, db, buyer, listing)
    path = f"/marketplace/offers/{offer.id}/chat/ws"

    login(client, seller.email)
    with client.websocket_connect(path) as seller_ws:
        login(client, buyer.email)  # the next socket uses the buyer's login cookie
        with client.websocket_connect(path) as buyer_ws:
            buyer_ws.send_json({"text": "Hello <b>there</b>"})
            got_buyer, got_seller = buyer_ws.receive_json(), seller_ws.receive_json()
            assert got_buyer == got_seller
            assert got_seller["type"] == "message" and got_seller["content"] == "Hello <b>there</b>"
            assert got_seller["sender_id"] == buyer.id and got_seller["sender_name"] == buyer.name

            buyer_ws.send_json({"text": "   "})
            assert buyer_ws.receive_json() == {"type": "error", "message": "Message is required."}
            buyer_ws.send_text("not json")
            assert buyer_ws.receive_json()["type"] == "error"

    message = db.scalar(select(ChatMessage))
    assert message.is_read  # the seller had the chat open when it arrived
    assert message.content == "Hello <b>there</b>"

    # The chat closes when the offer is turned down: no more messages
    login(client, seller.email)
    client.post(f"/marketplace/offers/{offer.id}/reject")
    with client.websocket_connect(path) as ws:
        ws.send_json({"text": "still there?"})
        assert ws.receive_json() == {"type": "error", "message": "This chat is closed."}


def test_websocket_rejects_outsiders(client, db, market, make_user):
    offer = _offer(client, db, market["buyer"], market["listing"])
    path = f"/marketplace/offers/{offer.id}/chat/ws"
    client.post("/logout")
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(path) as ws:
            ws.receive_json()
    assert closed.value.code == 1008

    login(client, market["rival"].email)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(path) as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/marketplace/offers/9999/chat/ws") as ws:
            ws.receive_json()
    assert db.scalar(select(NegotiationChat)).messages == []

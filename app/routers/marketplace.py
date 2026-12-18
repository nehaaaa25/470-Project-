"""Feature #2: Recyclables Marketplace (owner: Neha)

MVC files for this feature:
    Model      -> app/models/marketplace.py, app/models/chat.py   listings, offers, pickups, chats
    Service    -> app/services/marketplace_service.py             deal rules (one accepted offer, weight, payment)
                  app/services/chat_service.py                    chat rules + live connections
    Controller -> this file                                       URLs under /marketplace (+ one WebSocket)
    View       -> app/templates/marketplace/                      HTML pages; static/js/chat.js for live chat

Residents (households, shops, offices) sell; recyclers browse and buy; administrators can see and close listings.
Each offer has a page (/marketplace/offers/{id}) with the deal steps and the negotiation chat.

Note: /marketplace/new is declared before /marketplace/listings/{listing_id}.
"""
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.dependencies import DbSession, LoggedInUser, found, require_roles
from app.models import ListingStatus, PurchaseOffer, Role, User
from app.services import chat_service, payment_service
from app.services import marketplace_service as svc
from app.services.validation import ServiceError
from app.templating import flash, render

ALLOWED = (Role.RESIDENT, Role.RECYCLER, Role.ADMINISTRATOR)
router = APIRouter(prefix="/marketplace", tags=["#2 Marketplace"], dependencies=[Depends(require_roles(*ALLOWED))])
# The chat WebSocket is on its own router: role checks there close the socket instead of showing a page.
ws_router = APIRouter(prefix="/marketplace", tags=["#2 Marketplace"])

Text = Annotated[str, Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]
RecyclerUser = Annotated[User, Depends(require_roles(Role.RECYCLER))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load_listing(db, listing_id: int, user):
    listing = found(svc.get_listing(db, listing_id), "Listing")
    if not svc.can_view_listing(user, listing):
        raise HTTPException(status_code=403, detail="This listing is not available to you.")
    return listing


def _load_offer(db, offer_id: int, user) -> PurchaseOffer:
    offer = found(svc.get_offer(db, offer_id), "Offer")
    if not offer.is_party(user) and not svc.is_admin(user):
        raise HTTPException(status_code=403, detail="Only the seller and this recycler can open this deal.")
    return offer


# ---------- Main page (different per role) ----------


@router.get("")
def marketplace_index(request: Request, db: DbSession, user: LoggedInUser, q: str = "", material: str = "",
                      status: str = ""):
    if user.role == Role.RESIDENT:
        return render(request, "marketplace/seller.html", {"listings": svc.seller_listings(db, user)})
    if user.role == Role.RECYCLER:
        material_id = int(material) if material.isdigit() else None
        ctx = {"listings": svc.browse(db, q=q, category_id=material_id), "offers": svc.recycler_offers(db, user),
               "materials": svc.recyclable_categories(db), "q": q, "material_id": material_id}
        return render(request, "marketplace/browse.html", ctx)
    status = status if status in {s.value for s in ListingStatus} else ""
    return render(request, "marketplace/admin.html", {"listings": svc.list_all(db, status), "status": status,
                                                       "statuses": list(ListingStatus)})


# ---------- Seller: listings ----------


def _listing_form(request, db, *, listing=None, form=None, error=None, status_code=200):
    ctx = {"listing": listing, "form": form or {}, "error": error, "materials": svc.recyclable_categories(db)}
    return render(request, "marketplace/form.html", ctx, status_code=status_code)


@router.get("/new")
def listing_new_page(request: Request, db: DbSession, user: ResidentUser):
    return _listing_form(request, db, form={"pickup_address": user.address})


@router.post("/new")
def listing_create(
    request: Request, db: DbSession, user: ResidentUser, category_id: Text = "", title: Text = "",
    description: Text = "", quantity_kg: Text = "", asking_price: Text = "", pickup_address: Text = "",
    photo: Annotated[UploadFile | None, File()] = None,
):
    form = {"category_id": category_id, "title": title, "description": description, "quantity_kg": quantity_kg,
            "asking_price": asking_price, "pickup_address": pickup_address}
    try:
        listing = svc.save_listing(db, user, None, photo=photo, **form)
    except ServiceError as e:
        return _listing_form(request, db, form=form, error=str(e), status_code=400)
    flash(request, "Listing published. Recyclers can now make offers.")
    return _go(f"/marketplace/listings/{listing.id}")


@router.get("/listings/{listing_id}")
def listing_detail(request: Request, db: DbSession, user: LoggedInUser, listing_id: int):
    listing = _load_listing(db, listing_id, user)
    my_offer = None
    if user.role == Role.RECYCLER:
        mine = [o for o in listing.offers if o.recycler_id == user.id]
        my_offer = next((o for o in mine if o.is_pending), mine[-1] if mine else None)
    ctx = {"listing": listing, "my_offer": my_offer, "is_seller": listing.seller_id == user.id,
           "unread": {o.id: chat_service.unread_in(o.chat, user) for o in listing.offers}}
    return render(request, "marketplace/detail.html", ctx)


@router.get("/listings/{listing_id}/photo")
def listing_photo(db: DbSession, user: LoggedInUser, listing_id: int):
    listing = _load_listing(db, listing_id, user)
    path = found(svc.photo_file(listing), "Photo")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/listings/{listing_id}/edit")
def listing_edit_page(request: Request, db: DbSession, user: ResidentUser, listing_id: int):
    listing = _load_listing(db, listing_id, user)
    if listing.seller_id != user.id or not listing.is_open:
        flash(request, "Only open listings can be edited, by their seller.", "danger")
        return _go(f"/marketplace/listings/{listing.id}")
    form = {"category_id": listing.category_id, "title": listing.title, "description": listing.description or "",
            "quantity_kg": f"{listing.quantity_kg:g}", "asking_price": f"{listing.asking_price:.2f}",
            "pickup_address": listing.pickup_address}
    return _listing_form(request, db, listing=listing, form=form)


@router.post("/listings/{listing_id}/edit")
def listing_edit(
    request: Request, db: DbSession, user: ResidentUser, listing_id: int, category_id: Text = "", title: Text = "",
    description: Text = "", quantity_kg: Text = "", asking_price: Text = "", pickup_address: Text = "",
    photo: Annotated[UploadFile | None, File()] = None,
):
    listing = _load_listing(db, listing_id, user)
    form = {"category_id": category_id, "title": title, "description": description, "quantity_kg": quantity_kg,
            "asking_price": asking_price, "pickup_address": pickup_address}
    try:
        svc.save_listing(db, user, listing, photo=photo, **form)
    except ServiceError as e:
        return _listing_form(request, db, listing=listing, form=form, error=str(e), status_code=400)
    flash(request, "Listing updated.")
    return _go(f"/marketplace/listings/{listing.id}")


@router.post("/listings/{listing_id}/close")
def listing_close(request: Request, db: DbSession, user: LoggedInUser, listing_id: int):
    listing = _load_listing(db, listing_id, user)
    try:
        svc.close_listing(db, listing, user)
        flash(request, "Listing closed. Any pending offers were turned down.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/marketplace/listings/{listing.id}")


# ---------- Recycler: offers ----------


@router.post("/listings/{listing_id}/offers")
def offer_create(request: Request, db: DbSession, user: RecyclerUser, listing_id: int, price_per_kg: Text = "",
                 message: Text = ""):
    listing = _load_listing(db, listing_id, user)
    try:
        offer = svc.make_offer(db, user, listing, price_per_kg=price_per_kg, message=message)
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go(f"/marketplace/listings/{listing.id}")
    flash(request, "Offer sent. You can chat with the seller here.")
    return _go(f"/marketplace/offers/{offer.id}")


# ---------- One offer: deal steps + chat ----------


@router.get("/offers/{offer_id}")
def offer_detail(request: Request, db: DbSession, user: LoggedInUser, offer_id: int):
    offer = _load_offer(db, offer_id, user)
    party = offer.is_party(user)
    if party and offer.chat:
        chat_service.mark_read(db, offer.chat, user)
    ctx = {"offer": offer, "listing": offer.listing, "pickup": offer.pickup, "party": party,
           "is_seller": offer.listing.seller_id == user.id, "is_buyer": offer.recycler_id == user.id,
           "messages": offer.chat.get_messages() if party and offer.chat else [],
           "methods": payment_service.method_choices(),
           "recorded_amount": svc.amount_for(offer, offer.pickup.confirmed_weight_kg)
           if offer.pickup and offer.pickup.confirmed_weight_kg is not None else None,
           "now_local": datetime.now().strftime("%Y-%m-%dT%H:%M")}
    return render(request, "marketplace/offer.html", ctx)


def _offer_action(request, db, user, offer_id: int, action, success: str, category: str = "success"):
    offer = _load_offer(db, offer_id, user)
    try:
        action(offer)
        flash(request, success, category)
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/marketplace/offers/{offer.id}")


@router.post("/offers/{offer_id}/accept")
def offer_accept(request: Request, db: DbSession, user: LoggedInUser, offer_id: int):
    return _offer_action(request, db, user, offer_id, lambda o: svc.accept_offer(db, o, user),
                         "Offer accepted. Any other pending offers were turned down; the recycler will schedule the pickup.")


@router.post("/offers/{offer_id}/reject")
def offer_reject(request: Request, db: DbSession, user: LoggedInUser, offer_id: int):
    return _offer_action(request, db, user, offer_id, lambda o: svc.reject_offer(db, o, user), "Offer rejected.", "info")


@router.post("/offers/{offer_id}/withdraw")
def offer_withdraw(request: Request, db: DbSession, user: LoggedInUser, offer_id: int):
    return _offer_action(request, db, user, offer_id, lambda o: svc.withdraw_offer(db, o, user), "Offer withdrawn.",
                         "info")


@router.post("/offers/{offer_id}/cancel-deal")
def deal_cancel(request: Request, db: DbSession, user: LoggedInUser, offer_id: int):
    return _offer_action(request, db, user, offer_id, lambda o: svc.cancel_deal(db, o, user),
                         "Deal cancelled. The listing is open for offers again.", "info")


@router.post("/offers/{offer_id}/schedule")
def deal_schedule(request: Request, db: DbSession, user: LoggedInUser, offer_id: int, scheduled_at: Text = ""):
    return _offer_action(request, db, user, offer_id, lambda o: svc.schedule_pickup(db, o, user, scheduled_at=scheduled_at),
                         "Pickup scheduled.")


@router.post("/offers/{offer_id}/weight")
def deal_weight(request: Request, db: DbSession, user: LoggedInUser, offer_id: int, weight_kg: Text = ""):
    return _offer_action(request, db, user, offer_id, lambda o: svc.record_weight(db, o, user, weight_kg=weight_kg),
                         "Weight recorded. The seller now confirms it.")


@router.post("/offers/{offer_id}/confirm-weight")
def deal_confirm_weight(request: Request, db: DbSession, user: LoggedInUser, offer_id: int, weight_kg: Text = ""):
    return _offer_action(request, db, user, offer_id, lambda o: svc.confirm_weight(db, o, user, weight_kg=weight_kg),
                         "Weight confirmed. The recycler can now pay.")


@router.post("/offers/{offer_id}/dispute-weight")
def deal_dispute_weight(request: Request, db: DbSession, user: LoggedInUser, offer_id: int):
    return _offer_action(request, db, user, offer_id, lambda o: svc.dispute_weight(db, o, user),
                         "Weight disputed. The recycler has to weigh again.", "warning")


@router.post("/offers/{offer_id}/pay")
def deal_pay(request: Request, db: DbSession, user: LoggedInUser, offer_id: int, method: Text = ""):
    offer = _load_offer(db, offer_id, user)
    try:
        url = svc.start_payment(db, offer, user, method, payment_service.base_url_of(request))
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go(f"/marketplace/offers/{offer.id}")
    return _go(url)


@router.post("/offers/{offer_id}/chat")
def chat_post(request: Request, db: DbSession, user: LoggedInUser, offer_id: int, text: Text = ""):
    """Sends a message without JavaScript (the page normally uses the WebSocket below)."""
    offer = _load_offer(db, offer_id, user)
    try:
        chat_service.post_message(db, offer, user, text)
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/marketplace/offers/{offer.id}#chat")


# ---------- Live chat (WebSocket) ----------


def _ws_check(offer_id: int, user_id: int) -> int | None:
    """Room id if this user may chat on this offer, else None."""
    with SessionLocal() as db:
        offer = db.get(PurchaseOffer, offer_id)
        user = db.get(User, user_id)
        if offer is None or user is None or not offer.is_party(user) or offer.chat is None:
            return None
        return offer.chat.id


def _ws_save(offer_id: int, user_id: int, text: str, others_online: bool) -> dict:
    with SessionLocal() as db:
        offer = db.get(PurchaseOffer, offer_id)
        user = db.get(User, user_id)
        try:
            message = chat_service.post_message(db, offer, user, text)
        except ServiceError as e:
            return {"type": "error", "message": str(e)}
        if others_online:  # the other person has the chat open, so they see it right away
            message.mark_as_read()
            db.commit()
        return {"type": "message", **message.to_dict()}


@ws_router.websocket("/offers/{offer_id}/chat/ws")
async def chat_socket(websocket: WebSocket, offer_id: int):
    user = getattr(websocket.state, "user", None)  # set from the login cookie by load_current_user
    room_id = await run_in_threadpool(_ws_check, offer_id, user.id) if user else None
    if room_id is None:
        await websocket.close(code=1008)  # policy violation: not logged in or not part of this deal
        return
    user_id = user.id
    await websocket.accept()
    chat_service.hub.join(room_id, websocket, user_id)
    try:
        while True:
            try:
                data = await websocket.receive_json()
            except ValueError:
                await websocket.send_json({"type": "error", "message": "Messages must be JSON."})
                continue
            text = data.get("text") if isinstance(data, dict) else None
            reply = await run_in_threadpool(_ws_save, offer_id, user_id, text if isinstance(text, str) else "",
                                            chat_service.hub.others_online(room_id, user_id))
            if reply["type"] == "error":
                await websocket.send_json(reply)
            else:
                await chat_service.hub.broadcast(room_id, reply)
    except WebSocketDisconnect:
        pass
    finally:
        chat_service.hub.leave(room_id, websocket)

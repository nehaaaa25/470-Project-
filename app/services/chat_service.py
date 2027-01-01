"""Negotiation chat for #2 Recyclables Marketplace (owner: Neha)

Rules:
- Each offer has one chat; only its two parties (the seller and that recycler) can read or write.
- Messages are 1-1000 characters. A closed chat (offer turned down, withdrawn, deal cancelled or paid)
  stays readable but takes no new messages.
- Opening the chat marks the other person's messages as read; so does receiving them live.

Real time: browsers connect to a WebSocket (see routers/marketplace.py). RoomHub below keeps the open
connections of each chat and sends every new message to all of them. It lives in memory, which is right
for one uvicorn process (how this project runs).
"""
from collections import defaultdict

from fastapi import WebSocket
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ChatMessage, NegotiationChat, PurchaseOffer, User
from app.models.chat import MAX_MESSAGE_LENGTH
from app.services import validation as v
from app.services.validation import ServiceError


def check_party(offer: PurchaseOffer, user: User) -> NegotiationChat:
    if not offer.is_party(user):
        raise ServiceError("Only the seller and this recycler can use this chat.")
    if offer.chat is None:
        raise ServiceError("This offer has no chat.")
    return offer.chat


def post_message(db: Session, offer: PurchaseOffer, user: User, text: str) -> ChatMessage:
    chat = check_party(offer, user)
    if chat.is_closed:
        raise ServiceError("This chat is closed.")
    text = v.text(text, "Message", max_len=MAX_MESSAGE_LENGTH)
    message = chat.send_message(user, text)
    db.commit()
    return message


def mark_read(db: Session, chat: NegotiationChat, reader: User) -> None:
    changed = False
    for message in chat.get_messages():
        if message.sender_id != reader.id and not message.is_read:
            message.mark_as_read()
            changed = True
    if changed:
        db.commit()


def unread_count(db: Session, user: User) -> int:
    """Unread messages for user across all their negotiation chats."""
    from app.models import MarketplaceListing

    rooms = (select(NegotiationChat.id).join(PurchaseOffer, NegotiationChat.offer_id == PurchaseOffer.id)
             .join(MarketplaceListing, PurchaseOffer.listing_id == MarketplaceListing.id)
             .where((PurchaseOffer.recycler_id == user.id) | (MarketplaceListing.seller_id == user.id)))
    return db.scalar(select(func.count()).select_from(ChatMessage).where(
        ChatMessage.room_id.in_(rooms), ChatMessage.sender_id != user.id, ChatMessage.is_read.is_(False))) or 0


def unread_in(chat: NegotiationChat | None, user: User) -> int:
    if chat is None:
        return 0
    return sum(1 for m in chat.messages if m.sender_id != user.id and not m.is_read)


class RoomHub:
    """Open WebSocket connections per chat room: {room_id: {websocket: user_id}}."""

    def __init__(self) -> None:
        self.rooms: dict[int, dict[WebSocket, int]] = defaultdict(dict)

    def join(self, room_id: int, websocket: WebSocket, user_id: int) -> None:
        self.rooms[room_id][websocket] = user_id

    def leave(self, room_id: int, websocket: WebSocket) -> None:
        self.rooms[room_id].pop(websocket, None)
        if not self.rooms[room_id]:
            self.rooms.pop(room_id, None)

    def others_online(self, room_id: int, user_id: int) -> bool:
        return any(uid != user_id for uid in self.rooms.get(room_id, {}).values())

    def online(self, room_id: int) -> set[int]:
        return set(self.rooms.get(room_id, {}).values())

    async def broadcast(self, room_id: int, data: dict, only: set[int] | None = None) -> None:
        """Send to everyone who has this chat open, or only to these user ids."""
        for websocket, user_id in list(self.rooms.get(room_id, {}).items()):
            if only is not None and user_id not in only:
                continue
            try:
                await websocket.send_json(data)
            except Exception:  # noqa: BLE001 - a closed connection must not stop the others
                self.leave(room_id, websocket)


hub = RoomHub()

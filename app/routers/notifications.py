"""Feature #18: Real-Time Notification System (owner: Rifa)

MVC files for this feature:
    Model      -> app/models/notification.py               Notification
    Service    -> app/services/notification_service.py     reading, reminders, live delivery
                  app/services/notification_events.py      what leads to a notification
    Controller -> this file                                URLs under /notifications (+ one WebSocket)
    View       -> app/templates/notifications/index.html, the bell in base.html, static/js/notifications.js

Every page of a logged-in resident opens the WebSocket, so a new notification appears at once, wherever they are.
"""
from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, found, require_roles
from app.models import Role
from app.services import notification_events  # noqa: F401 (importing it switches the notifications on)
from app.services import notification_service as svc
from app.templating import render

router = APIRouter(prefix="/notifications", tags=["#18 Notifications"], dependencies=[Depends(require_roles(Role.RESIDENT))])
# The WebSocket is on its own router: a failed check there closes the socket instead of showing a page.
ws_router = APIRouter(prefix="/notifications", tags=["#18 Notifications"])


@router.get("")
def notifications_index(request: Request, db: DbSession, user: LoggedInUser, show: str = ""):
    return render(request, "notifications/index.html", {
        "notifications": svc.list_notifications(db, user, unread_only=show == "unread"), "show": show, "limit": svc.SHOWN})


@router.post("/read-all")
def read_all(db: DbSession, user: LoggedInUser):
    svc.mark_all_read(db, user)
    return RedirectResponse("/notifications", status_code=303)


@router.post("/{notification_id}/open")
def open_notification(db: DbSession, user: LoggedInUser, notification_id: int):
    """Mark it as read and go to the page it is about."""
    notification = found(svc.get_own(db, user, notification_id), "Notification")
    svc.mark_read(db, notification)
    return RedirectResponse(notification.url, status_code=303)


@ws_router.websocket("/ws")
async def notifications_socket(websocket: WebSocket):
    user = getattr(websocket.state, "user", None)  # set from the login cookie by load_current_user
    if user is None or user.role != Role.RESIDENT:
        await websocket.close(code=1008)  # policy violation
        return
    user_id = user.id
    await websocket.accept()
    svc.connect(websocket, user_id)
    try:
        svc.push_count(user_id)  # catches up with what happened while the page was loading or offline
        while True:
            await websocket.receive_text()  # the browser sends nothing; this only waits until it leaves
    except WebSocketDisconnect:
        pass
    finally:
        svc.hub.leave(user_id, websocket)

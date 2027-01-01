"""Feature #17: Community Challenges & Team Chat (owner: Rifa)

MVC files for this feature:
    Model      -> app/models/challenge.py              Challenge, Team, TeamChat, ... (ChatRoom is in chat.py)
    Service    -> app/services/challenge_service.py    challenges, activities, leaderboard
                  app/services/team_service.py         teams and the team chat
    Controller -> this file                            URLs under /challenges (+ one WebSocket)
    View       -> app/templates/challenges/            HTML pages; static/js/chat.js for the live chat

Administrators create challenges. Residents form neighbourhood teams, enter them in challenges, tick the activities
they did and talk in their team's chat.

Note: /challenges/new and /challenges/teams are declared before /challenges/{challenge_id}.
"""
from typing import Annotated

from anyio import from_thread
from fastapi import APIRouter, Depends, Form, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.dependencies import AdminUser, DbSession, LoggedInUser, found, require_roles
from app.models import Role, Team, User
from app.models.challenge import MAX_TEAM_SIZE
from app.services import challenge_service as svc
from app.services import pickup_service, team_service
from app.services.chat_service import hub
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(prefix="/challenges", tags=["#17 Challenges"],
                   dependencies=[Depends(require_roles(Role.RESIDENT, Role.ADMINISTRATOR))])
# The chat WebSocket is on its own router: a failed check there closes the socket instead of showing a page.
ws_router = APIRouter(prefix="/challenges", tags=["#17 Challenges"])

Text = Annotated[str, Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load(db, challenge_id: int):
    return found(svc.get_challenge(db, challenge_id), "Challenge")


@router.get("")
def challenges_index(request: Request, db: DbSession, user: LoggedInUser):
    ctx = {"challenges": svc.list_challenges(db), "member": None, "unread": 0}
    if user.role == Role.RESIDENT:
        ctx |= {"member": team_service.membership(db, user), "unread": team_service.unread_count(db, user)}
    return render(request, "challenges/index.html", ctx)


# ---------- Administrator ----------


def _form_page(request, *, challenge=None, form=None, error=None, status_code=200):
    return render(request, "challenges/form.html", {"challenge": challenge, "form": form or {}, "error": error},
                  status_code=status_code)


@router.get("/new")
def challenge_new_page(request: Request, admin: AdminUser):
    return _form_page(request)


@router.post("/new")
def challenge_create(request: Request, db: DbSession, admin: AdminUser, title: Text = "", description: Text = "",
                     start_date: Text = "", end_date: Text = "", activities: Text = ""):
    form = {"title": title, "description": description, "start_date": start_date, "end_date": end_date,
            "activities": activities}
    try:
        challenge = svc.save_challenge(db, None, admin, **form)
    except ServiceError as e:
        return _form_page(request, form=form, error=str(e), status_code=400)
    flash(request, f"Challenge '{challenge.title}' created. Teams can join now.")
    return _go(f"/challenges/{challenge.id}")


# ---------- Teams ----------


def _teams_page(request, db, user, *, zone="", form=None, error=None, status_code=200):
    zones = pickup_service.active_zones(db)
    zone_id = int(zone) if zone.isdigit() else None
    if form is None:
        near = pickup_service.preferred_zone(db, user, zones)
        form = {"name": "", "zone_id": near.id if near else ""}
    ctx = {"teams": team_service.list_teams(db, zone_id), "zones": zones, "zone_id": zone_id, "form": form,
           "error": error, "member": team_service.membership(db, user), "max_size": MAX_TEAM_SIZE}
    return render(request, "challenges/teams.html", ctx, status_code=status_code)


@router.get("/teams")
def teams_page(request: Request, db: DbSession, user: ResidentUser, zone: str = ""):
    return _teams_page(request, db, user, zone=zone)


@router.post("/teams")
def team_create(request: Request, db: DbSession, user: ResidentUser, name: Text = "", zone_id: Text = ""):
    try:
        team = team_service.create_team(db, user, name=name, zone_id=zone_id)
    except ServiceError as e:
        return _teams_page(request, db, user, form={"name": name, "zone_id": zone_id}, error=str(e), status_code=400)
    flash(request, f"Team '{team.name}' is ready. Your neighbours can join it now.")
    return _go("/challenges/teams/my")


@router.post("/teams/leave")
def team_leave(request: Request, db: DbSession, user: ResidentUser):
    try:
        team = team_service.leave_team(db, user)
        flash(request, f"You left '{team.name}'.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go("/challenges/teams")


@router.get("/teams/my")
def my_team_page(request: Request, db: DbSession, user: ResidentUser):
    member = team_service.membership(db, user)
    if member is None:
        return _go("/challenges/teams")
    messages = team_service.recent_messages(db, member.team)
    if messages:
        team_service.mark_read(db, member.team_id, {user.id}, messages[-1].id)
    return render(request, "challenges/team.html", {"team": member.team, "messages": messages})


@router.post("/teams/{team_id}/join")
def team_join(request: Request, db: DbSession, user: ResidentUser, team_id: int):
    try:
        team = team_service.join_team(db, user, team_id)
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go("/challenges/teams")
    flash(request, f"Welcome to '{team.name}'!")
    return _go("/challenges/teams/my")


# ---------- Team chat ----------


def _save_message(team_id: int, user_id: int, text: str) -> tuple[dict, set[int]]:
    """Returns (what to send, who may receive it)."""
    with SessionLocal() as db:
        try:
            message = team_service.post_message(db, db.get(Team, team_id), db.get(User, user_id), text)
        except ServiceError as e:
            return {"type": "error", "message": str(e)}, set()
        members = team_service.member_ids(db, team_id)
        # Members who have the chat open see it right away.
        team_service.mark_read(db, team_id, members & hub.online(message.room_id), message.id)
        return {"type": "message", "room_id": message.room_id, **message.to_dict()}, members


@router.post("/teams/{team_id}/chat")
def chat_post(request: Request, user: ResidentUser, team_id: int, text: Text = ""):
    """Sends a message without JavaScript (the page normally uses the WebSocket below)."""
    reply, members = _save_message(team_id, user.id, text)
    if reply["type"] == "error":
        flash(request, reply["message"], "danger")
    else:
        from_thread.run(hub.broadcast, reply["room_id"], reply, members)
    return _go("/challenges/teams/my#chat")


def _ws_room(team_id: int, user_id: int) -> int | None:
    """Room id if this user is a member of the team, else None."""
    with SessionLocal() as db:
        user = db.get(User, user_id)
        member = team_service.membership(db, user) if user else None
        return member.team.chat.id if member and member.team_id == team_id else None


@ws_router.websocket("/teams/{team_id}/chat/ws")
async def chat_socket(websocket: WebSocket, team_id: int):
    user = getattr(websocket.state, "user", None)  # set from the login cookie by load_current_user
    room_id = await run_in_threadpool(_ws_room, team_id, user.id) if user else None
    if room_id is None:
        await websocket.close(code=1008)  # policy violation: not logged in or not in this team
        return
    user_id = user.id
    await websocket.accept()
    hub.join(room_id, websocket, user_id)
    try:
        while True:
            try:
                data = await websocket.receive_json()
            except ValueError:
                await websocket.send_json({"type": "error", "message": "Messages must be JSON."})
                continue
            text = data.get("text") if isinstance(data, dict) else None
            reply, members = await run_in_threadpool(_save_message, team_id, user_id, text if isinstance(text, str) else "")
            if reply["type"] == "error":
                await websocket.send_json(reply)
            else:
                await hub.broadcast(room_id, reply, members)  # not to someone who left but still has the page open
    except WebSocketDisconnect:
        pass
    finally:
        hub.leave(room_id, websocket)


# ---------- One challenge ----------


@router.get("/{challenge_id}")
def challenge_page(request: Request, db: DbSession, user: LoggedInUser, challenge_id: int):
    challenge = _load(db, challenge_id)
    member = team_service.membership(db, user) if user.role == Role.RESIDENT else None
    ctx = {"challenge": challenge, "state": challenge.state(), "leaderboard": challenge.get_leaderboard(),
           "member": member, "mine": svc.participation_of(challenge, member.team_id) if member else None,
           "done": svc.done_by(challenge, user)}
    return render(request, "challenges/detail.html", ctx)


@router.get("/{challenge_id}/edit")
def challenge_edit_page(request: Request, db: DbSession, admin: AdminUser, challenge_id: int):
    c = _load(db, challenge_id)
    form = {"title": c.title, "description": c.description or "", "start_date": c.start_date.isoformat(),
            "end_date": c.end_date.isoformat(), "activities": "\n".join(a.title for a in c.activities)}
    return _form_page(request, challenge=c, form=form)


@router.post("/{challenge_id}/edit")
def challenge_edit(request: Request, db: DbSession, admin: AdminUser, challenge_id: int, title: Text = "",
                   description: Text = "", start_date: Text = "", end_date: Text = "", activities: Text = ""):
    challenge = _load(db, challenge_id)
    form = {"title": title, "description": description, "start_date": start_date, "end_date": end_date,
            "activities": activities}
    try:
        svc.save_challenge(db, challenge, admin, **form)
    except ServiceError as e:
        return _form_page(request, challenge=challenge, form=form, error=str(e), status_code=400)
    flash(request, "Challenge updated.")
    return _go(f"/challenges/{challenge.id}")


def _action(request, db, challenge_id: int, action, message: str, *, category="success", back=None):
    """Load the challenge, run action(challenge), show the result and go back."""
    challenge = _load(db, challenge_id)
    try:
        action(challenge)
        flash(request, message, category)
    except ServiceError as e:
        flash(request, str(e), "danger")
        back = None
    return _go(back or f"/challenges/{challenge_id}")


@router.post("/{challenge_id}/cancel")
def challenge_cancel(request: Request, db: DbSession, admin: AdminUser, challenge_id: int):
    return _action(request, db, challenge_id, lambda c: svc.cancel_challenge(db, c), "Challenge cancelled.", category="info")


@router.post("/{challenge_id}/delete")
def challenge_delete(request: Request, db: DbSession, admin: AdminUser, challenge_id: int):
    return _action(request, db, challenge_id, lambda c: svc.delete_challenge(db, c), "Challenge deleted.",
                   category="info", back="/challenges")


@router.post("/{challenge_id}/join")
def challenge_join(request: Request, db: DbSession, user: ResidentUser, challenge_id: int):
    return _action(request, db, challenge_id, lambda c: svc.join(db, c, user), "Your team takes part. Good luck!")


@router.post("/{challenge_id}/activities/{activity_id}/complete")
def activity_complete(request: Request, db: DbSession, user: ResidentUser, challenge_id: int, activity_id: int):
    return _action(request, db, challenge_id, lambda c: svc.complete_activity(db, c, user, activity_id),
                   "Well done! It counts for your team.")


@router.post("/{challenge_id}/activities/{activity_id}/undo")
def activity_undo(request: Request, db: DbSession, user: ResidentUser, challenge_id: int, activity_id: int):
    return _action(request, db, challenge_id, lambda c: svc.undo_activity(db, c, user, activity_id),
                   "Activity unticked.", category="info")

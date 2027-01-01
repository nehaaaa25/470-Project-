"""Feature #8: Collector Assignment & Collection Round Management (owner: Esha)

MVC files for this feature:
    Model      -> app/models/round.py             CollectionRound, CollectionStop
    Service    -> app/services/round_service.py   rules (assigning, answering, outcomes, closing)
    Controller -> this file                       URLs under /rounds
    View       -> app/templates/rounds/           HTML pages

Managers and administrators assign scheduled pickups to collectors, day by day. Collectors accept or refuse
them, work through the round sheet and close the round when every stop has an outcome.
"""
from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, StaffUser, found, require_roles
from app.models import Role, StopOutcome, User
from app.services import plan_service
from app.services import round_service as svc
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/rounds",
    tags=["#8 Collection rounds"],
    dependencies=[Depends(require_roles(Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
Ids = Annotated[list[int], Form()]
CollectorUser = Annotated[User, Depends(require_roles(Role.COLLECTOR))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _parse_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return date.today()


def _load_round(db, round_id: int, user: User):
    round_ = found(svc.get_round(db, round_id), "Round")
    if not svc.can_view(user, round_):
        raise HTTPException(status_code=403, detail="You can only open your own rounds.")
    return round_


@router.get("")
def rounds_index(request: Request, db: DbSession, user: LoggedInUser, day: str = ""):
    if user.role == Role.COLLECTOR:
        ctx = {"open_rounds": svc.rounds_of(db, user), "closed_rounds": svc.rounds_of(db, user, closed=True, limit=20)}
        return render(request, "rounds/mine.html", ctx)
    plan_service.sync_all(db)  # unpaid plans pause their pickups, so those are not offered here
    shown = _parse_day(day)
    ctx = {
        "day": shown, "previous_day": shown - timedelta(days=1), "next_day": shown + timedelta(days=1),
        "past": shown < date.today(), "bookings": svc.unassigned_bookings(db, shown),
        "collectors": svc.assignable_collectors(db), "rounds": svc.rounds_on(db, shown),
    }
    return render(request, "rounds/assign.html", ctx)


@router.post("/assign")
def assign(request: Request, db: DbSession, manager: StaffUser, day: Text = "", collector_id: Text = "",
           booking_ids: Ids = []):
    chosen_day = _parse_day(day)
    try:
        round_ = svc.assign(db, manager, collector_id=collector_id, booking_ids=booking_ids, day=chosen_day)
        flash(request, f"{len(set(booking_ids))} pickup(s) assigned to {round_.collector.name}.")
        if outside := svc.outside_zones(round_, booking_ids):
            flash(request, f"{outside} of them are outside the zones {round_.collector.name} serves.", "warning")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/rounds?day={chosen_day.isoformat()}")


@router.get("/{round_id}")
def round_sheet(request: Request, db: DbSession, user: LoggedInUser, round_id: int):
    round_ = _load_round(db, round_id, user)
    return render(request, "rounds/sheet.html", {
        "round": round_, "own": round_.collector_id == user.id, "outcomes": list(StopOutcome),
        "started": round_.round_date <= date.today(),
    })


@router.post("/{round_id}/close")
def close(request: Request, db: DbSession, user: LoggedInUser, round_id: int):
    round_ = _load_round(db, round_id, user)
    try:
        svc.close_round(db, round_, user)
        flash(request, "Round closed.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/rounds/{round_id}")


@router.post("/{round_id}/accept-all")
def accept_all(request: Request, db: DbSession, user: CollectorUser, round_id: int):
    round_ = _load_round(db, round_id, user)
    try:
        flash(request, f"{svc.accept_all(db, round_, user)} stop(s) accepted.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/rounds/{round_id}")


@router.post("/{round_id}/stops/{stop_id}/answer")
def answer(request: Request, db: DbSession, user: CollectorUser, round_id: int, stop_id: int, choice: Text = "",
           reason: Text = ""):
    round_ = _load_round(db, round_id, user)
    if choice not in ("accept", "refuse"):
        raise HTTPException(status_code=400, detail="Choose accept or refuse.")
    try:
        svc.answer(db, round_, user, stop_id, accept=choice == "accept", reason=reason)
        flash(request, "Stop accepted." if choice == "accept" else "Stop refused. A manager will assign it again.",
              "success" if choice == "accept" else "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/rounds/{round_id}#stop-{stop_id}")


@router.post("/{round_id}/stops/{stop_id}/outcome")
def outcome(request: Request, db: DbSession, user: CollectorUser, round_id: int, stop_id: int, outcome: Text = "",
            note: Text = ""):
    round_ = _load_round(db, round_id, user)
    try:
        stop = svc.record_outcome(db, round_, user, stop_id, outcome=outcome, note=note)
        flash(request, f"Stop {stop.sequence_no} marked as {stop.outcome}.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/rounds/{round_id}#stop-{stop_id}")


@router.post("/{round_id}/stops/{stop_id}/remove")
def remove_stop(request: Request, db: DbSession, manager: StaffUser, round_id: int, stop_id: int):
    round_ = _load_round(db, round_id, manager)
    day = round_.round_date
    try:
        kept = svc.remove_stop(db, round_, stop_id)
        flash(request, "Stop removed. The pickup is back on the list to assign.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
        kept = True
    return _go(f"/rounds/{round_id}" if kept else f"/rounds?day={day.isoformat()}")

"""Feature #11: Weighed Waste Handover & Quality Inspection (owner: Nowrin)

MVC files for this feature:
    Model      -> app/models/handover.py            HandoverEvent (the handover itself is CollectionRecord in history.py)
    Service    -> app/services/handover_service.py  rules (confirm, dispute, answer a dispute, log)
    Controller -> this file                         URLs under /handovers
    View       -> app/templates/handovers/          HTML pages

Collectors record the weights and quality of a pickup on the form of #15 (/history/record). Here the resident checks
them and confirms or disputes, and the collector or a manager answers a dispute.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, found, require_roles
from app.models import HandoverStatus, QualityStatus, Role, User
from app.services import handover_service as svc
from app.services import material_service
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/handovers",
    tags=["#11 Waste handovers"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]
AnswerUser = Annotated[User, Depends(require_roles(Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR))]


def _go(record_id: int) -> RedirectResponse:
    return RedirectResponse(f"/handovers/{record_id}", status_code=303)


def _load(db, record_id: int, user: User):
    record = found(svc.get_handover(db, record_id), "Handover")
    if not svc.can_view(user, record):
        raise HTTPException(status_code=403, detail="You can only open your own handovers.")
    return record


def _review_page(request: Request, db, user: User, record, *, form: dict | None = None, error: str | None = None):
    """`form` holds what was typed into the dispute or answer form when it had a mistake."""
    return render(request, "handovers/review.html", {
        "record": record,
        "own": user.role == Role.RESIDENT,
        "can_answer": svc.can_answer(user, record),
        "version": svc.version_of(record),
        "qualities": list(QualityStatus),
        "materials": material_service.list_categories(db),
        "form": form or {},
        "error": error,
    }, status_code=400 if error else 200)


@router.get("")
def handovers_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    status = status if status in {s.value for s in HandoverStatus} else ""
    return render(request, "handovers/index.html", {
        "handovers": svc.list_handovers(db, user, status=status), "counts": svc.count_by_status(db, user),
        "statuses": list(HandoverStatus), "status": status, "own": user.role == Role.RESIDENT,
    })


@router.get("/{record_id}")
def handover_review(request: Request, db: DbSession, user: LoggedInUser, record_id: int):
    return _review_page(request, db, user, _load(db, record_id, user))


@router.post("/{record_id}/confirm")
def handover_confirm(request: Request, db: DbSession, resident: ResidentUser, record_id: int, version: Text = ""):
    record = _load(db, record_id, resident)
    try:
        svc.confirm(db, record, resident, version=version)
        flash(request, f"Thank you. Handover #{record_id} is confirmed.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(record_id)


@router.post("/{record_id}/dispute")
def handover_dispute(request: Request, db: DbSession, resident: ResidentUser, record_id: int, reason: Text = ""):
    record = _load(db, record_id, resident)
    try:
        svc.dispute(db, record, resident, reason=reason)
    except ServiceError as e:
        return _review_page(request, db, resident, _load(db, record_id, resident), form={"reason": reason}, error=str(e))
    flash(request, f"Your dispute of handover #{record_id} was sent. You will see the answer here.")
    return _go(record_id)


@router.post("/{record_id}/answer")
async def handover_answer(request: Request, db: DbSession, actor: AnswerUser, record_id: int):
    record = _load(db, record_id, actor)
    form = {key: str(value) for key, value in (await request.form()).items()}

    def result(suffix) -> dict:
        return {"weight_kg": form.get(f"weight_{suffix}", ""), "quality_status": form.get(f"quality_{suffix}", ""),
                "quality_note": form.get(f"note_{suffix}", "")}

    items = {i.id: result(i.id) | {"remove": f"remove_{i.id}" in form} for i in record.items if f"weight_{i.id}" in form}
    added = result("new") | {"material_id": form.get("material_new", "")}
    try:
        corrected = svc.answer_dispute(db, record, actor, note=form.get("answer", ""), items=items, added=added)
    except ServiceError as e:
        return _review_page(request, db, actor, _load(db, record_id, actor), form=form, error=str(e))
    flash(request, f"Handover #{record_id} was {'corrected' if corrected else 'explained'} and sent back to the resident.")
    return _go(record_id)

"""Feature #12: Waste Batch Transfer & Centre Acceptance (owner: Nowrin)

MVC files for this feature:
    Model      -> app/models/batch.py              WasteBatch, BatchInspection, PortionDecision
    Service    -> app/services/batch_service.py    rules (what can be batched, transfer, inspection)
    Controller -> this file                        URLs under /batches
    View       -> app/templates/batches/           HTML pages

Collectors group collected materials into a batch and transfer it to a centre. The centre weighs the batch and accepts
or rejects each portion. Managers and administrators can do both.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, found, require_roles
from app.models import BatchStatus, Role, User
from app.services import batch_service as svc
from app.services import dropoff_service
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/batches",
    tags=["#12 Waste batches"],
    dependencies=[Depends(require_roles(Role.COLLECTOR, Role.CENTRE_STAFF, Role.MANAGER, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
Ids = Annotated[list[str], Form()]
BatchUser = Annotated[User, Depends(require_roles(Role.COLLECTOR, Role.MANAGER, Role.ADMINISTRATOR))]
CentreUser = Annotated[User, Depends(require_roles(Role.CENTRE_STAFF, Role.MANAGER, Role.ADMINISTRATOR))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load(db, batch_id: int, user: User):
    batch = found(svc.get_batch(db, batch_id), "Batch")
    if not svc.can_view(db, user, batch):
        raise HTTPException(status_code=403, detail="You can only open your own batches.")
    return batch


@router.get("")
def batches_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    status = status if status in {s.value for s in BatchStatus} else ""
    is_staff = user.role == Role.CENTRE_STAFF
    return render(request, "batches/index.html", {
        "batches": svc.list_batches(db, user, status=status), "counts": svc.count_by_status(db, user),
        "statuses": [s for s in BatchStatus if not (is_staff and s == BatchStatus.OPEN)], "status": status,
        "can_create": not is_staff, "no_centre": is_staff and user.centre_id is None,
    })


# ---------- Collector: build and transfer ----------


def _create_page(request: Request, db, user: User, *, centre_id: str = "", chosen=(), error: str | None = None):
    centres = dropoff_service.active_centres(db)
    centre = next((c for c in centres if str(c.id) == centre_id), None)
    return render(request, "batches/create.html", {
        "centres": centres, "centre": centre, "waiting": svc.waiting_items(db, user),
        "items": svc.waiting_items(db, user, centre) if centre else [], "chosen": set(chosen), "error": error,
    }, status_code=400 if error else 200)


@router.get("/new")
def batch_new(request: Request, db: DbSession, user: BatchUser, centre: str = ""):
    return _create_page(request, db, user, centre_id=centre)


@router.post("/new")
def batch_create(request: Request, db: DbSession, user: BatchUser, centre_id: Text = "", item_ids: Ids = []):
    try:
        batch = svc.create_batch(db, user, centre_id=centre_id, item_ids=item_ids)
    except ServiceError as e:
        return _create_page(request, db, user, centre_id=centre_id, chosen=item_ids, error=str(e))
    flash(request, f"Batch #{batch.id} created. Transfer it when it leaves for {batch.centre.name}.")
    return _go(f"/batches/{batch.id}")


def _change(request: Request, db, user: User, batch_id: int, action, message: str, *, to: str | None = None):
    """Run one change of an open batch and show how it went."""
    batch = _load(db, batch_id, user)
    try:
        action(batch)
        flash(request, message)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
        to = None
    return _go(to or f"/batches/{batch_id}")


@router.post("/{batch_id}/items")
def batch_add_items(request: Request, db: DbSession, user: BatchUser, batch_id: int, item_ids: Ids = []):
    return _change(request, db, user, batch_id, lambda b: svc.add_items(db, b, user, item_ids=item_ids),
                   "Added to the batch.")


@router.post("/{batch_id}/items/{item_id}/remove")
def batch_remove_item(request: Request, db: DbSession, user: BatchUser, batch_id: int, item_id: int):
    return _change(request, db, user, batch_id, lambda b: svc.remove_item(db, b, user, item_id=item_id),
                   "Removed from the batch.")


@router.post("/{batch_id}/delete")
def batch_delete(request: Request, db: DbSession, user: BatchUser, batch_id: int):
    return _change(request, db, user, batch_id, lambda b: svc.delete_batch(db, b, user),
                   f"Batch #{batch_id} deleted. Its materials can be batched again.", to="/batches")


@router.post("/{batch_id}/transfer")
def batch_transfer(request: Request, db: DbSession, user: BatchUser, batch_id: int):
    return _change(request, db, user, batch_id, lambda b: svc.transfer(db, b, user),
                   f"Batch #{batch_id} is on its way. The centre will weigh and inspect it.")


# ---------- One batch: contents, inspection and records ----------


def _batch_page(request: Request, db, user: User, batch, *, form: dict | None = None, error: str | None = None):
    """`form` holds what was typed into the inspection form when it had a mistake."""
    can_edit = batch.is_open and svc.can_edit(user, batch)
    return render(request, "batches/inspect.html", {
        "batch": batch, "can_edit": can_edit, "can_inspect": batch.is_in_transit and svc.can_inspect(user, batch),
        "waiting": svc.waiting_items(db, user, batch.centre) if can_edit else [], "form": form or {}, "error": error,
    }, status_code=400 if error else 200)


@router.get("/{batch_id}")
def batch_detail(request: Request, db: DbSession, user: LoggedInUser, batch_id: int):
    return _batch_page(request, db, user, _load(db, batch_id, user))


@router.post("/{batch_id}/inspect")
async def batch_inspect(request: Request, db: DbSession, user: CentreUser, batch_id: int):
    batch = _load(db, batch_id, user)
    form = {key: str(value) for key, value in (await request.form()).items()}
    portions = {i.id: {"decision": form.get(f"decision_{i.id}", ""), "accepted_kg": form.get(f"accepted_{i.id}", ""),
                       "reason": form.get(f"reason_{i.id}", "")} for i in batch.items}
    try:
        inspection = svc.inspect(db, batch, user, measured_weight_kg=form.get("measured_weight_kg", ""),
                                 discrepancy_reason=form.get("discrepancy_reason", ""), portions=portions)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        return _batch_page(request, db, user, _load(db, batch_id, user), form=form, error=str(e))
    flash(request, f"Batch #{batch_id} inspected: {inspection.accepted_weight_kg:.2f} kg accepted.")
    return _go(f"/batches/{batch_id}")

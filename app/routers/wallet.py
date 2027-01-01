"""Feature #19: Eco-Points Wallet & Dispute Management (owner: Rifa)

MVC files for this feature:
    Model      -> app/models/wallet.py           EcoPointsWallet, PointsEntry, PointsDispute, AuditLog
    Service    -> app/services/points_service.py rules (pending vs issued balance, disputes, audit log)
    Controller -> this file                      URLs under /wallet
    View       -> app/templates/wallet/          HTML pages

Residents view their eco-points wallet (pending vs officially issued points), browse
their points history, and submit disputes against incorrect entries.
Administrators review and resolve/reject disputes, issue pending entries, reverse
entries, make manual adjustments, and view the full audit log.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from app.dependencies import AdminUser, DbSession, LoggedInUser, found, require_roles
from app.models import DisputeStatus, PointsEntryStatus, Resident, Role, User
from app.services import points_service as svc
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/wallet",
    tags=["#19 Eco-points wallet & disputes"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
Checkbox = Annotated[bool, Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load_dispute(db, dispute_id: int, user: User):
    dispute = found(svc.get_dispute(db, dispute_id), "Points dispute")
    if not svc.can_view_dispute(user, dispute):
        raise HTTPException(status_code=403, detail="You can only view your own disputes.")
    return dispute


def _entry_options(entries) -> list[tuple[int, str]]:
    return [
        (
            e.id,
            f"#{e.id} · {e.points:+d} pts ({e.status}) · {e.description}",
        )
        for e in entries
    ]


# ---------- Main wallet page ----------


@router.get("")
def wallet_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    if user.role == Role.ADMINISTRATOR:
        rows = svc.list_residents_with_wallets(db)
        counts = svc.count_disputes_by_status(db)
        recent_logs = svc.list_audit_logs(db)[:10]
        return render(
            request,
            "wallet/admin.html",
            {"rows": rows, "counts": counts, "recent_logs": recent_logs},
        )

    wallet = svc.get_or_create_wallet(db, user)
    valid_statuses = {s.value for s in PointsEntryStatus}
    status = status if status in valid_statuses else ""
    entries = [e for e in wallet.entries if not status or e.status == status]
    dispute_counts = svc.count_disputes_by_status(db, resident=user)
    return render(
        request,
        "wallet/index.html",
        {
            "wallet": wallet,
            "entries": entries,
            "status": status,
            "dispute_counts": dispute_counts,
        },
    )


# ---------- Disputes list & creation ----------


@router.get("/disputes")
def disputes_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    status = status if status in {s.value for s in DisputeStatus} else ""
    if user.role == Role.ADMINISTRATOR:
        ctx = {
            "disputes": svc.list_disputes(db, status=status),
            "counts": svc.count_disputes_by_status(db),
            "status": status,
            "reviewer": True,
        }
    else:
        ctx = {
            "disputes": svc.list_disputes(db, resident=user, status=status),
            "counts": svc.count_disputes_by_status(db, resident=user),
            "status": status,
            "reviewer": False,
        }
    return render(request, "wallet/disputes.html", ctx)


@router.get("/disputes/new")
def dispute_new_page(request: Request, db: DbSession, user: ResidentUser, entry_id: int | None = None):
    error = None
    selected_entry = None
    if entry_id is not None:
        selected_entry = found(svc.get_entry(db, entry_id), "Points entry")
        try:
            svc.check_entry_for_dispute(selected_entry, user)
        except PermissionError as e:
            raise HTTPException(status_code=403, detail=str(e))
        except ServiceError as e:
            error = str(e)
            selected_entry = None

    entries = svc.disputable_entries(db, user)
    form = {
        "entry_id": str(selected_entry.id) if selected_entry else (str(entries[0].id) if entries else ""),
        "expected_points": "",
        "reason": "",
    }
    return render(
        request,
        "wallet/dispute_new.html",
        {
            "form": form,
            "entries": entries,
            "entry_options": _entry_options(entries),
            "error": error,
        },
    )


@router.post("/disputes/new")
def dispute_create(
    request: Request,
    db: DbSession,
    user: ResidentUser,
    entry_id: Text = "",
    expected_points: Text = "",
    reason: Text = "",
):
    form = {"entry_id": entry_id, "expected_points": expected_points, "reason": reason}
    try:
        dispute = svc.submit_dispute(db, user, entry_id=entry_id, expected_points=expected_points, reason=reason)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        entries = svc.disputable_entries(db, user)
        return render(
            request,
            "wallet/dispute_new.html",
            {"form": form, "entries": entries, "entry_options": _entry_options(entries), "error": str(e)},
            status_code=400,
        )

    flash(request, f"Dispute #{dispute.id} submitted. An administrator will review it soon.")
    return _go(f"/wallet/disputes/{dispute.id}")


@router.get("/disputes/{dispute_id}")
def dispute_detail(request: Request, db: DbSession, user: LoggedInUser, dispute_id: int):
    dispute = _load_dispute(db, dispute_id, user)
    logs = svc.list_audit_logs(db, dispute_id=dispute.id)
    suggested_delta = ""
    if dispute.expected_points is not None:
        suggested_delta = str(dispute.expected_points - dispute.entry.points)
    return render(
        request,
        "wallet/dispute_detail.html",
        {
            "dispute": dispute,
            "reviewer": user.role == Role.ADMINISTRATOR,
            "logs": logs,
            "suggested_delta": suggested_delta,
        },
    )


@router.post("/disputes/{dispute_id}/resolve")
def dispute_resolve(
    request: Request,
    db: DbSession,
    admin: AdminUser,
    dispute_id: int,
    adjustment_points: Text = "0",
    issue_pending: Checkbox = False,
    note: Text = "",
):
    dispute = _load_dispute(db, dispute_id, admin)
    try:
        svc.resolve_dispute(
            db,
            dispute,
            admin,
            adjustment_points=adjustment_points,
            issue_pending=issue_pending,
            note=note,
        )
        flash(request, f"Dispute #{dispute.id} resolved and recorded in the audit log.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/wallet/disputes/{dispute.id}")


@router.post("/disputes/{dispute_id}/reject")
def dispute_reject(
    request: Request, db: DbSession, admin: AdminUser, dispute_id: int, note: Text = ""
):
    dispute = _load_dispute(db, dispute_id, admin)
    try:
        svc.reject_dispute(db, dispute, admin, note=note)
        flash(request, f"Dispute #{dispute.id} rejected and recorded in the audit log.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/wallet/disputes/{dispute.id}")


@router.post("/disputes/{dispute_id}/cancel")
def dispute_cancel(request: Request, db: DbSession, user: ResidentUser, dispute_id: int):
    dispute = _load_dispute(db, dispute_id, user)
    try:
        svc.cancel_dispute(db, dispute, user)
        flash(request, f"Dispute #{dispute.id} cancelled.", "info")
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/wallet/disputes/{dispute.id}")


# ---------- Administrator: resident wallets, adjustments & audit log ----------


@router.get("/audit-log")
def audit_log_page(request: Request, db: DbSession, admin: AdminUser, action: str = ""):
    allowed = {"dispute_resolved", "dispute_rejected", "manual_adjustment", "entry_issued", "entry_reversed",
               "handover_corrected"}
    action = action if action in allowed else ""
    logs = svc.list_audit_logs(db, action=action)
    return render(
        request,
        "wallet/audit_log.html",
        {"logs": logs, "action": action, "actions": sorted(allowed)},
    )


@router.get("/residents/{resident_id}")
def admin_resident_wallet(request: Request, db: DbSession, admin: AdminUser, resident_id: int):
    resident = found(db.get(Resident, resident_id), "Resident")
    wallet = svc.get_or_create_wallet(db, resident)
    logs = svc.list_audit_logs(db, wallet_id=wallet.id)
    return render(
        request,
        "wallet/resident_wallet.html",
        {
            "resident": resident,
            "wallet": wallet,
            "logs": logs,
            "status_options": [(PointsEntryStatus.ISSUED.value, "Officially issued"),
                               (PointsEntryStatus.PENDING.value, "Pending verification")],
            "form": {"status": PointsEntryStatus.ISSUED.value},
        },
    )


@router.post("/residents/{resident_id}/adjust")
def admin_manual_adjust(
    request: Request,
    db: DbSession,
    admin: AdminUser,
    resident_id: int,
    points: Text = "",
    status: Text = "issued",
    description: Text = "",
):
    resident = found(db.get(Resident, resident_id), "Resident")
    wallet = svc.get_or_create_wallet(db, resident)
    try:
        entry = svc.manual_adjustment(db, wallet, admin, points=points, status=status, description=description)
        flash(request, f"Recorded adjustment ({entry.points:+d} pts) and logged to audit trail.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/wallet/residents/{resident_id}")


@router.post("/entries/{entry_id}/issue")
def admin_issue_entry(
    request: Request, db: DbSession, admin: AdminUser, entry_id: int, note: Text = ""
):
    entry = found(svc.get_entry(db, entry_id), "Points entry")
    try:
        svc.issue_entry(db, entry, admin, note=note)
        flash(request, f"Entry #{entry.id} ({entry.points:+d} pts) is now officially issued.")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/wallet/residents/{entry.wallet.resident_id}")


@router.post("/entries/{entry_id}/reverse")
def admin_reverse_entry(
    request: Request, db: DbSession, admin: AdminUser, entry_id: int, reason: Text = ""
):
    entry = found(svc.get_entry(db, entry_id), "Points entry")
    try:
        svc.reverse_entry(db, entry, admin, reason=reason)
        flash(request, f"Entry #{entry.id} reversed and logged to audit trail.", "info")
    except ServiceError as e:
        flash(request, str(e), "danger")
    return _go(f"/wallet/residents/{entry.wallet.resident_id}")

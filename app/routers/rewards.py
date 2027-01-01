"""Feature #16: Reward Shop & Points Redemption (owner: Rifa)

MVC files for this feature:
    Model      -> app/models/redemption.py             Redemption (Reward is in reward.py, the wallet in wallet.py)
    Service    -> app/services/redemption_service.py   rules (points and stock never negative, one-time codes, ...)
    Controller -> this file                            URLs under /rewards
    View       -> app/templates/rewards/               HTML pages

Residents redeem rewards with issued eco-points and get a collection code. The sponsor verifies that code when handing
over the reward, and can add own rewards. Administrators see all redemptions (without the codes).
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from app.dependencies import DbSession, LoggedInUser, require_roles
from app.models import RedemptionStatus, Role, User
from app.services import points_service
from app.services import redemption_service as svc
from app.services.validation import ServiceError
from app.templating import flash, render

router = APIRouter(
    prefix="/rewards",
    tags=["#16 Reward shop"],
    dependencies=[Depends(require_roles(Role.RESIDENT, Role.SPONSOR, Role.ADMINISTRATOR))],
)

Text = Annotated[str, Form()]
ResidentUser = Annotated[User, Depends(require_roles(Role.RESIDENT))]
SponsorUser = Annotated[User, Depends(require_roles(Role.SPONSOR))]


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# ---------- Main page: the shop (residents), handing over (sponsors) or all redemptions (administrators) ----------


def _redemptions_page(request, db, user, *, status="", code="", match=None, error=None, status_code=200):
    status = status if status in list(RedemptionStatus) else ""
    ctx = {"redemptions": svc.list_redemptions(db, user, status=status), "counts": svc.count_by_status(db, user),
           "status": status, "statuses": list(RedemptionStatus), "code": code, "match": match, "error": error}
    return render(request, "rewards/verify.html", ctx, status_code=status_code)


@router.get("")
def rewards_index(request: Request, db: DbSession, user: LoggedInUser, status: str = ""):
    if user.role != Role.RESIDENT:
        return _redemptions_page(request, db, user, status=status)
    ctx = {"rewards": svc.shop_rewards(db), "wallet": points_service.get_or_create_wallet(db, user),
           "ready": svc.count_by_status(db, user)[RedemptionStatus.READY]}
    return render(request, "rewards/shop.html", ctx)


# ---------- Resident ----------


@router.get("/my")
def my_rewards(request: Request, db: DbSession, user: ResidentUser):
    return render(request, "rewards/my_rewards.html", {"redemptions": svc.my_redemptions(db, user)})


@router.post("/{reward_id}/redeem")
def reward_redeem(request: Request, db: DbSession, user: ResidentUser, reward_id: int, cost: Text = "",
                  balance: Text = ""):
    try:
        redemption = svc.redeem(db, user, reward_id=reward_id, seen_cost=cost, seen_balance=balance)
    except ServiceError as e:
        flash(request, str(e), "danger")
        return _go("/rewards")
    flash(request, f"You redeemed '{redemption.reward.name}' for {redemption.points_spent} points. "
                   "Show the collection code below to the sponsor.")
    return _go("/rewards/my")


# ---------- Sponsor ----------


@router.post("/verify")
def code_verify(request: Request, db: DbSession, sponsor: SponsorUser, code: Text = ""):
    """Step 1: check the code and show what to hand over, without using the code up."""
    try:
        match = svc.find_by_code(db, sponsor, code)
    except ServiceError as e:
        return _redemptions_page(request, db, sponsor, code=code, error=str(e), status_code=400)
    return _redemptions_page(request, db, sponsor, code=code, match=match)


@router.post("/collect")
def code_collect(request: Request, db: DbSession, sponsor: SponsorUser, code: Text = ""):
    """Step 2: the reward is handed over, so the code is used up."""
    try:
        redemption = svc.collect(db, sponsor, code=code)
    except ServiceError as e:
        return _redemptions_page(request, db, sponsor, code=code, error=str(e), status_code=400)
    flash(request, f"'{redemption.reward.name}' handed over to {redemption.resident.name}. The code is now used.")
    return _go("/rewards")


@router.get("/new")
def reward_new_page(request: Request, sponsor: SponsorUser):
    return render(request, "rewards/reward_new.html", {"form": {}})


@router.post("/new")
def reward_create(request: Request, db: DbSession, sponsor: SponsorUser, name: Text = "", description: Text = "",
                  points_cost: Text = "", quantity: Text = "", valid_until: Text = ""):
    form = {"name": name, "description": description, "points_cost": points_cost, "quantity": quantity,
            "valid_until": valid_until}
    try:
        reward = svc.add_reward(db, sponsor, **form)
    except ServiceError as e:
        return render(request, "rewards/reward_new.html", {"form": form, "error": str(e)}, status_code=400)
    flash(request, f"'{reward.name}' is now in the Reward Shop with {reward.stock_quantity} in stock.")
    return _go(f"/sponsors/{sponsor.id}#reward-{reward.id}")

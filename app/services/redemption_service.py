"""Business rules for #16 Reward Shop & Points Redemption (owner: Rifa)

Rules:
- The shop shows active rewards of active sponsors that are covered by a currently valid commitment (#20).
- A resident pays with officially issued eco-points only (#19). Redeeming takes the points from the wallet and one unit
  from the stock in the same transaction, so either both happen or neither. Neither can become negative.
- Each redemption gets a unique, one-time collection code, which only the resident (and the sponsor they show it to)
  knows. The sponsor of that reward verifies it at handover; after that it cannot be used again.
- If the price or the balance changed after the shop page was opened, nothing is redeemed. This also stops a double
  click from paying twice.
- Sponsors can add their own rewards with a stock and an end date, which are saved as a commitment (#20).
- Redemptions are never deleted. An administrator can undo one that was not collected yet by reversing its points
  entry in the wallet: the points and the unit go back, and the code stops working (points_service.reverse_entry).

Locking: points_service.lock takes the resident and then the reward, and only then the values are read and checked.
"""
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    PointsEntryType,
    Redemption,
    RedemptionStatus,
    Resident,
    Reward,
    RewardCommitment,
    RewardStatus,
    Role,
    Sponsor,
    User,
)
from app.services import points_service, reward_service
from app.services import validation as v
from app.services.validation import ServiceError

# ---------- Queries ----------


def shop_rewards(db: Session, today: date | None = None) -> list[Reward]:
    """What the shop shows. Sold-out rewards are included, so residents see they exist."""
    today = today or date.today()
    return list(db.scalars(
        select(Reward).join(Reward.sponsor)
        .where(Reward.status == RewardStatus.ACTIVE, Sponsor.is_active.is_(True),
               Reward.commitments.any((RewardCommitment.valid_from <= today) & (RewardCommitment.valid_until >= today)))
        .options(selectinload(Reward.sponsor), selectinload(Reward.commitments))
        .order_by(Reward.points_cost, Reward.name)))


def _redemptions():
    return select(Redemption).options(
        selectinload(Redemption.reward).selectinload(Reward.sponsor), selectinload(Redemption.resident)
    ).order_by(Redemption.id.desc())


def my_redemptions(db: Session, resident: Resident) -> list[Redemption]:
    return list(db.scalars(_redemptions().where(Redemption.resident_id == resident.id)))


def _visible_to(user: User) -> list:
    if user.role == Role.ADMINISTRATOR:
        return []
    if user.role == Role.SPONSOR:
        return [Redemption.reward.has(Reward.sponsor_id == user.id)]
    return [Redemption.resident_id == user.id]


def list_redemptions(db: Session, user: User, *, status: str = "") -> list[Redemption]:
    stmt = _redemptions().where(*_visible_to(user))
    if status:
        stmt = stmt.where(Redemption.status == status)
    return list(db.scalars(stmt))


def count_by_status(db: Session, user: User) -> dict[str, int]:
    counts = {s.value: 0 for s in RedemptionStatus}
    rows = db.execute(select(Redemption.status, func.count()).where(*_visible_to(user)).group_by(Redemption.status))
    counts.update({status: n for status, n in rows})
    return counts


# ---------- Resident: redeem ----------


def _unused_code(db: Session) -> str:
    while True:
        code = Redemption.generate_code()
        if db.scalar(select(Redemption.id).where(Redemption.collection_code == code)) is None:
            return code


def redeem(db: Session, resident: Resident, *, reward_id: int, seen_cost: str, seen_balance: str) -> Redemption:
    """Resident.redeemReward(r). seen_cost and seen_balance are what the shop page showed."""
    cost = v.integer(seen_cost, "Points cost")
    balance = v.integer(seen_balance, "Points balance")
    points_service.get_or_create_wallet(db, resident)
    try:
        points_service.lock(db, resident.id, reward_id=reward_id)
        wallet = points_service.read_wallet(db, resident.id)
        reward = reward_service.read_reward(db, reward_id)
        if reward is None or not reward.sponsor.is_active or (reward.stock_quantity > 0 and not reward.is_available()):
            raise ServiceError("This reward is not available right now.")
        if reward.stock_quantity < 1:
            raise ServiceError(f"'{reward.name}' is out of stock.")
        if reward.points_cost != cost or wallet.issued_balance != balance:
            raise ServiceError("The price or your points balance changed after you opened the shop. Please check both "
                               "and try again. Nothing was redeemed just now.")
        if wallet.issued_balance < reward.points_cost:
            raise ServiceError(f"You need {reward.points_cost} issued points for '{reward.name}', but you have "
                               f"{wallet.issued_balance}. Pending points cannot be spent yet.")
        entry = wallet.debit(reward.points_cost, entry_type=PointsEntryType.REDEEMED,
                             description=f"Reward: {reward.name}")
        reward.decrease_stock()
        redemption = Redemption(resident_id=resident.id, reward=reward, points_entry=entry,
                                points_spent=reward.points_cost, collection_code=_unused_code(db),
                                status=RedemptionStatus.READY.value)
        db.add(redemption)
        db.flush()
        entry.reference = f"REDEMPTION-{redemption.id}"
    except ServiceError:
        db.rollback()  # release the locks
        raise
    db.commit()
    return redemption


# ---------- Sponsor: verify the code and hand over ----------


def find_by_code(db: Session, sponsor: User, code: str) -> Redemption:
    """Sponsor.verifyCollectionCode(code): the redemption that is ready to hand over, or a clear reason why not."""
    clean = "".join(c for c in (code or "").upper() if c.isalnum())
    if not clean:
        raise ServiceError("Collection code is required.")
    redemption = db.scalar(_redemptions().where(Redemption.collection_code == clean, *_visible_to(sponsor))
                           .execution_options(populate_existing=True))
    if redemption is None:
        raise ServiceError("This code does not belong to any of your rewards. Please check it and try again.")
    if redemption.status == RedemptionStatus.COLLECTED:
        raise ServiceError(f"This code was already used on {redemption.collected_at:%d %b %Y at %H:%M}. "
                           "Do not hand over the reward again.")
    if redemption.status == RedemptionStatus.CANCELLED:
        raise ServiceError("This redemption was cancelled, so its code is no longer valid.")
    return redemption


def collect(db: Session, sponsor: User, *, code: str) -> Redemption:
    if sponsor.role != Role.SPONSOR:
        raise PermissionError("Only the sponsor of a reward can hand it over.")
    redemption = find_by_code(db, sponsor, code)
    try:
        points_service.lock(db, redemption.resident_id)
        redemption = find_by_code(db, sponsor, code)  # again: someone may have used it while we waited
    except ServiceError:
        db.rollback()
        raise
    redemption.mark_collected(sponsor)
    db.commit()
    return redemption


# ---------- Sponsor: add a reward with stock ----------


def add_reward(db: Session, sponsor: Sponsor, *, name: str, description: str, points_cost: str, quantity: str,
               valid_until: str, today: date | None = None) -> Reward:
    """Sponsor.addReward()"""
    today = today or date.today()
    units = v.integer(quantity, "Stock", min_value=1, max_value=1_000_000)
    end = v.date_value(valid_until, "Available until")
    if end < today:
        raise ServiceError("'Available until' cannot be in the past.")
    return reward_service.save_reward(
        db, sponsor, None, name=name, description=description, points_cost=points_cost, status=RewardStatus.ACTIVE,
        first_commitment=RewardCommitment(quantity=units, valid_from=today, valid_until=end, note="Added by the sponsor"))

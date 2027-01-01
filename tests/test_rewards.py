"""Feature #16: Reward Shop & Points Redemption, and the handover points that pay for it."""
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select

from app.models import (
    AuditLog,
    BinType,
    CollectionRecord,
    MaterialCategory,
    PointsEntry,
    PointsEntryStatus,
    Redemption,
    RedemptionStatus,
    Reward,
    RewardCommitment,
    Role,
)
from app.services import handover_service, history_service, points_service, redemption_service
from app.services.validation import ServiceError
from tests.conftest import login

TODAY = date.today()


def _reward(db, sponsor, *, name="Jute bag", cost=50, stock=2, start=TODAY, end=TODAY + timedelta(days=30)):
    reward = Reward(name=name, points_cost=cost, stock_quantity=stock)
    reward.commitments = [RewardCommitment(quantity=max(stock, 1), valid_from=start, valid_until=end)]
    sponsor.rewards.append(reward)
    db.commit()
    return reward


def _give(db, resident, points, status=PointsEntryStatus.ISSUED):
    return points_service.award_points(db, resident, points=points, description="Recycling", status=status)


def _balance(db, resident):
    db.expire_all()
    return points_service.get_or_create_wallet(db, resident).issued_balance


def _redeem(client, reward, balance, cost=None):
    return client.post(f"/rewards/{reward.id}/redeem", data={"cost": cost or reward.points_cost, "balance": balance})


@pytest.fixture
def shop(db, make_user):
    """A sponsor with one reward (50 points, 2 in stock) and a resident with 50 points."""
    sponsor, resident = make_user(Role.SPONSOR), make_user(Role.RESIDENT, name="Nadia")
    _give(db, resident, 50)
    return sponsor, resident, _reward(db, sponsor)


def test_redeem_with_exactly_enough_points_and_use_the_code_once(client, db, shop):
    sponsor, resident, reward = shop
    login(client, resident.email)
    assert "Jute bag" in client.get("/rewards").text
    page = _redeem(client, reward, 50).text
    redemption = db.scalar(select(Redemption))
    assert redemption.code_label in page and len(redemption.collection_code) == 10
    assert _balance(db, resident) == 0 and db.get(Reward, reward.id).stock_quantity == 1
    assert "-50" in client.get("/wallet").text and "1" in client.get("/dashboard").text

    login(client, sponsor.email)
    page = client.get("/rewards").text
    assert "Nadia" in page and redemption.collection_code not in page and redemption.code_label not in page
    typed = f" {redemption.code_label.lower()} "
    assert "Valid code: Jute bag" in client.post("/rewards/verify", data={"code": typed}).text
    db.expire_all()
    assert db.get(Redemption, redemption.id).is_ready  # checking alone does not use it up
    assert "handed over to Nadia" in client.post("/rewards/collect", data={"code": typed}).text
    db.expire_all()
    used = db.get(Redemption, redemption.id)
    assert used.status == RedemptionStatus.COLLECTED and used.verified_by_id == sponsor.id and used.collected_at
    for url in ("/rewards/verify", "/rewards/collect"):
        r = client.post(url, data={"code": typed})
        assert r.status_code == 400 and "already used" in r.text


def test_one_point_too_few_and_pending_points(client, db, make_user):
    resident, reward = make_user(Role.RESIDENT), _reward(db, make_user(Role.SPONSOR))
    _give(db, resident, 49)
    _give(db, resident, 100, PointsEntryStatus.PENDING)
    login(client, resident.email)
    assert "1 more points needed" in client.get("/rewards").text
    assert "You need 50 issued points" in _redeem(client, reward, 49).text
    assert _balance(db, resident) == 49 and db.get(Reward, reward.id).stock_quantity == 2
    assert db.scalar(select(Redemption.id)) is None


def test_stock_cannot_go_below_zero(db, make_user, shop):
    _, first, reward = shop
    reward.stock_quantity = 1
    db.commit()
    second = make_user(Role.RESIDENT)
    _give(db, second, 50)
    redemption_service.redeem(db, first, reward_id=reward.id, seen_cost="50", seen_balance="50")
    with pytest.raises(ServiceError, match="out of stock"):
        redemption_service.redeem(db, second, reward_id=reward.id, seen_cost="50", seen_balance="50")
    assert _balance(db, second) == 50 and db.get(Reward, reward.id).stock_quantity == 0


def test_double_click_and_changed_price_redeem_nothing_extra(client, db, shop):
    _, resident, reward = shop
    _give(db, resident, 50)
    login(client, resident.email)
    _redeem(client, reward, 100)
    assert "changed after you opened" in _redeem(client, reward, 100).text
    assert "changed after you opened" in _redeem(client, reward, 50, cost=10).text
    assert _balance(db, resident) == 50 and db.scalar(select(func.count(Redemption.id))) == 1


def test_only_available_rewards(client, db, shop):
    sponsor, resident, reward = shop
    past, future = TODAY - timedelta(days=5), TODAY + timedelta(days=5)
    hidden = [_reward(db, sponsor, name="Expired mug", start=past, end=past),
              _reward(db, sponsor, name="Later mug", start=future, end=future),
              _reward(db, sponsor, name="Paused mug")]
    hidden[2].status = "paused"
    db.commit()
    login(client, resident.email)
    page = client.get("/rewards").text
    assert "Jute bag" in page and "mug" not in page
    for r in hidden:
        assert "not available" in _redeem(client, r, 50).text
    sponsor.is_active = False  # nobody could verify the code
    db.commit()
    assert "Jute bag" not in client.get("/rewards").text
    assert "not available" in _redeem(client, reward, 50).text
    assert _balance(db, resident) == 50


def test_who_can_do_what(client, db, as_role, shop):
    _, resident, reward = shop
    code = redemption_service.redeem(db, resident, reward_id=reward.id, seen_cost="50", seen_balance="50").collection_code
    as_role(Role.SPONSOR)
    r = client.post("/rewards/collect", data={"code": code})
    assert r.status_code == 400 and "does not belong to any of your rewards" in r.text
    assert "Nadia" not in client.get("/rewards").text
    assert _redeem(client, reward, 0).status_code == 403
    as_role(Role.ADMINISTRATOR)
    page = client.get("/rewards").text
    assert "Nadia" in page and code not in page
    assert client.post("/rewards/collect", data={"code": code}).status_code == 403
    as_role(Role.RESIDENT)
    assert code[:5] not in client.get("/rewards/my").text
    assert client.post("/rewards/verify", data={"code": code}).status_code == 403
    assert client.get("/rewards/new").status_code == 403
    as_role(Role.COLLECTOR)
    assert client.get("/rewards").status_code == 403


def test_sponsor_adds_reward_with_stock(client, db, as_role):
    sponsor = as_role(Role.SPONSOR)
    form = {"name": "Mug", "description": "", "points_cost": "30", "quantity": "5", "valid_until": str(TODAY)}
    assert "Stock must be at least 1" in client.post("/rewards/new", data={**form, "quantity": "0"}).text
    assert "in the past" in client.post("/rewards/new", data={**form, "valid_until": str(TODAY - timedelta(days=1))}).text
    assert "Points cost must be at least 1" in client.post("/rewards/new", data={**form, "points_cost": "0"}).text
    assert db.scalar(select(Reward.id)) is None
    assert "now in the Reward Shop with 5 in stock" in client.post("/rewards/new", data=form).text
    reward = db.scalar(select(Reward))
    assert reward.sponsor_id == sponsor.id and reward.is_available() and reward.committed_total == 5
    assert "already has a reward" in client.post("/rewards/new", data=form).text


def test_admin_undoes_a_redemption_until_it_is_collected(client, db, as_role, shop):
    sponsor, resident, reward = shop
    first = redemption_service.redeem(db, resident, reward_id=reward.id, seen_cost="50", seen_balance="50")
    as_role(Role.ADMINISTRATOR)
    undo = f"/wallet/entries/{first.points_entry_id}/reverse"
    client.post(undo, data={"reason": "Ordered by mistake"})
    assert _balance(db, resident) == 50 and db.get(Reward, reward.id).stock_quantity == 2
    assert db.get(Redemption, first.id).status == RedemptionStatus.CANCELLED
    with pytest.raises(ServiceError, match="cancelled"):
        redemption_service.collect(db, sponsor, code=first.collection_code)

    second = redemption_service.redeem(db, resident, reward_id=reward.id, seen_cost="50", seen_balance="50")
    redemption_service.collect(db, sponsor, code=second.collection_code)
    r = client.post(f"/wallet/entries/{second.points_entry_id}/reverse", data={"reason": "Too late"})
    assert "already handed over" in r.text and _balance(db, resident) == 0
    r = client.post(f"/sponsors/{sponsor.id}/rewards/{reward.id}/delete")
    assert "Pause it instead" in r.text and db.get(Reward, reward.id)


# ---------- Points of weighed handovers reach the wallet ----------


@pytest.fixture
def weigh(db, make_user):
    """weigh(resident, kg, points_status) records a handover of plastic worth 10 points per kg."""
    material = MaterialCategory(name="PET", is_recyclable=True, points_per_kg=10,
                                bin_type=BinType(name="Blue", colour="#0000ff"))
    db.add(material)
    db.commit()
    manager = make_user(Role.MANAGER)

    def _weigh(resident, kg, points_status="pending"):
        return history_service.record_collection(
            db, manager, resident_id=resident.id, collected_date=str(TODAY), points_status=points_status,
            items_data=[{"material_id": material.id, "weight_kg": kg}])

    _weigh.manager = manager
    return _weigh


def _correct(db, record, manager, resident, kg):
    handover_service.dispute(db, record, resident, reason="Wrong weight")
    handover_service.answer_dispute(db, record, manager, note="Weighed again", items={
        record.items[0].id: {"weight_kg": str(kg), "quality_status": "properly_sorted"}})


def test_handover_points_become_spendable_when_issued(client, db, make_user, weigh):
    resident = make_user(Role.RESIDENT)
    record = weigh(resident, 5)
    wallet = points_service.get_or_create_wallet(db, resident)
    assert (wallet.pending_balance, wallet.issued_balance) == (50, 0)
    _correct(db, record, weigh.manager, resident, 6)  # a pending entry follows the correction
    login(client, weigh.manager.email)
    client.post(f"/history/records/{record.id}/issue-points")
    assert _balance(db, resident) == 60
    assert db.scalar(select(func.count(PointsEntry.id))) == 1
    assert db.scalar(select(AuditLog.action)) == "entry_issued"


def test_collector_cannot_issue_points(client, db, make_user, weigh):
    resident, collector = make_user(Role.RESIDENT), make_user(Role.COLLECTOR)
    material = db.scalar(select(MaterialCategory))
    login(client, collector.email)
    assert 'name="points_status"' not in client.get("/history/record").text
    client.post("/history/record", data={
        "resident_id": resident.id, "collected_date": str(TODAY), "points_status": "issued",  # a forged form
        "material_id": material.id, "weight_kg": "5", "item_quality": "properly_sorted"})
    record = db.scalar(select(CollectionRecord))
    assert not record.is_points_issued and _balance(db, resident) == 0
    assert client.post(f"/history/records/{record.id}/issue-points").status_code == 403
    login(client, weigh.manager.email)
    assert 'name="points_status"' in client.get("/history/record").text
    client.post(f"/history/records/{record.id}/issue-points")
    assert _balance(db, resident) == 50


def test_issuing_in_the_wallet_also_issues_the_handover(db, make_user, weigh):
    resident, admin = make_user(Role.RESIDENT), make_user(Role.ADMINISTRATOR)
    record = weigh(resident, 5)
    entry = db.scalar(select(PointsEntry))
    handover_service.dispute(db, record, resident, reason="Wrong weight")
    with pytest.raises(ServiceError, match="disputes this handover"):
        points_service.issue_entry(db, entry, admin)
    handover_service.answer_dispute(db, record, weigh.manager, note="It is right")
    points_service.issue_entry(db, entry, admin)
    db.expire_all()
    assert db.get(CollectionRecord, record.id).is_points_issued and _balance(db, resident) == 50


def test_correcting_issued_points_never_makes_the_balance_negative(db, make_user, weigh):
    resident = make_user(Role.RESIDENT)
    record = weigh(resident, 5, "issued")
    _correct(db, record, weigh.manager, resident, 8)
    assert _balance(db, resident) == 80
    points_service.spend_points(db, resident, points=70, description="Spent")
    _correct(db, record, weigh.manager, resident, 2)  # 60 too many, only 10 left
    assert _balance(db, resident) == 0
    assert "50 points could not be taken back" in db.get(CollectionRecord, record.id).events[-1].changes
    _correct(db, record, weigh.manager, resident, 8)  # 70 of the 80 were kept, so only 10 come back
    assert _balance(db, resident) == 10

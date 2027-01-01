"""Feature #17: Community Challenges & Team Chat."""
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app.models import (
    ActivityCompletion,
    BinType,
    Challenge,
    ChallengeActivity,
    ChallengeParticipation,
    ChatMessage,
    CollectionRecord,
    MaterialCategory,
    Role,
    ServiceZone,
    Team,
    TeamChat,
    TeamMember,
)
from app.services import challenge_service, history_service, team_service, zone_service
from app.services.validation import ServiceError
from tests.conftest import login

TODAY = date.today()


def _form(**changes):
    return {"title": "Plastic-Free Week", "description": "No single-use plastic.", "start_date": TODAY.isoformat(),
            "end_date": (TODAY + timedelta(days=6)).isoformat(), "activities": "Reusable bag\nOwn bottle\nNo straws",
            **changes}


@pytest.fixture
def zone(db):
    zone = ServiceZone(name="Mohakhali", is_active=True)
    db.add(zone)
    db.commit()
    return zone


@pytest.fixture
def people(db, make_user, zone):
    """Two teams: Green (Nadia, Omar) and Blue (Priya). Sam has no team. One challenge that runs now."""
    admin = make_user(Role.ADMINISTRATOR)
    nadia, omar, priya, sam = (make_user(Role.RESIDENT, name=n) for n in ("Nadia", "Omar", "Priya", "Sam"))
    green = team_service.create_team(db, nadia, name="Green", zone_id=str(zone.id))
    team_service.join_team(db, omar, green.id)
    blue = team_service.create_team(db, priya, name="Blue", zone_id=str(zone.id))
    challenge = challenge_service.save_challenge(db, None, admin, **_form())
    return {"admin": admin, "nadia": nadia, "omar": omar, "priya": priya, "sam": sam, "green": green, "blue": blue,
            "challenge": challenge}


def _fresh(db, people) -> Challenge:
    db.expire_all()
    return challenge_service.get_challenge(db, people["challenge"].id)


def _complete(db, people, who, *numbers):
    challenge = _fresh(db, people)
    for n in numbers:
        challenge_service.complete_activity(db, challenge, people[who], challenge.activities[n].id)


def _enter_both(db, people):
    for who in ("nadia", "priya"):
        challenge_service.join(db, _fresh(db, people), people[who])


def _board(db, people):
    return [(rank, p.team.name) for rank, p in _fresh(db, people).get_leaderboard()]


# ---------- T17: leaderboard ----------


def test_leaderboard_counts_activities_not_weight(client, db, people):
    _enter_both(db, people)
    plastic = MaterialCategory(name="Plastic", bin_type=BinType(name="Blue", colour="#0000ff"))
    db.add(plastic)
    db.commit()
    for who, kg in (("priya", "500"), ("nadia", "1")):
        history_service.record_collection(db, people["admin"], resident_id=people[who].id, collected_date=str(TODAY),
                                          items_data=[{"material_id": plastic.id, "weight_kg": kg}])
    assert db.scalar(select(func.count(CollectionRecord.id))) == 2
    _complete(db, people, "nadia", 0, 1)
    _complete(db, people, "priya", 0)
    assert _board(db, people) == [(1, "Green"), (2, "Blue")]

    login(client, people["priya"].email)
    page = client.get(f"/challenges/{people['challenge'].id}").text
    assert page.index("<td>Green") < page.index("<td>Blue") and "500 kg" not in page and "500.0" not in page


def test_equal_activities_are_ranked_by_members_taking_part_and_ties_share_a_rank(db, people):
    _enter_both(db, people)
    assert _board(db, people) == [(1, "Blue"), (1, "Green")]
    _complete(db, people, "priya", 0, 1)
    _complete(db, people, "nadia", 0)
    _complete(db, people, "omar", 0)
    assert _board(db, people) == [(1, "Green"), (2, "Blue")]


# ---------- Activities ----------


def test_join_complete_and_undo_through_the_pages(client, db, people):
    challenge = people["challenge"]
    url, first = f"/challenges/{challenge.id}", challenge.activities[0].id
    login(client, people["omar"].email)
    assert "does not take part" in client.post(f"{url}/activities/{first}/complete").text
    assert "Your team takes part" in client.post(f"{url}/join").text
    assert "already takes part" in client.post(f"{url}/join").text
    assert "Well done" in client.post(f"{url}/activities/{first}/complete").text
    assert "already completed" in client.post(f"{url}/activities/{first}/complete").text
    assert "not part of the challenge" in client.post(f"{url}/activities/9999/complete").text
    assert db.scalar(select(func.count(ActivityCompletion.id))) == 1
    assert "unticked" in client.post(f"{url}/activities/{first}/undo").text
    assert "have not completed" in client.post(f"{url}/activities/{first}/undo").text
    assert db.scalar(select(func.count(ActivityCompletion.id))) == 0

    login(client, people["sam"].email)
    assert "Join or start a team first" in client.post(f"{url}/join").text


def test_changing_team_does_not_count_an_activity_twice(db, people):
    _enter_both(db, people)
    _complete(db, people, "omar", 0)
    team_service.leave_team(db, people["omar"])
    team_service.join_team(db, people["omar"], people["blue"].id)
    with pytest.raises(ServiceError, match="already completed"):
        _complete(db, people, "omar", 0)
    _complete(db, people, "omar", 1)
    scores = {p.team.name: p.activities_completed for p in _fresh(db, people).participations}
    assert scores == {"Green": 1, "Blue": 1}


@pytest.mark.parametrize("start, end, state", [(1, 5, "upcoming"), (-5, -1, "finished"), (0, 0, "active"),
                                               (-3, 0, "active")])
def test_activities_only_count_while_the_challenge_runs(db, people, start, end, state):
    _enter_both(db, people)
    challenge = _fresh(db, people)
    challenge.start_date, challenge.end_date = TODAY + timedelta(days=start), TODAY + timedelta(days=end)
    db.commit()
    assert challenge.state() == state
    if state == "active":
        _complete(db, people, "nadia", 0)
    else:
        with pytest.raises(ServiceError, match="while the challenge is running"):
            _complete(db, people, "nadia", 0)


def test_finished_and_cancelled_challenges_take_no_new_teams(db, people):
    challenge = _fresh(db, people)
    challenge.start_date = challenge.end_date = TODAY - timedelta(days=1)
    db.commit()
    with pytest.raises(ServiceError, match="finished"):
        challenge_service.join(db, challenge, people["nadia"])
    challenge.end_date = TODAY
    db.commit()
    challenge_service.cancel_challenge(db, challenge)
    with pytest.raises(ServiceError, match="cancelled"):
        challenge_service.join(db, challenge, people["nadia"])
    with pytest.raises(ServiceError, match="already cancelled"):
        challenge_service.cancel_challenge(db, challenge)


# ---------- Administrator ----------


def test_admin_creates_edits_and_deletes(client, db, people):
    login(client, people["admin"].email)
    page = client.post("/challenges/new", data=_form(title="Zero Waste", activities="Compost\n\n compost \nRepair"))
    assert "Zero Waste" in page.text and "created" in page.text
    challenge = db.scalar(select(Challenge).where(Challenge.title == "Zero Waste"))
    assert [a.title for a in challenge.activities] == ["Compost", "Repair"]
    page = client.post(f"/challenges/{challenge.id}/edit", data=_form(title="Zero Waste", activities="Repair\nShare"))
    assert "updated" in page.text and "Share" in page.text and "Compost" not in page.text
    assert "deleted" in client.post(f"/challenges/{challenge.id}/delete").text
    assert db.scalar(select(func.count(ChallengeActivity.id)).where(ChallengeActivity.challenge_id == challenge.id)) == 0


@pytest.mark.parametrize("changes, message", [
    ({"title": ""}, "Title is required"),
    ({"end_date": (TODAY - timedelta(days=1)).isoformat()}, "before the start date"),
    ({"start_date": "2020-01-01", "end_date": "2020-01-02"}, "in the past"),
    ({"start_date": "soon"}, "Start date"),
    ({"activities": " \n "}, "at least one activity"),
    ({"activities": "\n".join(f"Task {n}" for n in range(21))}, "at most 20"),
])
def test_invalid_challenges_are_refused(client, db, people, changes, message):
    login(client, people["admin"].email)
    response = client.post("/challenges/new", data=_form(**changes))
    assert response.status_code == 400 and message in response.text
    assert db.scalar(select(func.count(Challenge.id))) == 1


def test_results_are_protected_from_edits_and_deletes(client, db, people):
    _enter_both(db, people)
    _complete(db, people, "nadia", 0)
    login(client, people["admin"].email)
    url = f"/challenges/{people['challenge'].id}"
    assert "has to stay in the list" in client.post(f"{url}/edit", data=_form(activities="Own bottle")).text
    assert "Cancel it instead" in client.post(f"{url}/delete").text
    assert "cancelled" in client.post(f"{url}/cancel").text
    assert db.scalar(select(func.count(ActivityCompletion.id))) == 1


def test_roles(client, db, people, make_user):
    url = f"/challenges/{people['challenge'].id}"
    login(client, people["nadia"].email)
    for path in ("/challenges/new", f"{url}/edit", f"{url}/cancel", f"{url}/delete"):
        assert client.post(path, data=_form()).status_code == 403
    login(client, people["admin"].email)
    assert client.get("/challenges").status_code == client.get(url).status_code == 200
    assert client.get("/challenges/teams/my").status_code == client.post(f"{url}/join").status_code == 403
    assert client.get("/challenges/9999").status_code == 404
    for role in (Role.COLLECTOR, Role.MANAGER, Role.RECYCLER, Role.SPONSOR):
        login(client, make_user(role).email)
        assert client.get("/challenges").status_code == 403


# ---------- Teams ----------


def test_team_rules(client, db, people, zone, monkeypatch):
    login(client, people["sam"].email)
    assert "already exists" in client.post("/challenges/teams", data={"name": "green", "zone_id": zone.id}).text
    assert "active neighbourhood" in client.post("/challenges/teams", data={"name": "New", "zone_id": "99"}).text
    assert "no longer exists" in client.post("/challenges/teams/999/join").text
    monkeypatch.setattr("app.models.challenge.MAX_TEAM_SIZE", 2)
    assert "is full" in client.post(f"/challenges/teams/{people['green'].id}/join").text
    assert "Welcome to" in client.post(f"/challenges/teams/{people['blue'].id}/join").text
    assert "already in" in client.post("/challenges/teams", data={"name": "New", "zone_id": zone.id}).text
    assert db.scalar(select(func.count(Team.id))) == 2
    assert "You left" in client.post("/challenges/teams/leave").text
    assert "not in a team" in client.post("/challenges/teams/leave").text
    assert "Start a team" in client.get("/challenges/teams/my").text
    assert "Green" in client.get(f"/challenges/teams?zone={zone.id}").text
    assert "No teams here" in client.get("/challenges/teams?zone=99").text


def test_zone_with_teams_cannot_be_deleted(db, people, zone):
    with pytest.raises(ServiceError, match="Neighbourhood teams"):
        zone_service.delete_zone(db, zone)


# ---------- Team chat ----------


def _say(client, team, text):
    return client.post(f"/challenges/teams/{team.id}/chat", data={"text": text})


def test_only_members_can_read_and_post(client, db, people):
    green = people["green"]
    login(client, people["nadia"].email)
    assert "Meet at <b>5</b>" not in _say(client, green, "Meet at <b>5</b>").text  # escaped
    assert "Meet at &lt;b&gt;5" in client.get("/challenges/teams/my").text
    assert "Message is required" in _say(client, green, "  ").text
    assert "1000" in _say(client, green, "x" * 1001).text
    for outsider in ("priya", "sam"):
        login(client, people[outsider].email)
        assert "Only members" in _say(client, green, "Let me in").text
        assert "Meet at" not in client.get("/challenges/teams/my").text
    login(client, people["admin"].email)
    assert _say(client, green, "Hello").status_code == 403
    assert db.scalar(select(func.count(ChatMessage.id))) == 1


def test_every_member_has_their_own_unread_count(client, db, people):
    green, sam = people["green"], people["sam"]

    def unread(who):
        db.expire_all()
        return team_service.unread_count(db, people[who])

    team_service.post_message(db, green, people["nadia"], "One")
    team_service.post_message(db, green, people["nadia"], "Two")
    team_service.join_team(db, sam, green.id)
    team_service.post_message(db, green, people["nadia"], "Three")
    assert [unread(w) for w in ("nadia", "omar", "sam", "priya")] == [0, 3, 1, 0]
    login(client, people["omar"].email)
    client.get("/challenges/teams/my")
    assert [unread(w) for w in ("omar", "sam")] == [0, 1]


def test_live_chat_and_leaving_while_it_is_open(client, db, people):
    green = people["green"]
    path = f"/challenges/teams/{green.id}/chat/ws"
    login(client, people["nadia"].email)
    with client.websocket_connect(path) as nadia_ws:
        login(client, people["omar"].email)
        with client.websocket_connect(path) as omar_ws:
            omar_ws.send_json({"text": "Hi team"})
            assert omar_ws.receive_json() == (got := nadia_ws.receive_json())
            assert got["content"] == "Hi team" and got["sender_name"] == "Omar"
            db.expire_all()
            assert team_service.unread_count(db, people["nadia"]) == 0  # she had the chat open
            for bad in ("[1]", "nope", '{"text": 5}'):
                omar_ws.send_text(bad)
                assert omar_ws.receive_json()["type"] == "error"

            _say(client, green, "Sent with the form")  # the form also arrives live
            assert nadia_ws.receive_json()["content"] == omar_ws.receive_json()["content"] == "Sent with the form"

            team_service.leave_team(db, people["omar"])
            nadia_ws.send_json({"text": "Just us now"})
            assert nadia_ws.receive_json()["content"] == "Just us now"
            omar_ws.send_json({"text": "Still here?"})
            # The next thing Omar gets is the refusal, not Nadia's message.
            assert omar_ws.receive_json() == {"type": "error", "message": "Only members of this team can use its chat."}
    assert db.scalar(select(func.count(ChatMessage.id))) == 3


def test_websocket_rejects_outsiders(client, db, people):
    path = f"/challenges/teams/{people['green'].id}/chat/ws"
    client.post("/logout")
    for who in (None, "priya", "sam", "admin"):
        if who:
            login(client, people[who].email)
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(path) as ws:
                ws.receive_json()
        assert closed.value.code == 1008
    assert db.scalar(select(func.count(TeamChat.id))) == 2


def test_dashboard_and_challenge_list(client, db, people):
    team_service.post_message(db, people["green"], people["nadia"], "Hello")
    login(client, people["omar"].email)
    assert "Unread team messages" in client.get("/dashboard").text
    page = client.get("/challenges").text
    assert "Plastic-Free Week" in page and "Green" in page
    assert db.scalar(select(func.count(ChallengeParticipation.id))) == 0
    assert db.scalar(select(func.count(TeamMember.resident_id))) == 3

"""Business rules for #17 Community Challenges & Team Chat (owner: Rifa). Teams and the chat are in team_service.py.

Rules:
- Only administrators create, change, cancel and delete challenges. A challenge has a start and an end date and a list
  of 1-20 activities. One that teams already joined can be cancelled, but not deleted.
- An activity that somebody completed cannot be removed from the list.
- Any member can enter their team in a challenge, until it ends.
- While the challenge runs, each member ticks the activities they did. An activity counts once per person, even if they
  change teams, and can be unticked while the challenge runs.
- The leaderboard ranks teams by completed activities, then by how many members took part. Weight does not count.
"""
from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ActivityCompletion,
    Challenge,
    ChallengeActivity,
    ChallengeParticipation,
    ChallengeStatus,
    Resident,
    Team,
    User,
)
from app.services import team_service
from app.services import validation as v
from app.services.validation import ServiceError

MAX_ACTIVITIES = 20


# ---------- Queries ----------


def _challenges():
    teams = selectinload(Challenge.participations)
    return select(Challenge).options(selectinload(Challenge.activities), teams.selectinload(ChallengeParticipation.team)
                                     .selectinload(Team.zone), teams.selectinload(ChallengeParticipation.completions))


def list_challenges(db: Session) -> list[Challenge]:
    """Running ones first, then upcoming, then finished and cancelled."""
    order = {"active": 0, "upcoming": 1, "finished": 2, "cancelled": 3}
    newest_first = db.scalars(_challenges().order_by(Challenge.start_date.desc(), Challenge.id.desc()))
    return sorted(newest_first, key=lambda c: order[c.state()])


def get_challenge(db: Session, challenge_id: int) -> Challenge | None:
    return db.scalar(_challenges().where(Challenge.id == challenge_id))


def participation_of(challenge: Challenge, team_id: int | None) -> ChallengeParticipation | None:
    return next((p for p in challenge.participations if p.team_id == team_id), None)


def done_by(challenge: Challenge, user: User) -> set[int]:
    """Ids of the activities this resident completed, for whichever team."""
    return {c.activity_id for p in challenge.participations for c in p.completions if c.resident_id == user.id}


# ---------- Administrator ----------


def _read_activities(text: str) -> list[str]:
    titles: dict[str, str] = {}
    for line in (text or "").splitlines():
        if line.strip():
            title = v.text(line, "Each activity", max_len=150)
            titles.setdefault(title.lower(), title)
    if not titles:
        raise ServiceError("Add at least one activity, each on its own line.")
    if len(titles) > MAX_ACTIVITIES:
        raise ServiceError(f"A challenge can have at most {MAX_ACTIVITIES} activities.")
    return list(titles.values())


def save_challenge(
    db: Session, challenge: Challenge | None, admin: User, *, title: str, description: str, start_date: str,
    end_date: str, activities: str, today: date | None = None,
) -> Challenge:
    title = v.text(title, "Title", max_len=120)
    description = v.text(description, "Description", required=False, max_len=2000)
    start, end = v.date_value(start_date, "Start date"), v.date_value(end_date, "End date")
    if end < start:
        raise ServiceError("The end date cannot be before the start date.")
    if end < (today or date.today()):
        raise ServiceError("The end date cannot be in the past.")
    titles = _read_activities(activities)
    if challenge is not None and challenge.status == ChallengeStatus.CANCELLED:
        raise ServiceError("This challenge was cancelled, so it can no longer be changed.")

    existing = {a.title.lower(): a for a in challenge.activities} if challenge else {}
    wanted = {t.lower() for t in titles}
    removed = [a for key, a in existing.items() if key not in wanted]
    for activity in removed:
        if db.scalar(select(ActivityCompletion.id).where(ActivityCompletion.activity_id == activity.id).limit(1)):
            raise ServiceError(f"Members already completed '{activity.title}', so it has to stay in the list.")

    if challenge is None:
        challenge = Challenge(created_by_id=admin.id, status=ChallengeStatus.SCHEDULED.value)
        db.add(challenge)
    challenge.title, challenge.description = title, description
    challenge.start_date, challenge.end_date = start, end
    for activity in removed:
        challenge.activities.remove(activity)
    challenge.activities.extend(ChallengeActivity(title=t) for t in titles if t.lower() not in existing)
    db.commit()
    return challenge


def cancel_challenge(db: Session, challenge: Challenge) -> None:
    if challenge.state() not in ("upcoming", "active"):
        raise ServiceError(f"This challenge is already {challenge.state()}.")
    challenge.status = ChallengeStatus.CANCELLED.value
    db.commit()


def delete_challenge(db: Session, challenge: Challenge) -> None:
    if challenge.participations:
        raise ServiceError("Teams already joined this challenge, so it cannot be deleted. Cancel it instead.")
    db.delete(challenge)
    db.commit()


# ---------- Residents ----------


def _my_team(db: Session, resident: Resident) -> Team:
    member = team_service.membership(db, resident)
    if member is None:
        raise ServiceError("Join or start a team first.")
    return member.team


def join(db: Session, challenge: Challenge, resident: Resident) -> Team:
    team = _my_team(db, resident)
    if challenge.state() not in ("upcoming", "active"):
        raise ServiceError(f"This challenge is {challenge.state()}, so teams can no longer join.")
    already = f"'{team.name}' already takes part in this challenge."
    if participation_of(challenge, team.id) is not None:
        raise ServiceError(already)
    challenge.participations.append(ChallengeParticipation(team=team))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError(already) from None
    return team


def _check_running(challenge: Challenge) -> None:
    if challenge.state() != "active":
        raise ServiceError("Activities can only be ticked while the challenge is running.")


def complete_activity(db: Session, challenge: Challenge, resident: Resident, activity_id: int) -> ChallengeActivity:
    _check_running(challenge)
    team = _my_team(db, resident)
    participation = participation_of(challenge, team.id)
    if participation is None:
        raise ServiceError("Your team does not take part in this challenge yet.")
    activity = next((a for a in challenge.activities if a.id == activity_id), None)
    if activity is None:
        raise ServiceError("This activity is not part of the challenge.")
    already = f"You already completed '{activity.title}'."
    if activity.id in done_by(challenge, resident):
        raise ServiceError(already)
    participation.record_activity(activity, resident)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError(already) from None
    return activity


def undo_activity(db: Session, challenge: Challenge, resident: Resident, activity_id: int) -> None:
    _check_running(challenge)
    for participation in challenge.participations:
        for completion in participation.completions:
            if completion.activity_id == activity_id and completion.resident_id == resident.id:
                participation.completions.remove(completion)
                db.commit()
                return
    raise ServiceError("You have not completed this activity.")

"""Neighbourhood teams and their group chat for #17 Community Challenges & Team Chat (owner: Rifa)

Rules:
- A team is based in one active service zone (the neighbourhood) and has a unique name and at most MAX_TEAM_SIZE members.
- A resident starts a team or joins one, and is in at most one team at a time. They can leave at any time; what they did
  in challenges keeps counting for that team.
- Only the members of a team can read its chat or write in it. Messages are 1-1000 characters.
- New messages go live to every member who has the chat open (chat_service.hub, as in the marketplace). Each member has
  their own "read up to here" mark, so everyone gets their own unread count.
"""
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import ChatMessage, Resident, ServiceZone, Team, TeamChat, TeamMember, User
from app.models.chat import MAX_MESSAGE_LENGTH
from app.services import validation as v
from app.services.validation import ServiceError

SHOWN_MESSAGES = 200


def membership(db: Session, user: User) -> TeamMember | None:
    return db.get(TeamMember, user.id, options=[selectinload(TeamMember.team)], populate_existing=True)


def list_teams(db: Session, zone_id: int | None = None) -> list[Team]:
    stmt = select(Team).options(selectinload(Team.zone), selectinload(Team.members)).order_by(Team.name)
    if zone_id is not None:
        stmt = stmt.where(Team.zone_id == zone_id)
    return list(db.scalars(stmt))


def get_team(db: Session, team_id: int) -> Team | None:
    return db.get(Team, team_id)


# ---------- Join and leave ----------


def _last_message_id(db: Session, team: Team) -> int:
    return db.scalar(select(func.max(ChatMessage.id)).where(ChatMessage.room_id == team.chat.id)) or 0


def _check_no_team(db: Session, resident: Resident) -> None:
    current = membership(db, resident)
    if current is not None:
        raise ServiceError(f"You are already in '{current.team.name}'. Leave that team first.")


def create_team(db: Session, resident: Resident, *, name: str, zone_id: str) -> Team:
    name = v.text(name, "Team name", max_len=60)
    zone = db.get(ServiceZone, v.integer(zone_id, "Neighbourhood"))
    if zone is None or not zone.is_active:
        raise ServiceError("Please choose an active neighbourhood.")
    _check_no_team(db, resident)
    if db.scalar(select(Team.id).where(func.lower(Team.name) == name.lower())) is not None:
        raise ServiceError(f"A team called '{name}' already exists.")
    team = Team(name=name, zone=zone, chat=TeamChat())
    team.add_member(resident)
    db.add(team)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError("That name was just taken, or you just joined another team.") from None
    return team


def join_team(db: Session, resident: Resident, team_id: int) -> Team:
    db.commit()  # lock before the first read, so the member count is the latest (MySQL snapshot)
    db.execute(select(Team.__table__.c.id).where(Team.__table__.c.id == team_id).with_for_update())
    team = db.scalar(select(Team).where(Team.id == team_id).options(selectinload(Team.members), selectinload(Team.chat))
                     .execution_options(populate_existing=True))
    try:
        if team is None:
            raise ServiceError("This team no longer exists.")
        _check_no_team(db, resident)
        if team.is_full:
            raise ServiceError(f"'{team.name}' is full. Please choose another team or start your own.")
    except ServiceError:
        db.rollback()
        raise
    team.add_member(resident).last_read_id = _last_message_id(db, team)  # older messages are not "unread" for them
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError("You just joined another team.") from None
    return team


def leave_team(db: Session, resident: Resident) -> Team:
    member = membership(db, resident)
    if member is None:
        raise ServiceError("You are not in a team.")
    team = member.team
    team.members.remove(member)
    db.commit()
    return team


# ---------- Chat ----------


def recent_messages(db: Session, team: Team) -> list[ChatMessage]:
    newest = db.scalars(select(ChatMessage).where(ChatMessage.room_id == team.chat.id)
                        .options(selectinload(ChatMessage.sender)).order_by(ChatMessage.id.desc()).limit(SHOWN_MESSAGES))
    return list(newest)[::-1]


def post_message(db: Session, team: Team | None, user: User, text: str) -> ChatMessage:
    member = membership(db, user)
    if team is None or member is None or member.team_id != team.id or not user.is_active:
        raise ServiceError("Only members of this team can use its chat.")
    message = team.chat.send_message(user, v.text(text, "Message", max_len=MAX_MESSAGE_LENGTH))
    db.commit()
    return message


def mark_read(db: Session, team_id: int, resident_ids: set[int], message_id: int) -> None:
    for member in db.scalars(select(TeamMember).where(TeamMember.team_id == team_id,
                                                      TeamMember.resident_id.in_(resident_ids),
                                                      TeamMember.last_read_id < message_id)):
        member.last_read_id = message_id
    db.commit()


def member_ids(db: Session, team_id: int) -> set[int]:
    """Who may receive this team's messages."""
    return set(db.scalars(select(TeamMember.resident_id).join(User, User.id == TeamMember.resident_id)
                          .where(TeamMember.team_id == team_id, User.is_active.is_(True))))


def unread_count(db: Session, user: User) -> int:
    return db.scalar(
        select(func.count(ChatMessage.id)).join(TeamChat, TeamChat.id == ChatMessage.room_id)
        .join(TeamMember, TeamMember.team_id == TeamChat.team_id)
        .where(TeamMember.resident_id == user.id, ChatMessage.sender_id != user.id,
               ChatMessage.id > TeamMember.last_read_id)) or 0

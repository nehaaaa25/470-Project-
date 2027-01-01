"""Feature #17: Community Challenges & Team Chat (owner: Rifa)

Class diagram:
    Administrator 1 ---- * Challenge ◆---- * ChallengeActivity
    Challenge     1 ---- * ChallengeParticipation * ---- 1 Team
    ChallengeParticipation ◆---- * ActivityCompletion * ---- 1 Resident
    Team 0..1 ---- * Resident       (through TeamMember, which also remembers what they read in the chat)
    Team * ---- 1 ServiceZone       ("based in")
    Team 1 ◆---- 1 TeamChat         (a ChatRoom, see chat.py)

A challenge is upcoming, active or finished depending on its dates; only "cancelled" is stored.
The leaderboard counts activities and people. The weight of waste plays no part in it.
"""
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.chat import ChatRoom
from app.models.user import Resident, User
from app.models.zone import ServiceZone

MAX_TEAM_SIZE = 30


class ChallengeStatus(StrEnum):
    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("service_zones.id", ondelete="RESTRICT"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    zone: Mapped[ServiceZone] = relationship()
    members: Mapped[list["TeamMember"]] = relationship(
        back_populates="team", cascade="all, delete-orphan", order_by="TeamMember.joined_at"
    )
    chat: Mapped["TeamChat"] = relationship(back_populates="team", cascade="all, delete-orphan")

    @property
    def is_full(self) -> bool:
        return len(self.members) >= MAX_TEAM_SIZE

    def add_member(self, resident: Resident) -> "TeamMember":
        member = TeamMember(resident=resident)
        self.members.append(member)
        return member

    def __repr__(self) -> str:
        return f"<Team {self.name!r}>"


class TeamMember(Base):
    """A resident is in at most one team, so the resident is the primary key."""

    __tablename__ = "team_members"

    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    last_read_id: Mapped[int] = mapped_column(Integer, default=0)  # newest chat message this member has seen

    resident: Mapped[Resident] = relationship()
    team: Mapped[Team] = relationship(back_populates="members")


class TeamChat(ChatRoom):
    __tablename__ = "team_chats"

    id: Mapped[int] = mapped_column(ForeignKey("chat_rooms.id", ondelete="CASCADE"), primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), unique=True)

    team: Mapped[Team] = relationship(back_populates="chat")

    __mapper_args__ = {"polymorphic_identity": "team"}


class Challenge(Base):
    __tablename__ = "challenges"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    start_date: Mapped[date] = mapped_column(Date, index=True)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default=ChallengeStatus.SCHEDULED.value)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    created_by: Mapped[User | None] = relationship()
    activities: Mapped[list["ChallengeActivity"]] = relationship(
        back_populates="challenge", cascade="all, delete-orphan", order_by="ChallengeActivity.id"
    )
    participations: Mapped[list["ChallengeParticipation"]] = relationship(
        back_populates="challenge", cascade="all, delete-orphan", order_by="ChallengeParticipation.id"
    )

    def state(self, today: date | None = None) -> str:
        today = today or date.today()
        if self.status == ChallengeStatus.CANCELLED:
            return "cancelled"
        if today < self.start_date:
            return "upcoming"
        return "active" if today <= self.end_date else "finished"

    def get_leaderboard(self) -> list[tuple[int, "ChallengeParticipation"]]:
        """(rank, participation): most completed activities first, then most members taking part. Ties share a rank."""
        ordered = sorted(self.participations, key=lambda p: (-p.activities_completed, -p.active_members, p.team.name.lower()))
        rows: list[tuple[int, ChallengeParticipation]] = []
        for place, p in enumerate(ordered, 1):
            rank = rows[-1][0] if rows and rows[-1][1].score == p.score else place
            rows.append((rank, p))
        return rows

    def __repr__(self) -> str:
        return f"<Challenge {self.title!r} {self.start_date}..{self.end_date}>"


class ChallengeActivity(Base):
    """One thing to do in a challenge, such as "Shop with a reusable bag"."""

    __tablename__ = "challenge_activities"

    id: Mapped[int] = mapped_column(primary_key=True)
    challenge_id: Mapped[int] = mapped_column(ForeignKey("challenges.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(150))

    challenge: Mapped[Challenge] = relationship(back_populates="activities")
    completions: Mapped[list["ActivityCompletion"]] = relationship(back_populates="activity", passive_deletes=True)


class ChallengeParticipation(Base):
    __tablename__ = "challenge_participations"
    __table_args__ = (UniqueConstraint("challenge_id", "team_id", name="uq_challenge_participations_challenge_team"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    challenge_id: Mapped[int] = mapped_column(ForeignKey("challenges.id", ondelete="CASCADE"))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    challenge: Mapped[Challenge] = relationship(back_populates="participations")
    team: Mapped[Team] = relationship()
    completions: Mapped[list["ActivityCompletion"]] = relationship(
        back_populates="participation", cascade="all, delete-orphan"
    )

    @property
    def activities_completed(self) -> int:
        return len(self.completions)

    @property
    def active_members(self) -> int:
        return len({c.resident_id for c in self.completions})

    @property
    def score(self) -> tuple[int, int]:
        return self.activities_completed, self.active_members

    def record_activity(self, activity: ChallengeActivity, resident: Resident) -> "ActivityCompletion":
        completion = ActivityCompletion(activity_id=activity.id, resident_id=resident.id)
        self.completions.append(completion)
        return completion


class ActivityCompletion(Base):
    """A resident did an activity. It counts once, for the team they were in at that moment."""

    __tablename__ = "activity_completions"
    __table_args__ = (UniqueConstraint("activity_id", "resident_id", name="uq_activity_completions_activity_resident"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    participation_id: Mapped[int] = mapped_column(
        ForeignKey("challenge_participations.id", ondelete="CASCADE"), index=True)
    activity_id: Mapped[int] = mapped_column(ForeignKey("challenge_activities.id", ondelete="CASCADE"))
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    participation: Mapped[ChallengeParticipation] = relationship(back_populates="completions")
    activity: Mapped[ChallengeActivity] = relationship(back_populates="completions")

"""Feature #16: Reward Shop & Points Redemption (owner: Rifa)

Class diagram:
    Resident   1 ---- * Redemption * ---- 1 Reward
    Redemption 1 ---- 1 PointsEntry                 ("deducts")
    Sponsor verifies the collection code when handing the reward over.

Status flow:
    ready --mark_collected()--> collected    (the sponsor verified the code; it cannot be used again)
    ready --cancel()----------> cancelled    (an administrator reversed the points entry in the wallet, #19)
"""
import secrets
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from app.database import Base
from app.models.reward import Reward
from app.models.user import Resident, User
from app.models.wallet import PointsEntry

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # without 0/O and 1/I, which are easy to mix up
CODE_LENGTH = 10


class RedemptionStatus(StrEnum):
    READY = "ready"
    COLLECTED = "collected"
    CANCELLED = "cancelled"


class Redemption(Base):
    __tablename__ = "redemptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    reward_id: Mapped[int] = mapped_column(ForeignKey("rewards.id", ondelete="RESTRICT"), index=True)
    points_entry_id: Mapped[int] = mapped_column(ForeignKey("points_entries.id", ondelete="CASCADE"), unique=True)
    points_spent: Mapped[int] = mapped_column(Integer)
    collection_code: Mapped[str] = mapped_column(String(20), unique=True)
    status: Mapped[str] = mapped_column(String(20), default=RedemptionStatus.READY.value, index=True)
    redeemed_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    collected_at: Mapped[datetime | None] = mapped_column(DateTime)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    resident: Mapped[Resident] = relationship(foreign_keys=[resident_id])
    reward: Mapped[Reward] = relationship()
    points_entry: Mapped[PointsEntry] = relationship(backref=backref("redemption", uselist=False, passive_deletes=True))
    verified_by: Mapped[User | None] = relationship(foreign_keys=[verified_by_id])

    @staticmethod
    def generate_code() -> str:
        return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))

    @property
    def code_label(self) -> str:
        """ABCDE-FGHJK: easier to read out than one long word."""
        half = CODE_LENGTH // 2
        return f"{self.collection_code[:half]}-{self.collection_code[half:]}"

    @property
    def is_ready(self) -> bool:
        return self.status == RedemptionStatus.READY

    def mark_collected(self, sponsor: User) -> None:
        self.status = RedemptionStatus.COLLECTED.value
        self.collected_at = datetime.now().replace(microsecond=0)
        self.verified_by = sponsor

    def cancel(self) -> None:
        self.status = RedemptionStatus.CANCELLED.value

    def __repr__(self) -> str:  # never shows the code
        return f"<Redemption id={self.id} reward_id={self.reward_id} status={self.status!r}>"

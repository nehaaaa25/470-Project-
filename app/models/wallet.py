"""Feature #19: Eco-Points Wallet & Dispute Management (owner: Rifa)

Class diagram:
    Resident        1 ◆---- 1   EcoPointsWallet
    EcoPointsWallet 1 ◆---- *   PointsEntry
    Resident        1 ---- *    PointsDispute * ---- 1 PointsEntry
    Administrator   0..1 -- *   PointsDispute
    Administrator   1 ---- *    AuditLog

Points lifecycle & rules:
    - Entries are either `pending` (awaiting handover/centre verification), `issued`
      (officially credited/debited), or `reversed`.
    - Only `issued` balance can be spent (pending points cannot be spent or debited).
    - Every adjustment, issuance, reversal, and dispute decision is recorded in AuditLog.
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.user import Resident, User


class PointsEntryType(StrEnum):
    EARNED = "earned"
    BONUS = "bonus"
    ADJUSTMENT = "adjustment"
    REDEEMED = "redeemed"
    REVERSAL = "reversal"

    @property
    def label(self) -> str:
        return self.value.capitalize()


class PointsEntryStatus(StrEnum):
    PENDING = "pending"
    ISSUED = "issued"
    REVERSED = "reversed"


class DisputeStatus(StrEnum):
    PENDING = "pending"
    RESOLVED = "resolved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class EcoPointsWallet(Base):
    __tablename__ = "eco_points_wallets"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(
        ForeignKey("residents.id", ondelete="CASCADE"), unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    resident: Mapped[Resident] = relationship(foreign_keys=[resident_id])
    entries: Mapped[list["PointsEntry"]] = relationship(
        back_populates="wallet",
        cascade="all, delete-orphan",
        order_by="PointsEntry.created_at.desc(), PointsEntry.id.desc()",
    )

    @property
    def issued_balance(self) -> int:
        """Officially issued points available to spend (excludes pending and reversed entries)."""
        return sum(e.points for e in self.entries if e.status == PointsEntryStatus.ISSUED)

    @property
    def pending_balance(self) -> int:
        """Points recorded as pending verification; cannot be spent until issued."""
        return sum(e.points for e in self.entries if e.status == PointsEntryStatus.PENDING)

    @property
    def total_earned(self) -> int:
        return sum(e.points for e in self.entries if e.status == PointsEntryStatus.ISSUED and e.points > 0)

    @property
    def total_spent(self) -> int:
        return sum(-e.points for e in self.entries if e.status == PointsEntryStatus.ISSUED and e.points < 0)

    def credit(
        self,
        points: int,
        *,
        entry_type: PointsEntryType = PointsEntryType.EARNED,
        status: PointsEntryStatus = PointsEntryStatus.ISSUED,
        description: str,
        reference: str | None = None,
    ) -> "PointsEntry":
        if points <= 0:
            raise ValueError("Credit points must be positive.")
        entry = PointsEntry(
            points=points,
            entry_type=entry_type.value,
            status=status.value,
            description=description,
            reference=reference,
            issued_at=datetime.now() if status == PointsEntryStatus.ISSUED else None,
        )
        self.entries.append(entry)
        return entry

    def debit(
        self,
        points: int,
        *,
        entry_type: PointsEntryType = PointsEntryType.REDEEMED,
        description: str,
        reference: str | None = None,
    ) -> "PointsEntry":
        if points <= 0:
            raise ValueError("Debit points must be positive.")
        if points > self.issued_balance:
            raise ValueError(
                f"Insufficient issued points ({self.issued_balance} available; pending points cannot be spent)."
            )
        entry = PointsEntry(
            points=-points,
            entry_type=entry_type.value,
            status=PointsEntryStatus.ISSUED.value,
            description=description,
            reference=reference,
            issued_at=datetime.now(),
        )
        self.entries.append(entry)
        return entry

    def get_history(self) -> list["PointsEntry"]:
        return list(self.entries)

    def __repr__(self) -> str:
        return f"<EcoPointsWallet id={self.id} resident_id={self.resident_id}>"


class PointsEntry(Base):
    __tablename__ = "points_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("eco_points_wallets.id", ondelete="CASCADE"), index=True
    )
    points: Mapped[int] = mapped_column(Integer)
    entry_type: Mapped[str] = mapped_column(String(20), default=PointsEntryType.EARNED.value, index=True)
    status: Mapped[str] = mapped_column(String(20), default=PointsEntryStatus.PENDING.value, index=True)
    description: Mapped[str] = mapped_column(String(255))
    reference: Mapped[str | None] = mapped_column(String(80))
    # The weighed handover that earned these points. The `record` relationship is added in history.py,
    # and `redemption` (#16) in redemption.py.
    record_id: Mapped[int | None] = mapped_column(ForeignKey("collection_records.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    issued_at: Mapped[datetime | None] = mapped_column(DateTime)
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime)
    reversal_reason: Mapped[str | None] = mapped_column(String(255))

    wallet: Mapped[EcoPointsWallet] = relationship(back_populates="entries")
    disputes: Mapped[list["PointsDispute"]] = relationship(
        back_populates="entry",
        foreign_keys="PointsDispute.entry_id",
        order_by="PointsDispute.id.desc()",
    )

    @property
    def type_label(self) -> str:
        return PointsEntryType(self.entry_type).label

    @property
    def is_pending(self) -> bool:
        return self.status == PointsEntryStatus.PENDING

    @property
    def is_issued(self) -> bool:
        return self.status == PointsEntryStatus.ISSUED

    @property
    def is_reversed(self) -> bool:
        return self.status == PointsEntryStatus.REVERSED

    @property
    def has_open_dispute(self) -> bool:
        return any(d.status == DisputeStatus.PENDING for d in self.disputes)

    def issue(self) -> None:
        if self.status != PointsEntryStatus.PENDING:
            raise ValueError("Only pending points entries can be issued.")
        self.status = PointsEntryStatus.ISSUED.value
        self.issued_at = datetime.now()

    def reverse(self, reason: str) -> None:
        if self.status == PointsEntryStatus.REVERSED:
            raise ValueError("This entry is already reversed.")
        self.status = PointsEntryStatus.REVERSED.value
        self.reversed_at = datetime.now()
        self.reversal_reason = reason

    def __repr__(self) -> str:
        return f"<PointsEntry id={self.id} points={self.points} status={self.status!r}>"


class PointsDispute(Base):
    __tablename__ = "points_disputes"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("points_entries.id", ondelete="CASCADE"), index=True)
    expected_points: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default=DisputeStatus.PENDING.value, index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())

    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolution_note: Mapped[str | None] = mapped_column(Text)
    adjustment_points: Mapped[int | None] = mapped_column(Integer)
    adjustment_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("points_entries.id", ondelete="SET NULL")
    )

    resident: Mapped[Resident] = relationship(foreign_keys=[resident_id])
    entry: Mapped[PointsEntry] = relationship(back_populates="disputes", foreign_keys=[entry_id])
    reviewed_by: Mapped[User | None] = relationship(foreign_keys=[reviewed_by_id])
    adjustment_entry: Mapped[PointsEntry | None] = relationship(foreign_keys=[adjustment_entry_id])

    @property
    def is_pending(self) -> bool:
        return self.status == DisputeStatus.PENDING

    def resolve(
        self,
        note: str,
        reviewer: User,
        *,
        adjustment_points: int = 0,
        adjustment_entry: PointsEntry | None = None,
    ) -> None:
        self.status = DisputeStatus.RESOLVED.value
        self.resolution_note = note
        self.reviewed_by = reviewer
        self.reviewed_at = datetime.now()
        self.adjustment_points = adjustment_points
        self.adjustment_entry = adjustment_entry

    def reject(self, note: str, reviewer: User) -> None:
        self.status = DisputeStatus.REJECTED.value
        self.resolution_note = note
        self.reviewed_by = reviewer
        self.reviewed_at = datetime.now()

    def cancel(self) -> None:
        self.status = DisputeStatus.CANCELLED.value

    def __repr__(self) -> str:
        return f"<PointsDispute id={self.id} entry_id={self.entry_id} status={self.status!r}>"


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    wallet_id: Mapped[int | None] = mapped_column(
        ForeignKey("eco_points_wallets.id", ondelete="SET NULL"), index=True
    )
    dispute_id: Mapped[int | None] = mapped_column(
        ForeignKey("points_disputes.id", ondelete="SET NULL"), index=True
    )
    entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("points_entries.id", ondelete="SET NULL"), index=True
    )
    action: Mapped[str] = mapped_column(String(40), index=True)
    points_delta: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[str] = mapped_column(Text)
    performed_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.current_timestamp(), index=True
    )

    actor: Mapped[User | None] = relationship(foreign_keys=[actor_id])
    wallet: Mapped[EcoPointsWallet | None] = relationship(foreign_keys=[wallet_id])
    dispute: Mapped[PointsDispute | None] = relationship(foreign_keys=[dispute_id])
    entry: Mapped[PointsEntry | None] = relationship(foreign_keys=[entry_id])

    @property
    def action_label(self) -> str:
        return self.action.replace("_", " ").capitalize()

    @classmethod
    def record(
        cls,
        *,
        actor: User,
        action: str,
        details: str,
        wallet: EcoPointsWallet | None = None,
        dispute: PointsDispute | None = None,
        entry: PointsEntry | None = None,
        points_delta: int | None = None,
    ) -> "AuditLog":
        return cls(
            actor=actor,
            wallet=wallet,
            dispute=dispute,
            entry=entry,
            action=action,
            points_delta=points_delta,
            details=details,
        )

    def get_details(self) -> str:
        return self.details

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} action={self.action!r}>"

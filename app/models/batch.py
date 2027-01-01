"""Feature #12: Waste Batch Transfer & Centre Acceptance (owner: Nowrin)

Class diagram:
    Collector        1 ---- * WasteBatch            ("creates"; managers and administrators can do it too)
    WasteBatch    0..1 ◇--- 1..* HandoverItem       ("groups"; HandoverItem is CollectionRecordItem in history.py)
    WasteBatch       * ---- 1 CollectionCentre      ("transferred to")
    WasteBatch       1 ◆--- 0..1 BatchInspection    ("inspected in")
    BatchInspection  1 ◆--- 1..* PortionDecision    ("records")
    PortionDecision 0..1 ---- 1 HandoverItem        ("judges")

Status flow:
    open --transfer--> in_transit --inspect--> accepted / partially_accepted / rejected     (final)

An inspection keeps the recorded weights as they were at that moment, so a later correction of a handover (#11)
does not change what the centre saw.
"""
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Double, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.centre import CollectionCentre
from app.models.history import CollectionRecordItem
from app.models.user import User


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


class BatchStatus(StrEnum):
    OPEN = "open"
    IN_TRANSIT = "in_transit"
    ACCEPTED = "accepted"
    PARTIALLY_ACCEPTED = "partially_accepted"
    REJECTED = "rejected"

    @property
    def label(self) -> str:
        return self.value.replace("_", " ").capitalize()


class Decision(StrEnum):
    ACCEPTED = "accepted"
    PARTIALLY_ACCEPTED = "partially_accepted"  # accepted, but less than was recorded
    REJECTED = "rejected"


class WasteBatch(Base):
    __tablename__ = "waste_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    centre_id: Mapped[int] = mapped_column(ForeignKey("collection_centres.id", ondelete="RESTRICT"), index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    status: Mapped[str] = mapped_column(String(25), default=BatchStatus.OPEN.value, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_now)
    transferred_at: Mapped[datetime | None] = mapped_column(DateTime)
    transferred_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    centre: Mapped[CollectionCentre] = relationship()
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id])
    transferred_by: Mapped[User | None] = relationship(foreign_keys=[transferred_by_id])
    items: Mapped[list[CollectionRecordItem]] = relationship(
        back_populates="batch", order_by=CollectionRecordItem.id, passive_deletes=True)
    inspection: Mapped["BatchInspection | None"] = relationship(
        back_populates="batch", cascade="all, delete-orphan", uselist=False)

    @property
    def is_open(self) -> bool:
        return self.status == BatchStatus.OPEN

    @property
    def is_in_transit(self) -> bool:
        return self.status == BatchStatus.IN_TRANSIT

    @property
    def recorded_weight_kg(self) -> float:
        """What the collectors weighed: the current values, or the ones the centre saw once it is inspected."""
        if self.inspection:
            return self.inspection.recorded_weight_kg
        return round(sum(i.weight_kg for i in self.items), 2)

    def transfer(self, actor: User) -> None:
        self.status = BatchStatus.IN_TRANSIT.value
        self.transferred_at = _now()
        self.transferred_by_id = actor.id

    def finish(self, inspection: "BatchInspection") -> None:
        self.inspection = inspection
        decisions = {d.decision for d in inspection.decisions}
        self.status = (decisions.pop() if len(decisions) == 1 else BatchStatus.PARTIALLY_ACCEPTED.value)

    def __repr__(self) -> str:
        return f"<WasteBatch id={self.id} status={self.status}>"


class BatchInspection(Base):
    __tablename__ = "batch_inspections"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("waste_batches.id", ondelete="CASCADE"), unique=True)
    inspected_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    recorded_weight_kg: Mapped[float] = mapped_column(Double)
    measured_weight_kg: Mapped[float] = mapped_column(Double)
    discrepancy_reason: Mapped[str | None] = mapped_column(Text)
    inspected_at: Mapped[datetime] = mapped_column(DateTime, default=_now)

    batch: Mapped[WasteBatch] = relationship(back_populates="inspection")
    inspected_by: Mapped[User | None] = relationship(foreign_keys=[inspected_by_id])
    decisions: Mapped[list["PortionDecision"]] = relationship(
        back_populates="inspection", cascade="all, delete-orphan", order_by="PortionDecision.id")

    @property
    def weight_difference_kg(self) -> float:
        """Negative when the centre measured less than the collectors recorded."""
        return round(self.measured_weight_kg - self.recorded_weight_kg, 2)

    @property
    def accepted_weight_kg(self) -> float:
        return round(sum(d.accepted_weight_kg for d in self.decisions), 2)


class PortionDecision(Base):
    __tablename__ = "portion_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    inspection_id: Mapped[int] = mapped_column(ForeignKey("batch_inspections.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("collection_record_items.id", ondelete="CASCADE"), unique=True)
    decision: Mapped[str] = mapped_column(String(25))
    recorded_weight_kg: Mapped[float] = mapped_column(Double)
    accepted_weight_kg: Mapped[float] = mapped_column(Double)
    reason: Mapped[str | None] = mapped_column(String(255))

    inspection: Mapped[BatchInspection] = relationship(back_populates="decisions")
    item: Mapped[CollectionRecordItem] = relationship(back_populates="decision")


# Added here so history.py does not import this feature.
CollectionRecordItem.batch = relationship(WasteBatch, back_populates="items")
CollectionRecordItem.decision = relationship(PortionDecision, back_populates="item", uselist=False,
                                             passive_deletes=True)

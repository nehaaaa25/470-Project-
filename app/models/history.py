"""Feature #15: Household Waste Collection History (owner: Nowrin)

Class diagram:
    Resident          1 ---- 1 CollectionHistory
    CollectionHistory 1 ---- * CollectionRecord (WasteHandover records for the household)
    CollectionRecord  1 ◆--- * CollectionRecordItem * ---- 1 MaterialCategory
    CollectionRecord  * ---- 0..1 PickupBooking
    CollectionRecord  * ---- 0..1 Collector
    CollectionRecord is WasteHandover and CollectionRecordItem is HandoverItem in the diagram. Feature #11
    (app/models/handover.py) adds the resident's answer: confirm() or dispute(reason).

Tracks each household's waste collection activities: pickup history, collected
material weights, quality inspection results, and earned eco-points (pending vs
officially issued), plus progress summaries across materials and months.
"""
from collections import defaultdict
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, Double, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.centre import CollectionCentre
from app.models.material import MaterialCategory
from app.models.plan import PickupBooking
from app.models.user import Collector, Resident, User
from app.models.wallet import PointsEntry
from app.models.zone import ServiceZone


class QualityStatus(StrEnum):
    PROPERLY_SORTED = "properly_sorted"
    PARTIALLY_CONTAMINATED = "partially_contaminated"
    CONTAMINATED = "contaminated"

    @property
    def label(self) -> str:
        return {
            "properly_sorted": "Properly sorted",
            "partially_contaminated": "Partially contaminated",
            "contaminated": "Contaminated",
        }[self.value]


class PointsIssueStatus(StrEnum):
    PENDING = "pending"
    ISSUED = "issued"


class AcceptanceStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    PARTIALLY_ACCEPTED = "partially_accepted"
    REJECTED = "rejected"

    @property
    def label(self) -> str:
        return self.value.replace("_", " ").capitalize()


class HandoverStatus(StrEnum):
    """The resident's answer to the recorded weights and quality (#11)."""

    AWAITING_REVIEW = "awaiting_review"
    CONFIRMED = "confirmed"
    DISPUTED = "disputed"

    @property
    def label(self) -> str:
        return self.value.replace("_", " ").capitalize()


def default_accepted_kg(weight_kg: float, quality_status: str) -> float:
    """What counts as accepted until the centre decides: all of it, half of it or nothing, depending on the sorting."""
    if quality_status == QualityStatus.CONTAMINATED:
        return 0.0
    if quality_status == QualityStatus.PARTIALLY_CONTAMINATED:
        return round(weight_kg * 0.5, 2)
    return round(weight_kg, 2)


def compute_item_points(material: MaterialCategory, weight_kg: float, quality_status: str) -> int:
    """Compute eco-points for a weighed item based on material rate and sorting quality.

    - Non-recyclable materials and contaminated items earn 0 points.
    - Partially contaminated items earn 50% of the normal points.
    - Properly sorted recyclable items earn round(weight_kg * points_per_kg).
    """
    if not material.is_recyclable or quality_status == QualityStatus.CONTAMINATED:
        return 0
    raw = weight_kg * material.points_per_kg
    if quality_status == QualityStatus.PARTIALLY_CONTAMINATED:
        return round(raw * 0.5)
    return round(raw)


class CollectionRecord(Base):
    __tablename__ = "collection_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    resident_id: Mapped[int] = mapped_column(ForeignKey("residents.id", ondelete="CASCADE"), index=True)
    booking_id: Mapped[int | None] = mapped_column(
        ForeignKey("pickup_bookings.id", ondelete="SET NULL"), index=True
    )
    zone_id: Mapped[int | None] = mapped_column(
        ForeignKey("service_zones.id", ondelete="SET NULL"), index=True
    )
    centre_id: Mapped[int | None] = mapped_column(
        ForeignKey("collection_centres.id", ondelete="SET NULL"), index=True
    )
    collector_id: Mapped[int | None] = mapped_column(
        ForeignKey("collectors.id", ondelete="SET NULL"), index=True
    )
    recorded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    collected_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    quality_status: Mapped[str] = mapped_column(
        String(30), default=QualityStatus.PROPERLY_SORTED.value, index=True
    )
    quality_note: Mapped[str | None] = mapped_column(Text)
    acceptance_status: Mapped[str] = mapped_column(
        String(25), default=AcceptanceStatus.ACCEPTED.value, index=True
    )
    points_status: Mapped[str] = mapped_column(
        String(20), default=PointsIssueStatus.ISSUED.value, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.current_timestamp())
    handover_status: Mapped[str] = mapped_column(  # #11
        String(20), default=HandoverStatus.AWAITING_REVIEW.value,
        server_default=HandoverStatus.AWAITING_REVIEW.value, index=True
    )
    resident_remark: Mapped[str | None] = mapped_column(Text)  # why the resident disputed it (#11)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)  # when the resident last answered (#11)

    resident: Mapped[Resident] = relationship(foreign_keys=[resident_id])
    booking: Mapped[PickupBooking | None] = relationship(foreign_keys=[booking_id])
    zone: Mapped[ServiceZone | None] = relationship(foreign_keys=[zone_id])
    centre: Mapped[CollectionCentre | None] = relationship(foreign_keys=[centre_id])
    collector: Mapped[Collector | None] = relationship(foreign_keys=[collector_id])
    recorded_by: Mapped[User | None] = relationship(foreign_keys=[recorded_by_id])
    items: Mapped[list["CollectionRecordItem"]] = relationship(
        back_populates="record", cascade="all, delete-orphan", order_by="CollectionRecordItem.id"
    )
    # What this handover brought into the resident's wallet (#19): the points, and adjustments after a correction.
    points_entries: Mapped[list[PointsEntry]] = relationship(back_populates="record", order_by="PointsEntry.id")

    @property
    def total_weight_kg(self) -> float:
        return round(sum(item.weight_kg for item in self.items), 2)

    @property
    def total_accepted_kg(self) -> float:
        if self.acceptance_status == AcceptanceStatus.PENDING:
            return 0.0
        if self.acceptance_status == AcceptanceStatus.REJECTED:
            return 0.0
        return round(sum(item.effective_accepted_kg for item in self.items), 2)

    @property
    def has_incorrect_sorting(self) -> bool:
        return self.quality_status != QualityStatus.PROPERLY_SORTED

    @property
    def earned_points(self) -> int:
        return sum(item.points_earned for item in self.items)

    @property
    def quality_label(self) -> str:
        return QualityStatus(self.quality_status).label

    @property
    def is_points_issued(self) -> bool:
        return self.points_status == PointsIssueStatus.ISSUED

    def add_item(
        self,
        material: MaterialCategory,
        weight_kg: float,
        *,
        quality_status: str = QualityStatus.PROPERLY_SORTED.value,
        quality_note: str | None = None,
        accepted_weight_kg: float | None = None,
    ) -> "CollectionRecordItem":
        if weight_kg <= 0:
            raise ValueError("Item weight must be greater than 0.")
        pts = compute_item_points(material, weight_kg, quality_status)
        if accepted_weight_kg is None:
            accepted_weight_kg = default_accepted_kg(weight_kg, quality_status)
        item = CollectionRecordItem(
            material=material,
            weight_kg=round(weight_kg, 2),
            accepted_weight_kg=round(accepted_weight_kg, 2),
            quality_status=quality_status,
            quality_note=quality_note,
            points_earned=pts,
        )
        self.items.append(item)
        return item

    def refresh_overall_quality(self) -> None:
        if not self.items:
            return
        statuses = {item.quality_status for item in self.items}
        if statuses == {QualityStatus.PROPERLY_SORTED.value}:
            self.quality_status = QualityStatus.PROPERLY_SORTED.value
        elif statuses == {QualityStatus.CONTAMINATED.value}:
            self.quality_status = QualityStatus.CONTAMINATED.value
        else:
            self.quality_status = QualityStatus.PARTIALLY_CONTAMINATED.value

    def refresh_acceptance_status(self) -> None:
        if not self.items:
            return
        if self.acceptance_status == AcceptanceStatus.PENDING and not all(item.decision for item in self.items):
            return  # still waiting for a centre's decision (#12)
        collected = self.total_weight_kg
        accepted = round(sum(item.effective_accepted_kg for item in self.items), 2)
        if accepted <= 0:
            self.acceptance_status = AcceptanceStatus.REJECTED.value
        elif accepted < collected:
            self.acceptance_status = AcceptanceStatus.PARTIALLY_ACCEPTED.value
        else:
            self.acceptance_status = AcceptanceStatus.ACCEPTED.value

    @property
    def is_awaiting_review(self) -> bool:
        return self.handover_status == HandoverStatus.AWAITING_REVIEW

    @property
    def is_disputed(self) -> bool:
        return self.handover_status == HandoverStatus.DISPUTED

    def confirm(self) -> None:
        self.handover_status = HandoverStatus.CONFIRMED.value
        self.resident_remark = None
        self.reviewed_at = datetime.now().replace(microsecond=0)

    def dispute(self, reason: str) -> None:
        self.handover_status = HandoverStatus.DISPUTED.value
        self.resident_remark = reason
        self.reviewed_at = datetime.now().replace(microsecond=0)

    def reopen_review(self) -> None:
        """Ask the resident again, after their dispute was answered. The dispute itself stays in the log."""
        self.handover_status = HandoverStatus.AWAITING_REVIEW.value

    def issue_points(self) -> None:
        self.points_status = PointsIssueStatus.ISSUED.value

    def __repr__(self) -> str:
        return f"<CollectionRecord id={self.id} resident_id={self.resident_id} kg={self.total_weight_kg}>"


PointsEntry.record = relationship(CollectionRecord, back_populates="points_entries")


class CollectionRecordItem(Base):
    __tablename__ = "collection_record_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    record_id: Mapped[int] = mapped_column(
        ForeignKey("collection_records.id", ondelete="CASCADE"), index=True
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("material_categories.id", ondelete="RESTRICT"), index=True
    )
    weight_kg: Mapped[float] = mapped_column(Double)
    accepted_weight_kg: Mapped[float | None] = mapped_column(Double)
    quality_status: Mapped[str] = mapped_column(
        String(30), default=QualityStatus.PROPERLY_SORTED.value
    )
    quality_note: Mapped[str | None] = mapped_column(String(255))
    points_earned: Mapped[int] = mapped_column(Integer, default=0)
    # The batch that takes it to a centre (#12). The `batch` and `decision` relationships are added in batch.py.
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("waste_batches.id", ondelete="SET NULL"), index=True)

    record: Mapped[CollectionRecord] = relationship(back_populates="items")
    material: Mapped[MaterialCategory] = relationship()

    @property
    def effective_accepted_kg(self) -> float:
        if self.accepted_weight_kg is not None:
            return round(self.accepted_weight_kg, 2)
        if self.quality_status == QualityStatus.CONTAMINATED:
            return 0.0
        return round(self.weight_kg, 2)

    @property
    def quality_label(self) -> str:
        return QualityStatus(self.quality_status).label

    def correct(self, weight_kg: float, quality_status: str, quality_note: str | None) -> None:
        """Replace the recorded result, with the points and accepted weight that follow from it (#11).

        A centre's decision (#12) stands, but never accepts more than was collected.
        """
        self.weight_kg = round(weight_kg, 2)
        self.quality_status = quality_status
        self.quality_note = quality_note
        self.accepted_weight_kg = (min(self.decision.accepted_weight_kg, self.weight_kg) if self.decision
                                   else default_accepted_kg(weight_kg, quality_status))
        self.points_earned = compute_item_points(self.material, weight_kg, quality_status)

    def report_contamination(self, note: str) -> None:
        self.quality_status = QualityStatus.CONTAMINATED.value
        self.quality_note = note
        self.accepted_weight_kg = 0.0
        self.points_earned = 0

    def __repr__(self) -> str:
        return f"<CollectionRecordItem id={self.id} material_id={self.material_id} kg={self.weight_kg}>"


class CollectionHistory:
    """Domain summary for a household's waste collection & recycling progress (Class Diagram)."""

    def __init__(
        self,
        resident: Resident,
        records: list[CollectionRecord],
        bookings: list[PickupBooking],
    ) -> None:
        self.resident = resident
        self.records = records
        self.bookings = bookings

    @property
    def total_pickups(self) -> int:
        return len(self.records)

    @property
    def total_collected_kg(self) -> float:
        return round(sum(r.total_weight_kg for r in self.records), 2)

    @property
    def total_points_earned(self) -> int:
        return sum(r.earned_points for r in self.records)

    @property
    def issued_points(self) -> int:
        return sum(r.earned_points for r in self.records if r.is_points_issued)

    @property
    def pending_points(self) -> int:
        return sum(r.earned_points for r in self.records if not r.is_points_issued)

    @property
    def clean_sorting_rate(self) -> int:
        if not self.records:
            return 0
        clean = sum(1 for r in self.records if r.quality_status == QualityStatus.PROPERLY_SORTED)
        return round(clean * 100 / len(self.records))

    @property
    def recyclable_weight_kg(self) -> float:
        total = 0.0
        for r in self.records:
            for item in r.items:
                if item.material.is_recyclable:
                    total += item.weight_kg
        return round(total, 2)

    @property
    def recycling_rate(self) -> int:
        total = self.total_collected_kg
        if total <= 0:
            return 0
        return round(self.recyclable_weight_kg * 100 / total)

    def get_pickup_history(self) -> list[PickupBooking]:
        return list(self.bookings)

    def get_quality_results(self) -> list[CollectionRecord]:
        return list(self.records)

    def material_breakdown(self) -> list[dict]:
        by_mat: dict[int, dict] = {}
        for r in self.records:
            for item in r.items:
                m = item.material
                bucket = by_mat.setdefault(
                    m.id,
                    {
                        "name": m.name,
                        "is_recyclable": m.is_recyclable,
                        "colour": m.bin_type.colour if m.bin_type else "#2e7d4f",
                        "weight_kg": 0.0,
                        "points": 0,
                    },
                )
                bucket["weight_kg"] = round(bucket["weight_kg"] + item.weight_kg, 2)
                bucket["points"] += item.points_earned
        rows = sorted(by_mat.values(), key=lambda x: x["weight_kg"], reverse=True)
        total = self.total_collected_kg or 1.0
        for row in rows:
            row["share_pct"] = round(row["weight_kg"] * 100 / total)
        return rows

    def monthly_progress(self) -> list[dict]:
        buckets: dict[str, dict] = defaultdict(
            lambda: {"weight_kg": 0.0, "points": 0, "collections": 0}
        )
        for r in sorted(self.records, key=lambda rec: rec.collected_at):
            key = r.collected_at.strftime("%Y-%m")
            b = buckets[key]
            b["label"] = r.collected_at.strftime("%b %Y")
            b["weight_kg"] = round(b["weight_kg"] + r.total_weight_kg, 2)
            b["points"] += r.earned_points
            b["collections"] += 1
        return list(buckets.values())

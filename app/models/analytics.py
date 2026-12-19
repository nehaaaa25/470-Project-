"""Feature #13: Environmental Impact & Collection Analytics Dashboard (owner: Nowrin)

Class diagram:
    AnalyticsDashboard 1 ---- * CollectionRecord (WasteHandover records)
    AnalyticsDashboard 1 ---- * ServiceZone      (grouped by area)

Computes collected vs accepted waste (kg), incorrect sorting frequency,
area-based participation and performance insights, and traces every total back
to the individual collection/handover records behind it.
"""
from collections import defaultdict

from app.models.history import AcceptanceStatus, CollectionRecord, QualityStatus
from app.models.zone import ServiceZone


class AnalyticsDashboard:
    """Domain aggregator for Feature #13 Environmental Impact & Collection Analytics."""

    def __init__(
        self,
        records: list[CollectionRecord],
        zones: list[ServiceZone],
        total_residents: int,
    ) -> None:
        self.records = records
        self.zones = zones
        self.total_residents = total_residents

    @property
    def total_handovers(self) -> int:
        return len(self.records)

    @property
    def total_collected_kg(self) -> float:
        return round(sum(r.total_weight_kg for r in self.records), 2)

    @property
    def total_accepted_kg(self) -> float:
        return round(sum(r.total_accepted_kg for r in self.records), 2)

    @property
    def rejected_or_pending_kg(self) -> float:
        return round(max(0.0, self.total_collected_kg - self.total_accepted_kg), 2)

    @property
    def acceptance_rate(self) -> int:
        if self.total_collected_kg <= 0:
            return 0
        return round(self.total_accepted_kg * 100 / self.total_collected_kg)

    @property
    def incorrect_sorting_count(self) -> int:
        return sum(1 for r in self.records if r.has_incorrect_sorting)

    @property
    def incorrect_sorting_rate(self) -> int:
        if not self.records:
            return 0
        return round(self.incorrect_sorting_count * 100 / len(self.records))

    @property
    def participating_households(self) -> int:
        return len({r.resident_id for r in self.records})

    @property
    def participation_rate(self) -> int:
        if self.total_residents <= 0:
            return 0
        return min(100, round(self.participating_households * 100 / self.total_residents))

    def trace_to_handovers(self) -> list[CollectionRecord]:
        return list(self.records)

    def get_totals_by_zone(self) -> list[dict]:
        by_zone: dict[int | None, list[CollectionRecord]] = defaultdict(list)
        for rec in self.records:
            by_zone[rec.zone_id].append(rec)

        rows: list[dict] = []
        zone_map = {z.id: z for z in self.zones}
        ordered_keys: list[int | None] = [z.id for z in self.zones]
        if None in by_zone:
            ordered_keys.append(None)

        for zid in ordered_keys:
            recs = by_zone.get(zid, [])
            zone = zone_map.get(zid) if zid is not None else None
            collected = round(sum(r.total_weight_kg for r in recs), 2)
            accepted = round(sum(r.total_accepted_kg for r in recs), 2)
            recyclable_kg = round(
                sum(
                    item.weight_kg
                    for r in recs
                    for item in r.items
                    if item.material.is_recyclable
                ),
                2,
            )
            incorrect = sum(1 for r in recs if r.has_incorrect_sorting)
            households = len({r.resident_id for r in recs})
            rows.append(
                {
                    "zone_id": zid if zid is not None else "unassigned",
                    "name": zone.name if zone else "Unassigned area",
                    "description": zone.area_description if zone else "Records without an assigned service zone",
                    "handovers": len(recs),
                    "households": households,
                    "participation_share": (
                        round(households * 100 / self.total_residents) if self.total_residents > 0 else 0
                    ),
                    "collected_kg": collected,
                    "accepted_kg": accepted,
                    "acceptance_rate": round(accepted * 100 / collected) if collected > 0 else 0,
                    "incorrect_count": incorrect,
                    "incorrect_rate": round(incorrect * 100 / len(recs)) if recs else 0,
                    "recycling_rate": round(recyclable_kg * 100 / collected) if collected > 0 else 0,
                }
            )
        return rows

    def monthly_collected_vs_accepted(self) -> list[dict]:
        buckets: dict[str, dict] = defaultdict(
            lambda: {"label": "", "collected_kg": 0.0, "accepted_kg": 0.0, "incorrect": 0, "handovers": 0}
        )
        for r in sorted(self.records, key=lambda rec: rec.collected_at):
            key = r.collected_at.strftime("%Y-%m")
            b = buckets[key]
            b["label"] = r.collected_at.strftime("%b %Y")
            b["collected_kg"] = round(b["collected_kg"] + r.total_weight_kg, 2)
            b["accepted_kg"] = round(b["accepted_kg"] + r.total_accepted_kg, 2)
            b["incorrect"] += 1 if r.has_incorrect_sorting else 0
            b["handovers"] += 1
        return list(buckets.values())

    def sorting_quality_counts(self) -> dict[str, int]:
        counts = {q.value: 0 for q in QualityStatus}
        for r in self.records:
            counts[r.quality_status] = counts.get(r.quality_status, 0) + 1
        return counts

    def material_totals(self) -> list[dict]:
        by_mat: dict[int, dict] = {}
        for r in self.records:
            pending_or_rejected = r.acceptance_status in (AcceptanceStatus.PENDING, AcceptanceStatus.REJECTED)
            for item in r.items:
                m = item.material
                b = by_mat.setdefault(
                    m.id,
                    {
                        "material_id": m.id,
                        "name": m.name,
                        "colour": m.bin_type.colour if m.bin_type else "#2e7d4f",
                        "collected_kg": 0.0,
                        "accepted_kg": 0.0,
                        "incorrect_items": 0,
                        "record_ids": set(),
                    },
                )
                b["collected_kg"] = round(b["collected_kg"] + item.weight_kg, 2)
                if not pending_or_rejected:
                    b["accepted_kg"] = round(b["accepted_kg"] + item.effective_accepted_kg, 2)
                if item.quality_status != QualityStatus.PROPERLY_SORTED:
                    b["incorrect_items"] += 1
                b["record_ids"].add(r.id)
        rows = sorted(by_mat.values(), key=lambda x: x["collected_kg"], reverse=True)
        for row in rows:
            row["handovers"] = len(row.pop("record_ids"))
            row["acceptance_rate"] = (
                round(row["accepted_kg"] * 100 / row["collected_kg"]) if row["collected_kg"] > 0 else 0
            )
        return rows

    def build_insights(self) -> list[dict]:
        """Generate area-based environmental and sorting performance insights."""
        if not self.records:
            return []
        area_rows = [row for row in self.get_totals_by_zone() if row["handovers"] > 0]
        insights: list[dict] = []

        if area_rows:
            best = max(area_rows, key=lambda x: (x["acceptance_rate"], x["collected_kg"]))
            insights.append(
                {
                    "tone": "success",
                    "title": f"Top performing area: {best['name']}",
                    "body": (
                        f"{best['acceptance_rate']}% acceptance rate "
                        f"({best['accepted_kg']:.2f} of {best['collected_kg']:.2f} kg accepted across "
                        f"{best['handovers']} handover(s))."
                    ),
                }
            )
            worst_sorting = max(area_rows, key=lambda x: (x["incorrect_rate"], x["incorrect_count"]))
            if worst_sorting["incorrect_count"] > 0:
                insights.append(
                    {
                        "tone": "warning",
                        "title": f"Sorting attention needed: {worst_sorting['name']}",
                        "body": (
                            f"{worst_sorting['incorrect_rate']}% incorrect sorting rate "
                            f"({worst_sorting['incorrect_count']} of {worst_sorting['handovers']} handover(s) "
                            f"had contamination)."
                        ),
                    }
                )
            top_participation = max(area_rows, key=lambda x: (x["households"], x["collected_kg"]))
            insights.append(
                {
                    "tone": "info",
                    "title": f"Highest participation: {top_participation['name']}",
                    "body": (
                        f"{top_participation['households']} active household(s) contributed "
                        f"{top_participation['collected_kg']:.2f} kg ({top_participation['recycling_rate']}% recyclable)."
                    ),
                }
            )

        if self.rejected_or_pending_kg > 0:
            insights.append(
                {
                    "tone": "secondary",
                    "title": f"Unaccepted / pending gap: {self.rejected_or_pending_kg:.2f} kg",
                    "body": (
                        f"Out of {self.total_collected_kg:.2f} kg collected, "
                        f"{self.total_accepted_kg:.2f} kg has been accepted by collection centres."
                    ),
                }
            )
        return insights

"""Feature #13: Environmental Impact & Collection Analytics Dashboard (owner: Nowrin)

MVC files for this feature:
    Model      -> app/models/analytics.py, app/models/history.py   AnalyticsDashboard, CollectionRecord
    Service    -> app/services/analytics_service.py                 aggregations, insights, handover tracing
    Controller -> this file                                         URLs under /analytics
    View       -> app/templates/analytics/                          HTML pages

Managers and administrators view environmental impact charts (collected vs accepted kg),
incorrect sorting frequency, area participation and insights, and trace every total back
to the individual waste handover records behind it.
"""
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request

from app.dependencies import DbSession, require_roles
from app.models import Role, ServiceZone
from app.services import analytics_service as svc
from app.services import material_service
from app.services.validation import ServiceError
from app.templating import render

from sqlalchemy import select

router = APIRouter(
    prefix="/analytics",
    tags=["#13 Analytics dashboard"],
    dependencies=[Depends(require_roles(Role.MANAGER, Role.ADMINISTRATOR))],
)


def _trace_url(base_filters: dict, **overrides) -> str:
    params = {}
    merged = {
        "zone_id": base_filters.get("zone_raw", ""),
        "date_from": base_filters.get("date_from_raw", ""),
        "date_to": base_filters.get("date_to_raw", ""),
        "material_id": base_filters.get("material_raw", ""),
        "sorting": base_filters.get("sorting", ""),
        "acceptance": base_filters.get("acceptance", ""),
    }
    for k, val in overrides.items():
        merged[k] = "" if val is None else str(val)
    for k, val in merged.items():
        if val:
            params[k] = val
    return "/analytics/records" + (f"?{urlencode(params)}" if params else "")


@router.get("")
def analytics_dashboard(
    request: Request,
    db: DbSession,
    zone_id: str = "",
    date_from: str = "",
    date_to: str = "",
):
    error = None
    try:
        dashboard, filters = svc.build_dashboard(db, zone_id=zone_id, date_from=date_from, date_to=date_to)
    except ServiceError as e:
        error = str(e)
        dashboard, filters = svc.build_dashboard(db)

    area_rows = dashboard.get_totals_by_zone()
    monthly = dashboard.monthly_collected_vs_accepted()
    materials = dashboard.material_totals()
    sorting_counts = dashboard.sorting_quality_counts()
    insights = dashboard.build_insights()
    zones = list(db.scalars(select(ServiceZone).order_by(ServiceZone.name)))

    return render(
        request,
        "analytics/dashboard.html",
        {
            "dashboard": dashboard,
            "filters": filters,
            "zones": zones,
            "area_rows": area_rows,
            "monthly": monthly,
            "materials": materials,
            "sorting_counts": sorting_counts,
            "insights": insights,
            "error": error,
            "trace_url": _trace_url,
        },
    )


@router.get("/records")
def analytics_records(
    request: Request,
    db: DbSession,
    zone_id: str = "",
    date_from: str = "",
    date_to: str = "",
    material_id: str = "",
    sorting: str = "",
    acceptance: str = "",
):
    error = None
    try:
        records, filters, summary = svc.trace_handovers(
            db,
            zone_id=zone_id,
            date_from=date_from,
            date_to=date_to,
            material_id=material_id,
            sorting=sorting,
            acceptance=acceptance,
        )
    except ServiceError as e:
        error = str(e)
        records, filters, summary = svc.trace_handovers(db)

    zones = list(db.scalars(select(ServiceZone).order_by(ServiceZone.name)))
    materials = material_service.list_categories(db)
    return render(
        request,
        "analytics/records.html",
        {
            "records": records,
            "filters": filters,
            "summary": summary,
            "zones": zones,
            "materials": materials,
            "error": error,
        },
    )

"""Feature #3: Nearby Recycling Centre Map (owner: Neha)

MVC files for this feature:
    Model      -> app/models/centre.py (CollectionCentre, from #14) - no new tables
    Service    -> app/services/centre_service.py   search_centres(..., material_ids=[...])
    Controller -> this file                         URL /map
    View       -> app/templates/map/index.html + static/js/centre_map.js  (Leaflet + OpenStreetMap)

Everyone (even logged-out visitors) can use the map. Only active centres are shown.
Filters: accepted materials (a centre must accept every ticked material) and a name/area search.
In the browser, "Use my location" sorts centres by distance and can hide those further than a radius;
the location never leaves the browser.
"""
from fastapi import APIRouter, Query, Request

from app.dependencies import DbSession
from app.services import centre_service, material_service
from app.templating import render

router = APIRouter(prefix="/map", tags=["#3 Centre map"])


def _centre_json(centre) -> dict:
    return {
        "id": centre.id,
        "name": centre.name,
        "address": centre.address,
        "lat": centre.latitude,
        "lng": centre.longitude,
        "hours": centre.opening_hours,
        "phone": centre.phone,
        "materials": [m.name for m in centre.materials],
        "url": f"/centres/{centre.id}",
    }


@router.get("")
def centre_map(request: Request, db: DbSession, q: str = "", material: list[str] = Query(default=[])):
    material_ids = sorted({int(m) for m in material if m.isdigit()})
    centres = centre_service.search_centres(db, keyword=q, material_ids=material_ids)
    ctx = {
        "centres": centres,
        "mapped": [_centre_json(c) for c in centres if c.latitude is not None and c.longitude is not None],
        "materials": material_service.list_categories(db),
        "material_ids": material_ids,
        "q": q,
    }
    return render(request, "map/index.html", ctx)

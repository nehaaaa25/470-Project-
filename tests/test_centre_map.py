"""Feature #3: Nearby Recycling Centre Map."""
import json
import re

from app.models import CollectionCentre, MaterialCategory


def _setup(db):
    paper, glass, ewaste = (MaterialCategory(name=n) for n in ("Paper", "Glass", "E-waste"))
    db.add_all([
        CollectionCentre(name="Paper & Glass Hub", address="Mohakhali", opening_hours="Sat-Thu 9-17",
                         processing_capacity_kg=100, latitude=23.7781, longitude=90.4057, materials=[paper, glass]),
        CollectionCentre(name="Paper Point", address="Gulshan-1", opening_hours="Daily 8-20", phone="01700",
                         processing_capacity_kg=100, latitude=23.7806, longitude=90.4167, materials=[paper]),
        CollectionCentre(name="E-Centre", address="Tejgaon", opening_hours="Sun-Thu 10-16",
                         processing_capacity_kg=100, materials=[ewaste]),  # no map location yet
        CollectionCentre(name="Closed Hub", address="Banani", opening_hours="-", processing_capacity_kg=100,
                         latitude=23.79, longitude=90.40, materials=[paper], is_active=False),
    ])
    db.commit()
    return paper, glass, ewaste


def _map_data(html: str) -> list[dict]:
    raw = re.search(r'<script id="centre-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    return json.loads(raw)


def test_map_is_public_and_shows_active_centres(client, db):
    _setup(db)
    r = client.get("/map")  # no login needed
    assert r.status_code == 200
    assert 'integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="' in r.text  # Leaflet with SRI
    data = _map_data(r.text)
    assert {c["name"] for c in data} == {"Paper & Glass Hub", "Paper Point"}  # only active ones with a location
    hub = next(c for c in data if c["name"] == "Paper & Glass Hub")
    assert (hub["lat"], hub["lng"], hub["hours"], hub["materials"]) == (23.7781, 90.4057, "Sat-Thu 9-17", ["Glass", "Paper"])
    assert hub["url"].startswith("/centres/")
    assert "E-Centre" in r.text and "No map location yet" in r.text  # listed, but not on the map
    assert "Closed Hub" not in r.text


def test_material_filter_needs_every_ticked_material(client, db):
    paper, glass, ewaste = _setup(db)
    names = lambda params: {c["name"] for c in _map_data(client.get("/map", params=params).text)}  # noqa: E731
    assert names({"material": [paper.id]}) == {"Paper & Glass Hub", "Paper Point"}
    assert names({"material": [paper.id, glass.id]}) == {"Paper & Glass Hub"}
    assert names({"material": [glass.id, ewaste.id]}) == set()
    assert "No centre matches these filters" in client.get("/map", params={"material": [glass.id, ewaste.id]}).text
    assert names({"q": "gulshan"}) == {"Paper Point"}
    assert names({"material": ["abc", ""]}) == {"Paper & Glass Hub", "Paper Point"}  # junk is ignored


def test_names_cannot_break_out_of_the_json(client, db):
    paper = MaterialCategory(name="Paper")
    db.add(CollectionCentre(name="</script><script>alert(1)</script>", address="x", opening_hours="x",
                            processing_capacity_kg=1, latitude=23.7, longitude=90.4, materials=[paper]))
    db.commit()
    html = client.get("/map").text
    assert "<script>alert(1)" not in html
    assert _map_data(html)[0]["name"] == "</script><script>alert(1)</script>"

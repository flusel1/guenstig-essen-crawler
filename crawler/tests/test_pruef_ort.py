import io

from guenstig_crawler import pruef_ort


class FakeStore:
    def regions(self):
        return [{"name": "München", "lat": 48.1374, "lng": 11.5755, "radius_km": 12},
                {"name": "Landkreis Fürstenfeldbruck", "lat": 48.21, "lng": 11.26, "radius_km": 15}]

    def known_restaurants(self, ids):
        return {"a": {}, "b": {}}

    def dish_prices(self, ids):
        return {"a": [5.0, 8.5, 9.9], "b": [4.5]}


def test_report_lochhausen(monkeypatch):
    found = [
        {"id": "a", "name": "Wirt", "lat": 48.1795, "lng": 11.4065, "website": "https://a.de", "amenity": "restaurant"},
        {"id": "b", "name": "Imbiss", "lat": 48.181, "lng": 11.41, "website": "https://b.de", "amenity": "fast_food"},
        {"id": "c", "name": "Pizza", "lat": 48.18, "lng": 11.40, "website": "https://c.de", "amenity": "restaurant"},
        {"id": "d", "name": "Café", "lat": 48.178, "lng": 11.405, "website": "", "amenity": "cafe"},
    ]
    monkeypatch.setattr(pruef_ort, "fetch_restaurants", lambda *a: found)
    out = io.StringIO()
    rows = pruef_ort.report(48.179, 11.406, 1500, FakeStore(), out=out)
    text = out.getvalue()
    assert "Landkreis Fürstenfeldbruck" in text and "München" not in text.splitlines()[0].split("durch")[1]
    st = {r["name"]: r["status"] for r in rows}
    assert st["Wirt"] == "2 Gerichte ab 8.50 €"
    assert st["Imbiss"].startswith("geprüft, keine")
    assert st["Pizza"] == "noch nicht geprüft"
    assert st["Café"] == "keine Webseite in OpenStreetMap"
    assert rows[0]["name"] == "Wirt"


def test_report_shows_manual_entries(monkeypatch):
    monkeypatch.setattr(pruef_ort, "fetch_restaurants", lambda *a: [])
    monkeypatch.setattr(pruef_ort, "EXTRA_WEBSITES", {
        "osm-manuell-x": {"name": "Vinzenzmurr", "lat": 48.1932, "lng": 11.3724,
                          "website": "https://vinzenzmurr.de/"}})
    rows = pruef_ort.report(48.193, 11.372, 1500, FakeStore(), out=io.StringIO())
    assert [r["name"] for r in rows] == ["Vinzenzmurr"]


def test_db_report_zaehlt_und_filtert_umkreis():
    class DbStore(FakeStore):
        def restaurants_in_box(self, lat, lng, radius_m):
            return [{"id": "a", "lat": 49.385, "lng": 8.37, "website": "https://a.de", "checked_at": "x"},
                    {"id": "b", "lat": 49.386, "lng": 8.371, "website": "https://b.de", "checked_at": None},
                    {"id": "e", "lat": 49.42, "lng": 8.42, "website": "", "checked_at": None}]  # Ecke, > 5 km

        def nearby(self, lat, lng, radius_m):
            return [{"id": "a", "lat": 49.385, "lng": 8.37, "dishes": []},
                    {"id": "e", "lat": 49.42, "lng": 8.42, "dishes": []}]

    out = io.StringIO()
    res = pruef_ort.db_report(49.385, 8.37, 5000, DbStore(), out=out)
    assert res == {"all": 2, "web": 2, "dishes": 1}
    text = out.getvalue()
    assert "1 davon noch nie geprüft" in text
    assert '"id":"a"' in text and '"id":"e"' not in text


def test_report_adds_db_only_rows_and_survives_overpass(monkeypatch):
    def broken(*a):
        raise RuntimeError("kein Server")
    monkeypatch.setattr(pruef_ort, "fetch_restaurants", broken)
    monkeypatch.setattr(pruef_ort, "EXTRA_WEBSITES", {})

    class Store(FakeStore):
        def restaurants_near(self, lat, lng, radius_m):
            return [{"id": "osm-ovt-1", "name": "Nemo", "lat": 49.3856, "lng": 8.3917,
                     "website": "https://x.de"},
                    {"id": "osm-ovt-2", "name": "Weit weg", "lat": 49.5, "lng": 8.6, "website": ""}]
    out = io.StringIO()
    rows = pruef_ort.report(49.3856, 8.3762, 5000, Store(), out=out)
    assert [r["name"] for r in rows] == ["Nemo"]
    assert rows[0]["status"] == "noch nicht geprüft"
    assert "https://x.de" in out.getvalue()

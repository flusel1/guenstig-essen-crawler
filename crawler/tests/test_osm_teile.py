import math

from guenstig_crawler import osm


def test_tiles_cover_big_circle():
    lat, lng, R = 52.52, 13.405, 22_000
    centers = osm.tile_centers(lat, lng, R)
    m = 111_320 * math.cos(math.radians(lat))
    # jeder Punkt im großen Kreis liegt in mindestens einem Teilkreis
    for a in range(0, 360, 7):
        for d in range(0, R + 1, 1500):
            plat = lat + d * math.sin(math.radians(a)) / 111_320
            plng = lng + d * math.cos(math.radians(a)) / m
            assert any(math.hypot((plat - c[0]) * 111_320, (plng - c[1]) * m) <= osm.TILE_RADIUS_M + 1
                       for c in centers)


def test_big_radius_split_and_deduped(monkeypatch):
    calls = []

    def fake_servers(query):
        calls.append(query)
        return [{"id": "a", "lat": 52.52, "lng": 13.405},          # Mitte, in jedem Teil
                {"id": "far", "lat": 52.9, "lng": 13.405}]          # 42 km weg
    monkeypatch.setattr(osm, "_try_servers", fake_servers)
    found = osm.fetch_restaurants(52.52, 13.405, 22_000)
    assert len(calls) == len(osm.tile_centers(52.52, 13.405, 22_000)) > 1
    assert [r["id"] for r in found] == ["a"]


def test_small_radius_single_query(monkeypatch):
    calls = []
    monkeypatch.setattr(osm, "_try_servers", lambda q: calls.append(q) or [{"id": "x"}])
    assert osm.fetch_restaurants(48.1, 11.5, 12_000) == [{"id": "x"}]
    assert len(calls) == 1

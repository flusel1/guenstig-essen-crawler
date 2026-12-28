from guenstig_crawler.overture import to_restaurant
from guenstig_crawler.positionen import POSITIONEN, corrected, fix_stored

RID, P = next(iter(POSITIONEN.items()))


class Store:
    def __init__(self):
        self.saved = []

    def restaurants_for_refresh(self):
        return [{"id": RID, "name": "A", "lat": 49.6, "lng": 8.6},
                {"id": "osm-node-1", "name": "B", "lat": 49.6, "lng": 8.6}]

    def save_position(self, rid, lat, lng):
        self.saved.append((rid, lat, lng))


def test_nur_bekannte_lokale_werden_versetzt():
    s = Store()
    assert fix_stored(s, save=False) == [RID] and s.saved == []
    assert fix_stored(s, save=True) == [RID] and s.saved == [(RID, P["lat"], P["lng"])]


def test_schon_beim_eintragen_richtig():
    p = {"id": RID.removeprefix("osm-ovt-"), "name": "A", "lat": 49.6, "lng": 8.6, "website": "https://a.de"}
    assert (to_restaurant(p)["lat"], to_restaurant(p)["lng"]) == (P["lat"], P["lng"])
    assert corrected({"id": "x", "lat": 1, "lng": 2}) == {"id": "x", "lat": 1, "lng": 2}


def test_punkte_liegen_rund_um_mannheim():
    assert all(49.40 < p["lat"] < 49.60 and 8.38 < p["lng"] < 8.65 for p in POSITIONEN.values())

from guenstig_crawler.doppelt import without_duplicates


class FakeStore:
    def __init__(self, rows):
        self.rows = rows

    def restaurants_near(self, lat, lng, radius_m):
        return self.rows


def lokal(rid, name, website, lat=48.26, lng=11.434):
    return {"id": rid, "name": name, "website": website, "lat": lat, "lng": lng}


def ids(new, stored=()):
    return [r["id"] for r in without_duplicates(new, FakeStore(list(stored)), 48.26, 11.434, 5000)]


def test_schon_aus_overture_da():
    stored = [lokal("osm-ovt-1", "Gasthof Drei Rosen", "https://www.dreirosen.de/")]
    new = [lokal("osm-node-1", "Drei Rosen", "http://dreirosen.de/karte", lat=48.2605),
           lokal("osm-node-2", "Zieglerbräu", "https://zieglerbraeu.de")]
    assert ids(new, stored) == ["osm-node-2"]


def test_nur_bäckerei_gemeinsam_ist_kein_doppel():
    stored = [lokal("osm-ovt-1", "Josef Hartmann Bäckerei", "https://florian-hartmann.info")]
    new = [lokal("osm-node-1", "Jona-B Bäckerei & Markt", "https://jona-b.de", lat=48.2604)]
    assert ids(new, stored) == ["osm-node-1"]


def test_punkt_und_gebaeude_nur_einmal():
    new = [lokal("osm-node-1", "Kochwirt", "https://kochwirt.de"),
           lokal("osm-way-9", "Gasthaus Kochwirt", "https://www.kochwirt.de/", lat=48.2602)]
    assert ids(new) == ["osm-node-1"]
    assert ids(new[1:], new[:1]) == []


def test_filialen_und_zwei_lokale_eines_hotels_bleiben():
    new = [lokal("osm-node-1", "Pizza Uno", "https://uno.de"),
           lokal("osm-node-2", "Pizza Uno", "https://uno.de", lat=48.27),
           lokal("osm-node-3", "Seeblick", "https://hotel.de"),
           lokal("osm-node-4", "Kaminstube", "https://hotel.de")]
    assert ids(new) == ["osm-node-1", "osm-node-2", "osm-node-3", "osm-node-4"]


def test_store_ohne_umkreissuche():
    new = [lokal("osm-node-1", "Kochwirt", "https://kochwirt.de")]
    assert without_duplicates(new, object(), 48.26, 11.434, 5000) == new

"""Overture als zweite Quelle: nur fehlende Lokale mit eigener Webseite (14.12.2026)."""
from guenstig_crawler import overture as ov


def p(i, name, lat, lng, web, conf=0.9):
    return {"id": i, "name": name, "lat": lat, "lng": lng, "website": web, "confidence": conf}


def test_junk_and_chain_sites_dropped():
    places = [p("1", "Bakery Konditorei Biewer", 49.38, 8.37, "http://www.tchibo.de/"),
              p("2", "Holzmüller", 48.19, 11.37, "https://www.gelbeseiten.de/gsbiz/ab9"),
              p("3", "Bambus Viet", 49.38, 8.37, "https://share.google/T9O7"),
              p("4", "EAT HAPPY", 48.19, 11.37, "https://www.eathappy.de/standorte/?q=82194"),
              p("5", "Kamps A", 48.10, 11.30, "http://kamps.de"), p("6", "Kamps B", 48.12, 11.30, "http://kamps.de"),
              p("7", "Kamps C", 48.14, 11.30, "http://kamps.de"),
              p("8", "Torcello", 48.168, 11.315, "http://torcello-eichenau.de/")]
    assert [x["name"] for x in ov.usable(places)] == ["Torcello"]


def test_same_site_nearby_only_once():
    places = [p("1", "China Restaurant Zhang", 48.1680, 11.3150, "http://www.china-restaurant-zhang.com", 0.95),
              p("2", "Restaurant Chan", 48.1682, 11.3152, "http://www.china-restaurant-zhang.com/", 0.6)]
    assert [x["id"] for x in ov.usable(places)] == ["1"]


def test_already_known_by_site_or_name():
    known = [{"name": "FLORI", "lat": 48.17314, "lng": 11.32218, "website": "https://www.flori-eichenau.de/"},
             {"name": "Kreta Meer - Schifferstadt", "lat": 49.3850, "lng": 8.3700, "website": ""}]
    assert ov.already_known(p("1", "Flori", 48.1735, 11.3225, "http://flori-eichenau.de"), known)
    # anderer Name, aber dieselbe Webseite in der Nähe
    assert ov.already_known(p("2", "Mikios Tapikos", 49.3852, 8.3701, "http://kretameer.de"),
                            known + [{"name": "Kreta Meer", "lat": 49.385, "lng": 8.37,
                                      "website": "https://kretameer.de"}])
    # ähnlicher Name ganz nah
    assert ov.already_known(p("3", "Kreta Meer", 49.3851, 8.3701, "http://neu.de"), known)
    # wirklich neu
    assert not ov.already_known(p("4", "Takis Taverne", 48.19, 11.36, "http://www.takis-taverne.de"), known)
    # gleicher Allerweltsname weit weg zählt nicht
    assert not ov.already_known(p("5", "Restaurant Kreta", 49.40, 8.40, "http://kreta.de"), known)


def test_row_to_place_and_restaurant_id():
    row = {"id": "abc-123", "names": {"primary": "Torcello"}, "basic_category": "restaurant",
           "websites": ["torcello-eichenau.de/?utm_source=x"], "phones": ["+49 8141 1"],
           "addresses": [{"freeform": "Hauptstr. 1", "postcode": "82223", "locality": "Eichenau"}],
           "bbox": {"xmin": 11.31, "xmax": 11.31, "ymin": 48.16, "ymax": 48.16},
           "confidence": 0.8, "operating_status": "open"}
    place = ov.row_to_place(row)
    assert place["website"] == "https://torcello-eichenau.de/"
    assert place["address"] == "Hauptstr. 1, 82223 Eichenau"
    r = ov.to_restaurant(place)
    assert r["id"] == "osm-ovt-abc-123"  # osm- davor: App zeigt Foto/Route wie bei OSM-Lokalen
    assert ov.row_to_place({**row, "operating_status": "permanently_closed"}) is None
    assert ov.row_to_place({**row, "basic_category": "dental_clinic"}) is None


class FakeStore:
    def __init__(self):
        self.added = []

    def regions(self):
        return [{"name": "Landkreis Fürstenfeldbruck", "lat": 48.21, "lng": 11.26, "radius_km": 15},
                {"name": "Köln", "lat": 50.94, "lng": 6.96, "radius_km": 10}]

    def restaurants_for_refresh(self):
        return [{"id": "osm-node-1", "name": "Pizzeria Riccione", "lat": 48.168, "lng": 11.315,
                 "website": "http://www.pizzeriariccione.de/"}]

    def add_unchecked(self, rows):
        self.added.extend(rows)


def test_import_only_new_and_dry_run():
    places = [p("a", "Riccione", 48.1681, 11.3151, "https://pizzeriariccione.de"),
              p("b", "Torcello", 48.168, 11.318, "http://torcello-eichenau.de/"),
              p("c", "Torcello Kopie", 48.1681, 11.3181, "http://torcello-eichenau.de")]
    store = FakeStore()
    assert ov.import_overture(store, "fürstenfeld", dry_run=True, fetch=lambda *a: places) == 1
    assert store.added == []
    assert ov.import_overture(store, "48.168,11.315,2000", fetch=lambda *a: places) == 1
    assert [r["id"] for r in store.added] == ["osm-ovt-b"]
    assert ov.import_overture(store, "Berlin", fetch=lambda *a: places) == 0


def test_new_in_regions_filter():
    keep = ov.new_in_regions("Fürstenfeldbruck, Speyer", [
        {"name": "Landkreis Fürstenfeldbruck", "lat": 48.21, "lng": 11.26, "radius_km": 15},
        {"name": "Speyer", "lat": 49.312, "lng": 8.405, "radius_km": 6},
        {"name": "Berlin", "lat": 52.52, "lng": 13.40, "radius_km": 22}])
    assert keep({"id": "osm-ovt-1", "lat": 48.168, "lng": 11.315, "checked_at": None})
    assert not keep({"id": "osm-ovt-2", "lat": 48.168, "lng": 11.315, "checked_at": "2026-12-14"})
    assert not keep({"id": "osm-node-3", "lat": 48.168, "lng": 11.315, "checked_at": None})
    assert not keep({"id": "osm-ovt-4", "lat": 52.52, "lng": 13.40, "checked_at": None})
    assert keep({"id": "osm-ovt-5", "lat": 49.32, "lng": 8.41, "checked_at": None})


def test_gleiche_adresse_weit_auseinander_ist_dasselbe_lokal():
    a = {**p("a", "Alte Linde", 47.954, 11.268, "https://www.linde-wieling.de"), "address": "Wieling 5, 82340 Feldafing"}
    b = {**p("b", "Alte Linde", 47.944, 11.285, "https://www.linde-wieling.de"), "address": "Wieling 5, 82340 Feldafing"}
    assert len(ov.usable([a, b])) == 1
    assert ov.already_known(b, [a])
    assert not ov.already_known({**b, "address": "Hauptstr. 1, 82327 Tutzing"}, [a])
    assert ov.address_key("Seestraße") == ("", "")

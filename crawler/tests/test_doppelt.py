from guenstig_crawler.doppelt import remove_stored, without_duplicates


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


def mit_adresse(r, address):
    return {**r, "address": address}


def test_schreibweise_mit_und_ohne_tippfehler():
    new = [lokal("osm-way-1", "Schloßgaststätte Leutstätten", "https://www.hs-gaststaetten.de/"),
           lokal("osm-node-2", "Schlossgaststätte Leutstetten", "https://www.hs-gaststaetten.de/", lat=48.2603)]
    assert ids(new) == ["osm-way-1"]


def test_overture_weit_daneben_aber_gleiche_adresse():
    stored = [mit_adresse(lokal("osm-ovt-1", "Tokyo Sky Running Sushi", "http://tokyo-sky.de/", lat=48.28),
                          "Hauptstrasse 16, 82319 Starnberg")]
    gleich = mit_adresse(lokal("osm-node-1", "Tokyo Sky", "https://tokyo-sky.de/"), "Hauptstraße 16, 82319 Starnberg")
    filiale = mit_adresse(lokal("osm-node-2", "Tokyo Sky", "https://tokyo-sky.de/"), "Seestr. 3, 82211 Herrsching")
    assert ids([gleich], stored) == []
    assert ids([filiale], stored) == ["osm-node-2"]


def test_gespeicherte_doppelte_loeschen_nur_wenn_eindeutig():
    class Store:
        deleted: list = []

        def restaurants_for_refresh(self):
            return [mit_adresse(lokal("osm-ovt-1", "Casa Paese", "https://casapaese.de", lat=48.28),
                                "Jahnstrasse 25, 85221 Dachau"),
                    mit_adresse(lokal("osm-node-1", "Casa Paese", "https://casapaese.de/"), "Jahnstraße 25, 85221 Dachau"),
                    lokal("osm-node-2", "Zieglerbräu", "https://zieglerbraeu.de")]

        def delete_restaurants(self, ids):
            self.deleted.extend(ids)

    store = Store()
    assert remove_stored(store, ["osm-ovt-1=osm-node-1", "osm-node-2=osm-node-1", "osm-node-1=osm-ovt-1",
                                 "fehlt=osm-node-1"]) == ["osm-ovt-1"]
    assert store.deleted == ["osm-ovt-1"]


def test_von_hand_bestaetigtes_doppel():
    from guenstig_crawler import overture as ov
    drop, keep = next(iter(ov.CONFIRMED.items()))

    class Store:
        def restaurants_for_refresh(self):
            return [lokal(drop, "Pizza e Pasta", "http://www.pizza-fuoco.de", lat=48.28),
                    lokal(keep, "Fuoco", "http://www.pizza-fuoco.de/")]

        def delete_restaurants(self, ids):
            self.deleted = ids

    store = Store()
    assert remove_stored(store, [f"{drop}={keep}"]) == store.deleted == [drop]
    place = {"id": drop.removeprefix("osm-ovt-"), "name": "Pizza e Pasta", "website": "http://www.pizza-fuoco.de",
             "lat": 48.28, "lng": 11.434}
    assert ov.already_known(place, [])

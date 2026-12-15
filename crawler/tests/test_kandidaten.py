import io
import json

from guenstig_crawler import kandidaten as k

PULA = """<html><head><title>Restaurant Pula - Restaurant Fürstenfeldbruck</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Restaurant",
"name":"Restaurant Pula","telephone":"+4981418905471",
"address":{"@type":"PostalAddress","streetAddress":"Hubertusstraße 10B","postalCode":"82256",
"addressLocality":"Fürstenfeldbruck"},"geo":{"@type":"GeoCoordinates","latitude":48.1762008,
"longitude":11.2292228}}</script></head><body>Hallo</body></html>"""

MAP_ONLY = """<html><head><meta property="og:title" content="Taverna Ammos - Restaurant München">
</head><body><img src="https://maps.googleapis.com/maps/api/staticmap?center=48.1301,11.5602&zoom=15">
</body></html>"""


def test_parse_json_ld():
    info = k.parse_page(PULA)
    assert info["name"] == "Restaurant Pula"
    assert abs(info["lat"] - 48.1762) < 1e-3 and abs(info["lng"] - 11.2292) < 1e-3
    assert info["address"] == "Hubertusstraße 10B, 82256 Fürstenfeldbruck"
    assert info["phone"] == "+4981418905471"


def test_parse_map_fallback():
    info = k.parse_page(MAP_ONLY)
    assert info["name"] == "Taverna Ammos"
    assert (info["lat"], info["lng"]) == (48.1301, 11.5602)


def test_similar():
    assert k.similar("Restaurant Pula", "Pula")
    assert k.similar("Gaststätte Amperlust", "Amperlust")
    assert not k.similar("Restaurant Pula", "Pizzeria Roma")
    assert not k.similar("Pizzeria", "Pizzeria Roma")  # nur Allerweltswörter zählen nicht


def test_load_kandidaten_dedup(tmp_path):
    p = tmp_path / "k.txt"
    p.write_text("# Kommentar\nhttps://a.eatbu.com/?lang=en\nhttps://A.eatbu.com/\n\nb.metro.rest\n")
    assert k.load_kandidaten(p) == ["https://a.eatbu.com/", "https://b.metro.rest/"]


class Resp:
    def __init__(self, text):
        self.text = text


class Fetcher:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        return Resp(self.pages[url]) if url in self.pages else None


class Store:
    def __init__(self, db, prices=None):
        self.db, self.prices = db, prices or {}

    def regions(self):
        return [{"name": "Landkreis Fürstenfeldbruck", "lat": 48.21, "lng": 11.26, "radius_km": 15}]

    def restaurants_near(self, lat, lng, r):
        return self.db

    def dish_prices(self, ids):
        return {i: self.prices[i] for i in ids if i in self.prices}

    def known_restaurants(self, ids):
        return {r["id"]: r for r in self.db if r["id"] in ids}


def run(store, pages, osm):
    out = io.StringIO()
    res = k.run(store, Fetcher(pages), urls=list(pages) + ["https://tot.eatbu.com/"],
                osm_fetch=lambda *a: osm, out=out)
    return res, out.getvalue()


def test_run_ordnet_osm_lokal_ohne_webseite_zu(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {})
    osm = [{"id": "osm-node-1", "name": "Pula", "lat": 48.17625, "lng": 11.22925, "website": "",
            "address": "Hubertusstr. 10b, 82256 Fürstenfeldbruck", "phone": ""},
           {"id": "osm-node-2", "name": "Döner Eck", "lat": 48.1763, "lng": 11.2293, "website": ""}]
    res, text = run(Store([]), {"https://restaurant-pula.metro.rest/": PULA}, osm)
    assert len(res) == 1
    e = res[0]
    assert e["id"] == "osm-node-1" and e["website"] == "https://restaurant-pula.metro.rest/"
    assert e["phone"] == "+4981418905471"
    assert "Seite nicht erreichbar" in text
    js = text.split("NACHTRAG-JSON-START")[1].split("NACHTRAG-JSON-ENDE")[0]
    assert json.loads(js) == res


def test_run_db_zwilling_vor_osm_und_webseite_mit_gerichten_bleibt(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {})
    osm = [{"id": "osm-node-1", "name": "Pula", "lat": 48.17625, "lng": 11.22925, "website": ""}]
    db = [{"id": "osm-ovt-x", "name": "Restaurant Pula", "lat": 48.1762, "lng": 11.2292,
           "website": "https://pula-alt.de", "checked_at": "2026-12-01"}]
    res, text = run(Store(db), {"https://restaurant-pula.metro.rest/": PULA}, osm)
    assert res == [] and "hat eigene Webseite" in text  # Zwilling gefunden, eigene Seite bleibt
    _, e = k.decide({"url": "https://restaurant-pula.metro.rest/"}, db[0] | {"in_db": True}, {},
                    replace_own=True)
    assert e["id"] == "osm-ovt-x" and "alte Webseite ohne Gerichte" in e["hinweis"]
    res, text = run(Store(db, {"osm-ovt-x": [9.5]}), {"https://restaurant-pula.metro.rest/": PULA}, osm)
    assert res == [] and "bleibt" in text


def test_run_ohne_passendes_lokal_und_ausserhalb(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {})
    far = PULA.replace("48.1762008", "52.52").replace("11.2292228", "13.40")
    res, text = run(Store([]), {"https://a.eatbu.com/": PULA, "https://b.eatbu.com/": far},
                    [{"id": "osm-node-9", "name": "Pizzeria Roma", "lat": 48.1762, "lng": 11.2292, "website": ""}])
    assert res == []
    assert "kein passendes Lokal" in text and "außerhalb der Regionen" in text


def test_echte_kandidatenliste_lesbar():
    urls = k.load_kandidaten()
    assert len(urls) > 50 and all(u.startswith("https://") and u.endswith("/") for u in urls)


def test_osm_kreis_wird_wiederverwendet_und_stoerung_entscheidet_nichts(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {})
    calls = []

    def osm(lat, lng, r):
        calls.append(r)
        raise RuntimeError("weg")
    pages = {"https://a.eatbu.com/": PULA, "https://b.eatbu.com/": PULA.replace("Pula", "Pulb")}
    out = io.StringIO()
    res = k.run(Store([]), Fetcher(pages), urls=list(pages), osm_fetch=osm, out=out)
    assert res == [] and "nicht entschieden" in out.getvalue() and "kein passendes" not in out.getvalue()
    ok = []
    res = k.run(Store([]), Fetcher(pages), urls=list(pages),
                osm_fetch=lambda *a: ok.append(1) or [], out=io.StringIO())
    assert len(ok) == 1  # zweite Seite liegt im selben Kreis


def test_allerweltswort_kebab_reicht_nicht():
    assert not k.similar("Moosfelder Döner Kebab-Grill", "Döner & Kebab")


def test_ungelesene_eigene_webseite_bleibt(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {})
    db = [{"id": "osm-ovt-x", "name": "Restaurant Pula", "lat": 48.1762, "lng": 11.2292,
           "website": "https://pula-alt.de", "checked_at": None}]
    res, text = run(Store(db), {"https://restaurant-pula.metro.rest/": PULA}, [])
    assert res == [] and "noch nicht gelesen" in text


def test_kein_zufallstreffer_ueber_wortgrenzen():
    assert not k.similar("Etna Trattoria Bar Grill & More", "T.tang Vietnam Restaurant")
    assert k.similar("Bei-Ling", "Beiling")

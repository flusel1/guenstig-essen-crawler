import io

from guenstig_crawler import websuche as w


def test_parse_answer_filtert_portale():
    text = 'Hier: ```json\n[{"nr": 1, "website": "https://www.pizza-roma.de/"},' \
           '{"nr": 2, "website": "https://www.speisekarte.de/x"},{"nr": 3, "website": null},' \
           '{"nr": 4, "website": "roma-olching.jimdosite.com"},{"nr": 5, "website": "https://facebook.com/r"}]```'
    assert w.parse_answer(text) == {1: "https://www.pizza-roma.de/", 4: "https://roma-olching.jimdosite.com"}
    assert w.parse_answer("keine Ahnung") == {}


P = {"id": "osm-node-1", "name": "Pizzeria Roma", "lat": 48.2, "lng": 11.33,
     "address": "Hauptstraße 5, 82140 Olching", "town": "Olching", "amenity": "restaurant", "website": ""}


def test_page_fits():
    ok = "<html><title>Pizzeria Roma</title><body>Willkommen! Hauptstr. 5, 82140 Olching</body></html>"
    assert w.page_fits(P, ok)
    assert not w.page_fits(P, "<html><body>Pizzeria Roma in Berlin, 10115 Berlin</body></html>")
    assert not w.page_fits(P, "<html><body>Trattoria Milano, 82140 Olching</body></html>")


class Resp:
    def __init__(self, text):
        self.text = text


class Fetcher:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url):
        return Resp(self.pages[url]) if url in self.pages else None


class Store:
    def __init__(self, db=()):
        self.db, self.saved = list(db), []

    def regions(self):
        return [{"name": "Landkreis Fürstenfeldbruck", "lat": 48.21, "lng": 11.26, "radius_km": 15}]

    def restaurants_near(self, lat, lng, r):
        return self.db

    def add_unchecked(self, rows):
        self.saved += rows


class Searcher:
    def __init__(self, answers):
        self.answers, self.prompts, self.searches, self.token_usd = answers, 0, 0, 0.0
        self.asked = []

    def ask(self, group):
        self.prompts += 1
        self.asked.append([p["name"] for p in group])
        return {i: self.answers[p["name"]] for i, p in enumerate(group, 1) if p["name"] in self.answers}


def test_run_sucht_nur_lokale_ohne_webseite_und_speichert_gepruefte(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {"osm-node-9": {}})
    osm = [P,
           P | {"id": "osm-node-2", "name": "Café Mit Seite", "website": "https://cafe.de"},
           P | {"id": "osm-node-3", "name": "Döner Olching", "address": "Bahnhofstr. 1, 82140 Olching"},
           P | {"id": "osm-node-4", "name": "Bäcker", "amenity": "bakery"},
           P | {"id": "osm-node-5", "name": "Zum Zwilling"},
           P | {"id": "osm-node-9", "name": "Schon Nachgetragen"}]
    db = [{"id": "osm-ovt-z", "name": "Gasthaus Zum Zwilling", "lat": 48.2, "lng": 11.33, "website": "x"}]
    pages = {"https://pizza-roma-olching.de/": "<title>Pizzeria Roma</title> 82140 Olching",
             "https://falsch.de/": "<title>Etwas anderes</title>"}
    s = Searcher({"Pizzeria Roma": "https://pizza-roma-olching.de/", "Döner Olching": "https://falsch.de/"})
    store, out = Store(db), io.StringIO()
    res = w.run(store, "Fürstenfeldbruck", Fetcher(pages), searcher=s, osm_fetch=lambda *a: osm, out=out)
    assert s.asked == [["Pizzeria Roma", "Döner Olching"]]
    assert [r["id"] for r in res] == ["osm-node-1"]
    assert store.saved[0]["website"] == "https://pizza-roma-olching.de/" and store.saved[0]["id"] == "osm-node-1"
    assert "verworfen (Name nicht auf der Seite): Döner Olching" in out.getvalue()


def test_zeigen_speichert_nichts_und_deckel(monkeypatch):
    monkeypatch.setattr("guenstig_crawler.osm.EXTRA_WEBSITES", {})
    osm = [P | {"id": f"osm-node-{i}", "name": f"Lokal Nummer{i}"} for i in range(25)]
    s, store, out = Searcher({}), Store(), io.StringIO()
    w.run(store, "48.2,11.33,500", Fetcher({}), searcher=s, osm_fetch=lambda *a: osm, max_prompts=2,
          dry_run=True, out=out)
    assert s.prompts == 2 and store.saved == [] and "Deckel erreicht" in out.getvalue()


def test_adresse_im_impressum():
    pages = {"https://roma.de/": '<title>Pizzeria Roma</title><a href="/impressum">Impressum</a>',
             "https://roma.de/impressum": "Pizzeria Roma GmbH, Hauptstraße 5, 82140 Olching"}
    assert w.check_site(P, "https://roma.de/", Fetcher(pages)) == ""
    assert w.check_site(P, "https://weg.de/", Fetcher(pages)) == "nicht erreichbar"

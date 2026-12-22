import json

from guenstig_crawler.zeiten_vergleich import compare_hours, read_website, run

T = [["09:00", "22:00"]]
OSM = {str(d): T for d in (1, 3, 4, 5, 6)}
WEB = {str(d): T for d in range(2, 7)}


def html(days):
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    spec = [{"dayOfWeek": names[d - 1], "opens": "09:00", "closes": "22:00"} for d in days]
    return ('<script type="application/ld+json">'
            + json.dumps({"@type": "Restaurant", "openingHoursSpecification": spec}) + "</script>")


class Page:
    headers = {"Content-Type": "text/html"}

    def __init__(self, url, text):
        self.url, self.text = url, text


class Fetcher:
    pages = {"https://maya.example/": html(range(2, 7)),
             "https://gleich.example/": html([1]),
             "https://text.example/": "<p>Montag</p><p>11:00 - 22:00 Uhr</p>",
             "https://leer.example/": "<p>Willkommen</p>",
             "https://unter.example/": '<a href="/kontakt">Kontakt</a>',
             "https://unter.example/kontakt": html([1])}

    def get(self, url):
        return Page(url, self.pages[url]) if url in self.pages else None


def test_compare_maya():
    assert compare_hours(OSM, WEB) == {"fehlt": [2], "zuviel": [1]}
    assert compare_hours(WEB, WEB) == {}


def test_compare_uhrzeit():
    assert compare_hours({"1": [["11:00", "22:00"]]}, {"1": [["11:00", "22:30"]]}) == {}
    assert compare_hours({"1": [["11:00", "22:00"]]}, {"1": [["11:00", "14:00"], ["17:00", "22:00"]]}) == {"uhrzeit": [1]}
    assert compare_hours({"1": [["17:00", "00:00"]]}, {"1": [["17:00", "23:59"]]}) == {}
    assert compare_hours({"1": T}, {"1": T, "2": [["00:00", "00:00"]]}) == {}  # 00:00–00:00 = zu


def test_read_website():
    f = Fetcher()
    assert read_website("maya.example/", f) == ("gelesen", WEB)
    assert read_website("https://unter.example/", f) == ("gelesen", {"1": T})
    assert read_website("https://text.example/", f) == ("nur_text", {})
    assert read_website("https://leer.example/", f) == ("keine", {})
    assert read_website("https://weg.example/", f) == ("offline", {})


def test_run_liest_nur(capsys):
    def lokal(i, site, hours):
        return {"id": i, "name": i, "address": "", "website": site, "hours": hours}

    class Store:  # kennt nur Lesen: jeder Schreibversuch würde scheitern
        def restaurants_with_osm_hours(self):
            return [lokal("maya", "https://maya.example/", OSM), lokal("gleich", "https://gleich.example/", {"1": T}),
                    lokal("a", "https://filiale.example/", OSM), lokal("b", "https://filiale.example", OSM)]

    stats = run(Store(), workers=2, fetcher_factory=Fetcher)
    assert (stats["gelesen"], stats["gleich"], stats["anderer_tag"]) == (2, 1, 1)
    assert "ABWEICHUNG | maya |" in capsys.readouterr().err


# --- Regel: maschinenlesbare Webseiten-Zeiten gelten vor OSM (refresh.py) ---

def test_usable_schema_hours():
    from guenstig_crawler.website_hours import usable_schema_hours as gut
    assert gut(WEB) == WEB
    assert gut({**WEB, "7": [["00:00", "00:00"]]}) == WEB  # Sonntag zu
    assert gut({str(d): [["09:00", "17:00"]] for d in range(1, 8)}) == {}  # Vorlage
    assert gut({str(d): [["00:00", "23:59"]] for d in range(1, 8)}) == {}
    assert gut({"7": [["10:00", "14:00"]]}) == {}
    assert gut({"2": [["05:00", "09:00"]], "3": [["05:00", "09:00"]]}) == {}  # AM/PM-Fehler


EXTRA_METHODEN: dict = {}  # von test_zeiten_text.py gesetzt


def _refresh(monkeypatch, rows):
    from guenstig_crawler import refresh as mod
    from guenstig_crawler.fetch import MenuSource

    class Store:
        zeiten, karten = [], []

        def restaurants_for_refresh(self):
            return rows

        def save_restaurant(self, r, prints, dishes):
            self.karten.append((r["id"], r["hours"], "web_hours" in r))

        def save_web_hours(self, rid, hours):
            self.zeiten.append((rid, hours))

    def sources(website, fetcher):
        page = fetcher.get(website)
        return [MenuSource(website, "html", text="", html=page.text, final_url=page.url)] if page else []

    monkeypatch.setattr(mod, "collect_menu_sources", sources)
    for name, f in EXTRA_METHODEN.items():
        setattr(Store, name, f)
    store = Store()
    store.zeiten, store.karten = [], []
    mod.run_refresh(store, None, workers=1, fetcher_factory=Fetcher)
    return store


def _lokal(i, site, hours=OSM, web=None):
    return {"id": i, "name": i, "lat": 0, "lng": 0, "address": "", "phone": "", "website": site, "hours": hours,
            "web_hours": web, "fingerprint": {}, "checked_at": None, "dishes": 0, "offers": 0, "regular_prices": []}


def test_refresh_speichert_webseiten_zeiten(monkeypatch):
    s = _refresh(monkeypatch, [_lokal("maya", "https://maya.example/")])
    assert s.zeiten == [("maya", WEB)]
    assert s.karten == [("maya", OSM, False)]  # OSM-Zeiten bleiben erhalten


def test_refresh_schreibt_nur_bei_unterschied(monkeypatch):
    assert _refresh(monkeypatch, [_lokal("maya", "https://maya.example/", web=WEB)]).zeiten == []
    assert _refresh(monkeypatch, [_lokal("leer", "https://leer.example/")]).zeiten == []
    assert _refresh(monkeypatch, [_lokal("weg", "https://weg.example/", web=WEB)]).zeiten == []  # offline


def test_refresh_zeiten_verschwunden(monkeypatch):
    # mit OSM-Zeiten: zurück auf OSM; ohne: von der KI gelesene Zeiten behalten
    assert _refresh(monkeypatch, [_lokal("a", "https://leer.example/", web=WEB)]).zeiten == [("a", None)]
    assert _refresh(monkeypatch, [_lokal("a", "https://leer.example/", hours={}, web=WEB)]).zeiten == []


def test_refresh_filialen_und_handeintrag(monkeypatch):
    from guenstig_crawler import refresh as mod
    filialen = [_lokal("a", "https://maya.example/"), _lokal("b", "https://maya.example")]
    assert _refresh(monkeypatch, filialen).zeiten == []
    monkeypatch.setattr(mod, "EXTRA_WEBSITES", {"hand": {"opening_hours": "Mo 09:00-10:00"}})
    assert _refresh(monkeypatch, [_lokal("hand", "https://maya.example/")]).zeiten == []

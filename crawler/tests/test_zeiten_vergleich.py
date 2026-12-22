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

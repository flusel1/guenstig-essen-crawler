"""Ketten: jede Filiale bekommt ihre eigene Karte (Fall Ruff's, 27.12.2026)."""
from guenstig_crawler import refresh as rf
from guenstig_crawler.filialen import Branches, View, is_full_card, links_beside_address, parse_address, parts_of
from guenstig_crawler.fetch import MenuSource

HOME = "https://kette.de/"


def lokal(rid, address, lat=48.15, lng=11.57, website=HOME, **more):
    return {"id": rid, "name": rid, "address": address, "lat": lat, "lng": lng, "website": website, **more}


ROWS = [lokal("tuerken", "Türkenstraße 63, 80799 München"),
        lokal("essen", "Rüttenscheider Straße 120, 45131 Essen", 51.43, 7.0),
        lokal("occam", "Occamstraße 4, 80802 München", 48.161, 11.589),
        lokal("einzeln", "Hauptstraße 1, 80331 München", website="https://einzeln.de/")]


class Answer:
    def __init__(self, url, text, pdf=False):
        self.url, self.text, self.content = url, text, text.encode()
        self.headers = {"Content-Type": "application/pdf" if pdf else "text/html"}


class Web:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url):
        self.asked.append(url)
        page = self.pages.get(url)
        return Answer(url, page, url.endswith(".pdf")) if page is not None else None


PRICES = "".join(f"<p>Burger {i}</p><p>{i},90 €</p>" for i in range(7, 16))
PAGES = {
    HOME: '<nav><a href="/menue/">Menü</a><a href="/standorte/">Standorte</a>'
          '<a href="/restaurant-essen/">Restaurant Essen</a></nav><p>Willkommen bei der Kette, schön dass du da bist</p>',
    HOME + "menue/": PRICES,
    HOME + "restaurant-essen/": '<p>Rüttenscheider Straße 120, 45131 Essen</p><a href="/karte-e.pdf">Tischkarte</a>',
    HOME + "karte-e.pdf": "x", HOME + "imbisskarte.pdf": "x",
    HOME + "standorte/": '<div><p>Türkenstr. 63<br>80799 München</p><a href="/maxvorstadt/">Details</a></div>'
                         '<div><p>Occamstraße 4<br>80802 München</p><a href="/schwabing/">Details</a></div>',
    HOME + "maxvorstadt/": '<p>Türkenstraße 63, 80799 München</p><a href="/imbisskarte.pdf">Imbiss-Karte</a>',
    HOME + "schwabing/": "<p>Occamstraße 4, 80802 München</p><p>Schwabing ist schön</p>",
}


def urls(part):
    return [s.url for s in part.sources]


def test_eigene_karte_und_keine_aus_der_stadt_essen():
    parts = {p.group[0]["id"]: p for p in parts_of(ROWS[:3], Branches(ROWS), Web(PAGES))}
    assert urls(parts["tuerken"]) == [HOME + "imbisskarte.pdf"] and parts["tuerken"].own
    assert urls(parts["essen"]) == [HOME + "karte-e.pdf"] and parts["essen"].own
    # Filialseite ohne Karte: allgemeine Karte, aber nicht die aus Essen
    assert not parts["occam"].own
    assert HOME + "menue/" in urls(parts["occam"])
    assert not any("essen" in u or "karte-e" in u for u in urls(parts["occam"]))


def test_einzelnes_lokal_wie_bisher():
    seen = []
    part, = parts_of([ROWS[3]], Branches(ROWS), None, lambda website, fetcher: seen.append(website) or ["x"])
    assert seen == ["https://einzeln.de/"] and part.sources == ["x"] and not part.stale


def test_gleiches_lokal_doppelt_in_osm_ist_keine_kette():
    rows = [lokal("a", "Occamstraße 4, 80802 München"), lokal("b", "", 48.1501, 11.5701)]
    assert Branches(rows).view(rows[0]) is None


def sicht(address, *others):
    return View(parse_address(address), [parse_address(a) for a in others])


def test_essen_ist_meist_keine_stadt():
    v = sicht("Türkenstraße 63, 80799 München", "Marktplatz 1, 70173 Stuttgart")
    for u in ("/essen/", "/essen-trinken/", "/speisekarte/essen", "/unser-essen/", "/mittagessen.pdf"):
        assert not v.is_foreign("https://k.de" + u), u
    for u in ("/restaurant-essen/", "/essen-hbf.php", "/standorte/essen/", "/karte-stuttgart.pdf"):
        assert v.is_foreign("https://k.de" + u), u


def test_strasse_im_dateinamen():
    v = sicht("Krebsgasse 8, 50667 Köln", "Ehrenstraße 5, 50672 Köln", "Wall 3, 42103 Wuppertal")
    assert v.is_own("https://k.de/Koeln-Krebsgasse-Speisekarte.pdf")
    assert v.is_foreign("https://k.de/Koeln-Ehrenstrasse-Speisekarte.pdf")
    assert v.is_foreign("https://k.de/Wuppertal-Speisekarte.pdf")
    assert not v.is_foreign("https://k.de/Koeln-Speisekarte.pdf")


def test_filialnamen_aus_den_adressen_der_seiten():
    rows = [lokal("a", "Große Bergstraße 177, 22767 Hamburg", 53.55, 9.94, "http://hub.de/altona.html"),
            lokal("b", "Merkenstraße 41, 22117 Hamburg", 53.54, 10.1, "http://hub.de/billstedt.html")]
    v = Branches(rows).view(rows[0])
    assert v.is_own("http://hub.de/files/altona_karte.pdf")
    assert v.is_foreign("http://hub.de/files/billstedt_karte.pdf")
    assert not v.is_foreign("http://hub.de/files/mittagstisch.pdf")


def test_kasten_mit_zwei_adressen_zaehlt_nicht():
    html = '<div><p>Türkenstr. 63, 80799 München</p><p>Occamstr. 4, 80802 München</p><a href="/x/">Mehr</a></div>'
    assert links_beside_address(html, HOME, sicht("Türkenstraße 63, 80799 München")) == []
    assert not sicht("Türkenstraße 6, 80799 München").has_address("Türkenstraße 63, 80799 München")


def test_filialseite_behaelt_eigene_unterseiten():
    """Call a Pizza: /dachau/mittagsmenus gehört zur Filiale, /menue/ ist die allgemeine Karte."""
    seite = HOME + "dachau/"
    rows = [lokal("a", "Römerstraße 3, 85221 Dachau", 48.26, 11.43, seite),
            lokal("b", "Hauptstraße 9, 82008 Unterhaching", 48.06, 11.61, HOME + "unterhaching/")]
    web = Web({seite: PRICES + '<p>Römerstraße 3</p><a href="/dachau/mittagsmenus">Mittagsmenüs</a><a href="/menue/">Menü</a>',
               seite[:-1] + "/mittagsmenus": PRICES, HOME + "menue/": PRICES + "<p>Extra 9,90 €</p>"})
    rows[0]["fingerprint"] = {seite: "1", seite + "mittagsmenus": "1", HOME + "menue/": "1"}
    part, = parts_of(rows[:1], Branches(rows), web)
    assert urls(part) == [seite, seite + "mittagsmenus"] and part.stale == {HOME + "menue/"}


def test_nur_vollstaendige_karten_zaehlen():
    def karte(name, prices=12):
        return MenuSource(HOME + name, "html", text="\n".join(f"Gericht {i} 9,{i:02d} €" for i in range(prices)))
    assert is_full_card(karte("karte-schwabing"))
    assert is_full_card(karte("Speisekarte_Aktion_5"))
    for name in ("Silvester-Menue", "mittagstisch-uhlenhorst", "Datenschutz-Cookie-Richtlinie", "speisekarte-weihnachten"):
        assert not is_full_card(karte(name)), name
    assert not is_full_card(karte("karte", 5))


def test_bestellseiten_und_signierte_adressen_zaehlen_nicht():
    kasten = '<div><p>Türkenstr. 63, 80799 München</p><a href="%s">Karte</a></div>'
    for link in ("/order/?shop=1", "/karte.pdf?Expires=1&Key-Pair-Id=K"):
        web = Web({HOME: kasten % link, HOME + link[1:]: "<p>Türkenstraße 63</p>" + PRICES})
        part, = parts_of(ROWS[:1], Branches(ROWS), web)
        assert not part.own, link


def test_name_der_kette_ist_keine_filiale():
    rows = [lokal("a", "Aachener Straße 702, 50933 Köln", 50.93, 6.88, "https://tacoloco.de"),
            lokal("b", "", 50.87, 6.87, "https://tacoloco.de/taco-loco-huerth/")]
    v = Branches(rows).view(rows[0])
    assert not v.is_foreign("https://tacoloco.de/uploads/Speisekarte_Taco_Loco.pdf")
    assert v.is_foreign("https://tacoloco.de/karte-huerth.pdf")


def test_geschaetzter_ort_verwirft_keine_nachbarstadt():
    rows = [lokal("a", "", 53.65, 9.9, "https://viet.de/"),
            lokal("b", "Damm 1, 20095 Hamburg", 53.55, 10.0, "https://viet.de/x"),
            lokal("c", "Markt 2, 25421 Pinneberg", 53.655, 9.8, "https://anders.de/")]
    v = Branches(rows).view(rows[0])
    assert v.own.city == "pinneberg" and not v.own.city_sure
    assert not v.is_foreign("https://viet.de/karte-hamburg.html")
    assert v.is_foreign("https://viet.de/karte-bochum.html")


class Store:
    def __init__(self, old):
        self.old, self.saved = old, []

    def dishes_of(self, rid):
        return [dict(d) for d in self.old]

    def save_restaurant(self, row, prints, dishes):
        self.saved.append((row["id"], prints, dishes))


def handle(old, sources, stale, own, found=()):
    class KI:
        def extract(self, source):
            return [dict(d) for d in found]
    store = Store(old)
    r = lokal("x", "", fingerprint={"menue": sources[0].price_fingerprint, "fremd": "1"}, dishes=len(old))
    stats = {"checked": 0, "unchanged": 0, "updated": 0, "ai_calls": 0, "skipped": 0}
    rf._handle([r], sources, store, KI(), stats, [5], 0, stale=stale, own=own)
    return store.saved, stats


def gericht(name, price, source):
    return {"name": name, "price": price, "category": "Hauptgericht", "source": source}


def test_fremde_gerichte_fallen_ohne_ki_weg():
    old = [gericht("Smash", 7.9, "menue"), gericht("Smash", 8.9, "fremd")]
    saved, stats = handle(old, [MenuSource("menue", "html", text="Smash\n7,90 €")], {"fremd"}, False)
    assert [d["price"] for d in saved[0][2]] == [7.9] and "fremd" not in saved[0][1]
    assert stats["ai_calls"] == 0


def test_filialkarte_ohne_gerichte_loescht_nichts():
    saved, stats = handle([gericht("Smash", 8.9, "fremd")], [MenuSource("eigene", "pdf", data=b"x")], {"fremd"}, True)
    assert saved == [] and stats["skipped"] == 1

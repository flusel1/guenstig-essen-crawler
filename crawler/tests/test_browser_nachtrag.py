"""Bestellshops per Browser lesen und Webseiten-Nachtrag (Ariana Pizza Haus)."""
from guenstig_crawler import __main__ as main_mod
from guenstig_crawler import fetch, osm, render

SHOP_HTML = ("<html><head><title>Ariana Pizza Haus</title><script src='/app.js'></script></head>"
             "<body><div id='root'></div></body></html>")
RENDERED = ("<html><body><h2>Pizza</h2>"
            + "".join(f"<p>Pizza {i}</p><p>{10 + i},90 €</p>" for i in range(30))
            + "</body></html>")


def test_needs_browser_only_for_empty_script_pages():
    assert render.needs_browser(SHOP_HTML, fetch.visible_text(SHOP_HTML))
    assert not render.needs_browser(RENDERED, fetch.visible_text(RENDERED))
    plain = "<html><body><p>Willkommen</p></body></html>"
    assert not render.needs_browser(plain, fetch.visible_text(plain))


def test_shop_page_is_rendered(monkeypatch):
    monkeypatch.setattr(render, "render", lambda url: RENDERED)
    html, text = fetch._with_browser_if_needed("https://ariana.example/", SHOP_HTML)
    assert html == RENDERED and "10,90 €" in text and fetch.has_prices(text)


def test_without_browser_original_is_kept(monkeypatch):
    monkeypatch.setattr(render, "render", lambda url: None)
    html, text = fetch._with_browser_if_needed("https://ariana.example/", SHOP_HTML)
    assert html == SHOP_HTML and "Ariana" in text


def test_extra_website_fills_missing_osm_website(monkeypatch):
    monkeypatch.setitem(osm.EXTRA_WEBSITES, "osm-node-1", {"id": "osm-node-1", "website": "https://ariana.example/"})
    el = {"type": "node", "id": 1, "lat": 48.19, "lon": 11.37, "tags": {"name": "Ariana", "amenity": "fast_food"}}
    assert osm.element_to_restaurant(el)["website"] == "https://ariana.example/"
    el["tags"]["website"] = "https://tot.example/"  # Nachtrag gewinnt auch gegen tote OSM-Seite
    assert osm.element_to_restaurant(el)["website"] == "https://ariana.example/"


def test_nachtrag_json_is_valid():
    entries = osm.load_nachtrag()
    for rid, e in entries.items():
        assert rid.startswith("osm-") and e["website"].startswith("http")
        assert {"name", "lat", "lng"} <= set(e)


class FakeStore:
    def __init__(self, known):
        self.known, self.saved = known, []

    def known_restaurants(self, ids):
        return {i: self.known[i] for i in ids if i in self.known}

    def save_restaurant(self, r, prints, dishes):
        self.saved.append((r, prints, dishes))


def test_run_nachtrag_only_new_entries(monkeypatch):
    entries = {
        "osm-node-1": {"id": "osm-node-1", "name": "Ariana", "lat": 48.19, "lng": 11.37,
                       "website": "https://ariana.example/"},
        "osm-node-2": {"id": "osm-node-2", "name": "Schon da", "lat": 48.2, "lng": 11.4,
                       "website": "https://da.example/"},
    }
    store = FakeStore({"osm-node-2": {"checked_at": "2026-12-11T00:00:00+00:00"}})
    dish = {"name": "Pizza Miami", "price": 12.9, "category": "Hauptgericht"}
    monkeypatch.setattr(main_mod, "crawl_restaurant", lambda r, *a, **k: ({"u": "p:x"}, [dish], 1))
    assert main_mod.run_nachtrag(store, None, None, 10, entries) == 1
    r, prints, dishes = store.saved[0]
    assert r["id"] == "osm-node-1" and r["website"] == "https://ariana.example/" and dishes == [dish]


def test_nachtrag_by_name_finds_new_entry():
    """Neu einlesen findet ein nachgetragenes Lokal, das noch nicht in der DB ist (FLORI Eichenau)."""
    entries = {"osm-manuell-flori-eichenau": {"name": "FLORI", "website": "https://www.flori-eichenau.de/"},
               "osm-node-1": {"name": "Ariana Pizza Haus", "website": "https://ariana.example/"}}
    assert list(main_mod.nachtrag_by_name("Flori", entries)) == ["osm-manuell-flori-eichenau"]
    assert main_mod.nachtrag_by_name("", entries) == {}
    from guenstig_crawler.osm import load_nachtrag
    assert "osm-manuell-flori-eichenau" in main_mod.nachtrag_by_name("flori", load_nachtrag())  # echte Datei


def test_recheck_empty_can_keep_fingerprint(monkeypatch):
    from guenstig_crawler.supabase_store import SupabaseStore

    class Resp:
        status_code, text = 200, ""

        def __init__(self, data=None): self._data = data
        def json(self): return self._data

    class Session:
        headers: dict = {}

        def __init__(self): self.patches = []
        def get(self, url, **kw): return Resp([{"restaurant_id": "a"}])
        def patch(self, url, **kw): self.patches.append(kw["json"]); return Resp()

    s = Session()
    st = SupabaseStore("https://x.supabase.co", "k", session=s)
    monkeypatch.setattr(st, "_all", lambda *a, **k: [{"id": "a"}, {"id": "b"}])
    monkeypatch.setattr(st, "_ids_with_dishes", lambda ids: {"a"})
    assert st.recheck_empty_between("2000-01-01", "2100-01-01", keep_fingerprint=True) == 1
    assert s.patches == [{"checked_at": None}]
    st.recheck_empty_between("2000-01-01", "2100-01-01")
    assert s.patches[-1] == {"fingerprint": {}, "checked_at": None}


def test_cost_capped_stops_at_cap():
    import pytest
    from guenstig_crawler.extract import QuotaExhausted

    class Paid:
        cost_usd = 0.0

        def extract(self, source):
            self.cost_usd += 1.0
            return [{"name": "Pizza", "price": 10.0}]

    capped = main_mod.CostCapped(Paid(), 2.0)
    capped.extract(None)
    capped.extract(None)
    assert capped.cost_usd == 2.0
    with pytest.raises(QuotaExhausted):
        capped.extract(None)


def test_osm_search_query_name_and_address():
    q = osm.build_search_query("Atlantis", [{"radius_km": 15, "lat": 48.21, "lng": 11.26}])
    assert 'nwr["name"~"Atlantis",i](around:15000,48.21,11.26);' in q
    q = osm.build_search_query("Augsburger Str. 31, 82194 Gröbenzell", [])
    assert '["addr:postcode"="82194"]["addr:housenumber"="31"]["addr:street"~"^Augsburger Stra",i]' in q
    q = osm.build_search_query("Kirchenstraße, 82194", [])
    assert 'nwr["addr:postcode"="82194"]["addr:street"~"^Kirchenstraße",i];' in q


def test_hours_from_shop_page_are_read_in_browser(monkeypatch):
    """Öffnungszeiten stehen bei Bestellshops erst nach dem Laden per JavaScript da."""
    rendered = ('<html><body><script type="application/ld+json">'
                '{"@type": "Restaurant", "openingHours": "Mo-Su 11:00-22:00"}</script>'
                + "<p>Pizza Margherita, Salami, Tonno</p>" * 3 + "</body></html>")
    monkeypatch.setattr(render, "render", lambda url: rendered)

    class Resp:
        url, text, headers = "https://ariana.example/", SHOP_HTML, {"Content-Type": "text/html"}

    class Fetcher:
        def get(self, url):
            return Resp()

    hours = main_mod.hours_from_website("https://ariana.example/", Fetcher(), extractor=None)
    assert hours and hours.get("1") == [["11:00", "22:00"]]


def test_hours_from_popup_after_click(monkeypatch):
    """Ariana: Zeiten erscheinen erst nach Klick auf "Öffnungszeiten" in einem Fenster."""
    calls = []

    def fake_render(url, click_hours=False):
        calls.append(click_hours)
        if click_hours:
            return RENDERED + "<div><h3>Öffnungszeiten</h3><p>Montag - Sonntag</p><p>11:00 - 22:00</p></div>"
        return RENDERED  # ohne Klick: Speisekarte, aber keine Zeiten

    monkeypatch.setattr(render, "render", fake_render)

    class Resp:
        url, text, headers = "https://ariana.example/", SHOP_HTML, {"Content-Type": "text/html"}

    class Fetcher:
        def get(self, url):
            return Resp()

    class Extractor:
        def __init__(self):
            self.snippets = []

        def extract_hours(self, snippet):
            self.snippets.append(snippet)
            return {str(d): [["11:00", "22:00"]] for d in range(1, 8)}

    ex = Extractor()
    hours = main_mod.hours_from_website("https://ariana.example/", Fetcher(), ex)
    assert calls[-1] is True
    assert hours["5"] == [["11:00", "22:00"]]
    assert "11:00 - 22:00" in ex.snippets[-1]


def test_click_words():
    for label in ("Öffnungszeiten", "Info", "Über uns", "Kontakt", "Opening hours"):
        assert render.CLICK_WORDS.search(label), label
    assert not render.CLICK_WORDS.search("Pizza Margherita")


def test_run_nachtrag_rereads_when_website_replaced(monkeypatch):
    """Fall Nemo Schifferstadt: DB hat eine tote Webseite, der Nachtrag eine neue.
    Dann neu einlesen und die Öffnungszeiten aus OSM behalten."""
    entries = {"osm-node-9": {"id": "osm-node-9", "name": "NEMO", "lat": 49.38, "lng": 8.39,
                              "website": "https://restaurantnemo.de/"},
               "osm-node-8": {"id": "osm-node-8", "name": "Gleich", "lat": 49.38, "lng": 8.39,
                              "website": "https://gleich.example/"}}
    hours = {"2": [["11:30", "14:30"]]}
    store = FakeStore({"osm-node-9": {"checked_at": "2026-12-14T00:00:00+00:00",
                                      "website": "https://www.bistro-nemo.de/", "hours": hours},
                       "osm-node-8": {"checked_at": "2026-12-14T00:00:00+00:00",
                                      "website": "https://gleich.example/"}})
    monkeypatch.setattr(main_mod, "crawl_restaurant", lambda r, *a, **k: ({}, [], 1))
    main_mod.run_nachtrag(store, None, None, 0, entries)
    assert [s[0]["id"] for s in store.saved] == ["osm-node-9"]
    assert store.saved[0][0]["website"] == "https://restaurantnemo.de/"
    assert store.saved[0][0]["hours"] == hours


def test_nachtrag_hours_win_over_osm(monkeypatch):
    """Fall Maya Gröbenzell: OSM sagt Mo offen und Di zu, die Webseite umgekehrt."""
    entry = osm.load_nachtrag()["osm-node-3899426495"]  # echte Datei
    soll = {str(d): [["09:00", "22:00"]] for d in range(2, 7)}
    falsch = {str(d): [["09:00", "22:00"]] for d in (1, 3, 4, 5, 6)}

    class Store(FakeStore):
        def __init__(self, hours):
            super().__init__({entry["id"]: {"checked_at": "2026-12-20T00:00:00+00:00",
                                            "website": entry["website"], "hours": hours}})
            self.hours = []

        def save_hours(self, rid, hours):
            self.hours.append((rid, hours))

    # Schon eingelesen: nur die Zeiten ändern, Karte und Gerichte nicht anfassen
    store = Store(falsch)
    assert main_mod.run_nachtrag(store, None, None, 0, {entry["id"]: entry}) == 1
    assert store.hours == [(entry["id"], soll)] and store.saved == []
    store = Store(soll)  # stimmt schon: nichts tun
    assert main_mod.run_nachtrag(store, None, None, 0, {entry["id"]: entry}) == 0
    assert store.hours == []

    # Neues Einlesen aus OSM überschreibt sie nicht wieder
    monkeypatch.setattr(osm, "EXTRA_WEBSITES", {entry["id"]: entry})
    el = {"type": "node", "id": 3899426495, "lat": 48.19298, "lon": 11.37222,
          "tags": {"name": "Maya Coffee & More", "opening_hours": "Mo,We-Sa 09:00-22:00"}}
    assert osm.element_to_restaurant(el)["hours"] == soll

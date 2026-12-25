import guenstig_crawler.__main__ as main_mod
from guenstig_crawler.fetch import MenuSource
from guenstig_crawler.osm import build_query, element_to_restaurant


def el(i, tags):
    return {"type": "node", "id": i, "lat": 48.1 + i / 100, "lon": 11.3, "tags": tags}


def test_query_includes_butchers_and_bakeries():
    q = build_query(48.1, 11.5, 500)
    assert '"shop"~"^(butcher|bakery)$"' in q and '"amenity"~' in q


def test_vinzenzmurr_branch_without_website_gets_chain_site():
    r = element_to_restaurant(el(1, {"name": "Vinzenzmurr", "shop": "butcher"}))
    assert r["chain"] == "vinzenzmurr" and r["website"] == "https://vinzenzmurr.de/"
    assert r["amenity"] == "butcher"
    r2 = element_to_restaurant(el(2, {"name": "Metzgerei Huber", "shop": "butcher"}))
    assert r2["chain"] == "" and r2["website"] == ""
    r3 = element_to_restaurant(el(3, {"name": "Imbiss", "brand": "Vinzenz Murr", "amenity": "fast_food"}))
    assert r3["chain"] == "vinzenzmurr"


def test_site_key_normalizes():
    assert main_mod.site_key("https://www.Baecker.de/ ") == "baecker.de"
    assert main_mod.site_key("http://baecker.de") == "baecker.de"


def test_crawl_shared_fetches_each_site_once(monkeypatch):
    calls = []

    def fake_crawl(r, fetcher, extractor, old, want_hours=True):
        calls.append(r["id"])
        return {"u": "fp"}, [{"name": "Leberkäs-Menü", "price": 7.5, "category": "Mittagstisch"}], 1

    monkeypatch.setattr(main_mod, "crawl_restaurant", fake_crawl)
    cache = {}
    a = main_mod.crawl_shared({"id": "a", "website": "https://www.kette.de/"}, None, None, {}, cache)
    b = main_mod.crawl_shared({"id": "b", "website": "kette.de"}, None, None, {}, cache)
    c = main_mod.crawl_shared({"id": "c", "website": "kette.de"}, None, None, {"u": "fp"}, cache)
    assert calls == ["a"]
    assert a[2] == 1 and b[2] == 0 and b[1][0]["name"] == "Leberkäs-Menü"
    assert c[1] is None  # unverändert: Gerichte behalten


class FakeStore:
    def __init__(self, known=None):
        self.saved, self.known = [], known or {}

    def regions(self):
        return [{"name": "München", "lat": 48.14, "lng": 11.58, "radius_km": 15}]

    def known_restaurants(self, ids):
        return {i: self.known[i] for i in ids if i in self.known}

    def dishes_of(self, rid):
        return self.known[rid].get("dishes", [])

    def save_restaurant(self, r, prints, dishes):
        self.saved.append((r["id"], prints, dishes))


WOCHENKARTE = MenuSource("https://vinzenzmurr.de/wochenkarte/", "html",
                         text="Wochenkarte 07.12.2026 - 11.12.2026 Putengulasch 8,90 Chili 6,40 Semmel 3,90")


class FakeExtractor:
    def __init__(self):
        self.calls = 0

    def extract(self, source):
        self.calls += 1
        return [
            {"name": "Putengulasch mit Reis", "price": 8.9, "category": "Mittagstisch",
             "days": [1, 2, 3, 4, 5], "validFrom": "2026-12-07", "validTo": "2026-12-11",
             "special": "Wochenkarte"},
            {"name": "Seelachs mit Kartoffelsalat", "price": 10.9, "category": "Mittagstisch",
             "days": [5], "special": "Freitag"},
            {"name": "Hüttenpflanzerl-Semmel", "price": 3.9, "category": "Snack"},
        ]


def branches(*_args):
    return [element_to_restaurant(el(i, {"name": "Vinzenzmurr", "shop": "butcher"})) for i in (1, 2)] + [
        element_to_restaurant(el(9, {"name": "Vinzenzmurr Verwaltung", "office": "company"}))]


def test_run_chains_assigns_one_menu_to_all_branches(monkeypatch):
    monkeypatch.setattr(main_mod, "fetch_chain_branches", branches)
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda url, f: [WOCHENKARTE])
    st, ex = FakeStore(), FakeExtractor()
    assert main_mod.run_chains(st, None, ex) == 2
    assert ex.calls == 1
    assert [s[0] for s in st.saved] == ["osm-node-1", "osm-node-2"]  # kein Büro
    names = [d["name"] for d in st.saved[0][2]]
    assert names == ["Putengulasch mit Reis", "Seelachs mit Kartoffelsalat"]  # Semmel < 6 € fällt weg


def test_run_chains_skips_ai_when_menu_unchanged(monkeypatch):
    monkeypatch.setattr(main_mod, "fetch_chain_branches", branches)
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda url, f: [WOCHENKARTE])
    fp = {WOCHENKARTE.url: WOCHENKARTE.fingerprint}
    st = FakeStore({"osm-node-1": {"fingerprint": fp}, "osm-node-2": {"fingerprint": fp}})
    ex = FakeExtractor()
    assert main_mod.run_chains(st, None, ex) == 0 and ex.calls == 0
    # neue Filiale dazugekommen: Karte wird ausgewertet und allen zugeordnet
    st2 = FakeStore({"osm-node-1": {"fingerprint": fp}})
    assert main_mod.run_chains(st2, None, ex) == 2 and ex.calls == 1


def test_run_chains_notices_new_dishes_at_equal_prices(monkeypatch):
    monkeypatch.setattr(main_mod, "fetch_chain_branches", branches)
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda url, f: [WOCHENKARTE])
    entry = {"fingerprint": {WOCHENKARTE.url: WOCHENKARTE.price_fingerprint},
             "dishes": [{"name": "Krautwickerl", "source": WOCHENKARTE.url}]}
    st, ex = FakeStore({"osm-node-1": entry, "osm-node-2": entry}), FakeExtractor()
    assert main_mod.run_chains(st, None, ex) == 2 and ex.calls == 1
    # Seelachs steht nicht wörtlich auf der Karte: gemerkt, am nächsten Tag keine KI
    after = {i: {"fingerprint": p, "dishes": [{**d, "source": WOCHENKARTE.url} for d in dishes]}
             for i, p, dishes in st.saved}
    assert main_mod.run_chains(FakeStore(after), None, ex) == 0 and ex.calls == 1


def test_dedupe_branches_keeps_one_per_location():
    a = element_to_restaurant(el(1, {"name": "Vinzenzmurr", "shop": "butcher"}))
    b = element_to_restaurant({"type": "way", "id": 5, "center": {"lat": 48.1102, "lon": 11.3},
                               "tags": {"name": "Vinzenzmurr Imbiss", "amenity": "fast_food"}})
    c = element_to_restaurant({"type": "node", "id": 7, "lat": 48.2, "lon": 11.3,
                               "tags": {"name": "Vinzenzmurr", "shop": "butcher"}})
    kept = main_mod.dedupe_branches({r["id"]: r for r in (b, a, c)})
    assert sorted(kept) == ["osm-node-1", "osm-node-7"]


def test_run_chains_clears_duplicate_branches(monkeypatch):
    a = element_to_restaurant(el(1, {"name": "Vinzenzmurr", "shop": "butcher"}))
    dup = element_to_restaurant({"type": "way", "id": 5, "center": {"lat": a["lat"], "lon": a["lng"]},
                                 "tags": {"name": "Vinzenzmurr", "shop": "butcher"}})
    monkeypatch.setattr(main_mod, "fetch_chain_branches", lambda *x: [a, dup])
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda url, f: [WOCHENKARTE])
    st = FakeStore({"osm-way-5": {"fingerprint": {"x": "y"}}})
    assert main_mod.run_chains(st, None, FakeExtractor()) == 1
    assert ("osm-way-5", {}, []) in st.saved


MANUELL = {
    "osm-manuell-vinzenzmurr-x": {"id": "osm-manuell-vinzenzmurr-x", "name": "Vinzenzmurr",
                                  "lat": 48.3, "lng": 11.3, "website": "https://vinzenzmurr.de/",
                                  "opening_hours": "Mo-Fr 07:30-18:00; Sa 07:30-13:00"},
    "osm-node-77": {"id": "osm-node-77", "name": "Pizzeria", "lat": 48.3, "lng": 11.4,
                    "website": "https://pizza.example/"},
}


def test_nachtrag_chain_branch_gets_chain_menu(monkeypatch):
    monkeypatch.setattr(main_mod, "fetch_chain_branches", branches)
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda url, f: [WOCHENKARTE])
    monkeypatch.setattr(main_mod, "EXTRA_WEBSITES", MANUELL)
    st = FakeStore()
    assert main_mod.run_chains(st, None, FakeExtractor()) == 3
    saved = {s[0]: s for s in st.saved}
    assert "osm-manuell-vinzenzmurr-x" in saved and "osm-node-77" not in saved
    assert saved["osm-manuell-vinzenzmurr-x"][2][0]["name"] == "Putengulasch mit Reis"
    r = main_mod.nachtrag_chain_branches("vinzenzmurr", MANUELL)[0]
    assert r["hours"]["1"] == [["07:30", "18:00"]] and r["amenity"] == "butcher"


def test_run_nachtrag_skips_chain_branches(monkeypatch):
    crawled = []
    monkeypatch.setattr(main_mod, "crawl_restaurant",
                        lambda r, *a, **k: crawled.append(r["id"]) or ({}, [], 1))
    main_mod.run_nachtrag(FakeStore(), None, None, 10, MANUELL)
    assert crawled == ["osm-node-77"]

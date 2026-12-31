from datetime import datetime, timezone

import guenstig_crawler.__main__ as main_mod
from guenstig_crawler.supabase_store import SupabaseStore


class Resp:
    def __init__(self, data=None, status=200):
        self._data, self.status_code, self.text = data, status, ""
        self.request = type("R", (), {"method": "X"})()
        self.url = "u"

    def json(self):
        return self._data


class FakeSession:
    def __init__(self):
        self.headers, self.calls = {}, []

    def _rec(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return Resp([] if method == "GET" else None, 201 if method == "POST" else 200)

    def get(self, url, **kw): return self._rec("GET", url, **kw)
    def post(self, url, **kw): return self._rec("POST", url, **kw)
    def patch(self, url, **kw): return self._rec("PATCH", url, **kw)
    def delete(self, url, **kw): return self._rec("DELETE", url, **kw)


def store():
    s = FakeSession()
    return SupabaseStore("https://x.supabase.co", "geheim", session=s), s


def test_save_restaurant_replaces_dishes():
    st, s = store()
    r = {"id": "osm-node-1", "name": "N", "lat": 1, "lng": 2, "address": "", "phone": "", "website": "w", "hours": {}}
    st.save_restaurant(r, {"w": "abc"}, [{"name": "Schnitzel", "price": 9.9, "days": [2], "special": "Schnitzeltag"}])
    methods = [c[0] for c in s.calls]
    assert methods == ["POST", "DELETE", "POST"]
    assert s.calls[0][1].endswith("/rest/v1/restaurants")
    assert s.calls[2][2]["json"][0]["days"] == [2]
    assert s.headers["apikey"] == "geheim" and "Authorization" not in s.headers


def test_unchanged_menu_keeps_dishes():
    st, s = store()
    r = {"id": "osm-node-1", "name": "N", "lat": 1, "lng": 2, "address": "", "phone": "", "website": "w", "hours": {}}
    st.save_restaurant(r, {}, None)
    assert [c[0] for c in s.calls] == ["POST"]


def test_run_supabase_crawls_nearest_new_first(monkeypatch):
    saved, marked = [], []

    class FakeStore:
        def pending_areas(self, n): return [{"cell": "48.14,11.58", "lat": 48.14, "lng": 11.58, "requests": 3}]
        def add_area(self, lat, lng): pass
        def known_restaurants(self, ids):
            now = datetime.now(timezone.utc).isoformat()
            return {"osm-node-2": {"fingerprint": {}, "checked_at": now}}
        def save_restaurant(self, r, prints, dishes): saved.append((r["id"], dishes))
        def mark_area_crawled(self, cell): marked.append(cell)

    rest = [
        {"id": "osm-node-1", "name": "fern", "lat": 48.15, "lng": 11.58, "website": "a"},
        {"id": "osm-node-2", "name": "frisch geprüft", "lat": 48.14, "lng": 11.58, "website": "b"},
        {"id": "osm-node-3", "name": "nah", "lat": 48.1401, "lng": 11.58, "website": "c"},
        {"id": "osm-node-4", "name": "ohne Webseite", "lat": 48.14, "lng": 11.58, "website": ""},
    ]
    monkeypatch.setattr(main_mod, "SupabaseStore", FakeStore)
    monkeypatch.setattr(main_mod, "fetch_restaurants", lambda *a: rest)
    monkeypatch.setattr(main_mod, "PoliteFetcher", lambda: None)
    monkeypatch.setattr(main_mod, "build_extractor", lambda: None)
    monkeypatch.setattr(main_mod, "crawl_restaurant", lambda r, f, e, old: (
        {}, [{"name": "X", "price": 5, "category": "Hauptgericht"}], 1))
    assert main_mod.main(["--supabase", "--limit", "5"]) == 0
    assert [s[0] for s in saved] == ["osm-node-3", "osm-node-1"]
    assert marked == ["48.14,11.58"]


def test_url_with_rest_suffix_is_accepted():
    st = SupabaseStore("https://x.supabase.co/rest/v1/", "k", session=FakeSession())
    assert st.url == "https://x.supabase.co/rest/v1"


def test_import_json(tmp_path):
    st, s = store()
    f = tmp_path / "d.json"
    import json
    f.write_text(json.dumps({"restaurants": [{"id": "osm-node-1", "name": "N", "lat": 1, "lng": 2, "address": "",
                                              "phone": "", "website": "w", "hours": {}}],
                             "dishes": [], "cache": {"osm-node-1": {"fingerprints": {"w": "x"}, "dishes": [
                                 {"name": "Beilage", "price": 2, "category": "Beilage"},
                                 {"name": "Schnitzel", "price": 9.9, "category": "Hauptgericht"}]}}}))
    assert main_mod.import_json(st, f, 10) == 1
    dish_rows = [c for c in s.calls if c[0] == "POST" and c[1].endswith("/dishes")][0][2]["json"]
    assert [d["name"] for d in dish_rows] == ["Schnitzel"]


def test_quota_stops_run_without_saving(monkeypatch):
    saved = []

    class FakeStore:
        def pending_areas(self, n): return [{"cell": "c", "lat": 48.14, "lng": 11.58, "requests": 1}]
        def known_restaurants(self, ids): return {}
        def save_restaurant(self, r, prints, dishes): saved.append(r["id"])
        def mark_area_crawled(self, cell): raise AssertionError("darf nicht als fertig gelten")

    rest = [{"id": f"osm-node-{i}", "name": "x", "lat": 48.14, "lng": 11.58, "website": f"w{i}"} for i in range(3)]
    calls = {"n": 0}

    def fake_crawl(r, f, e, old):
        calls["n"] += 1
        if calls["n"] == 1:
            return {}, [{"name": "X", "price": 5, "category": "Hauptgericht"}], 1
        if calls["n"] == 2:
            raise main_mod.ExtractionFailed("kaputt")
        raise main_mod.QuotaExhausted("402")

    monkeypatch.setattr(main_mod, "SupabaseStore", FakeStore)
    monkeypatch.setattr(main_mod, "fetch_restaurants", lambda *a: rest)
    monkeypatch.setattr(main_mod, "PoliteFetcher", lambda: None)
    monkeypatch.setattr(main_mod, "build_extractor", lambda: None)
    monkeypatch.setattr(main_mod, "crawl_restaurant", fake_crawl)
    assert main_mod.main(["--supabase", "--limit", "5"]) == 0
    assert saved == ["osm-node-0"]


def test_extractor_raises_quota_on_402():
    from guenstig_crawler.extract import GeminiExtractor, QuotaExhausted
    from guenstig_crawler.fetch import MenuSource

    class S:
        def post(self, *a, **k):
            r = Resp({}, 402)
            r.text = "payment required"
            return r

    import pytest
    with pytest.raises(QuotaExhausted):
        GeminiExtractor(api_key="k", model="m", session=S()).extract(MenuSource("u", "html", text="t"))


def test_bulk_respects_cost_cap(monkeypatch):
    saved = []

    class FakeStore:
        def regions(self): return [{"name": "München", "lat": 48.14, "lng": 11.58, "radius_km": 12}]
        def known_restaurants(self, ids): return {"osm-node-0": {}}
        def save_restaurant(self, r, prints, dishes): saved.append(r["id"])

    class FakeGemini:
        def __init__(self): self.cost_usd = 0.0

    ex = FakeGemini()
    rest = [{"id": f"osm-node-{i}", "name": "x", "lat": 48.14 + i / 1000, "lng": 11.58, "website": f"w{i}"}
            for i in range(10)]

    def fake_crawl(r, f, e, old):
        ex.cost_usd += 0.3
        return {}, [{"name": "X", "price": 5, "category": "Hauptgericht"}], 1

    import guenstig_crawler.extract as extract_mod
    monkeypatch.setattr(main_mod, "SupabaseStore", FakeStore)
    monkeypatch.setattr(main_mod, "fetch_restaurants", lambda *a: rest)
    monkeypatch.setattr(main_mod, "PoliteFetcher", lambda: None)
    monkeypatch.setattr(extract_mod, "GeminiExtractor", lambda: ex)
    monkeypatch.setattr(main_mod, "crawl_restaurant", fake_crawl)
    assert main_mod.main(["--bulk", "--max-cost-usd", "1.0", "--workers", "1"]) == 0
    assert "osm-node-0" not in saved          # schon bekannt
    assert saved == ["osm-node-1", "osm-node-2", "osm-node-3", "osm-node-4"]  # bei 1,20 $ Schluss


def test_save_restaurant_skips_duplicate_dishes():
    st, s = store()
    r = {"id": "osm-node-1", "name": "N", "lat": 1, "lng": 2, "address": "", "phone": "", "website": "w", "hours": {}}
    st.save_restaurant(r, {}, [{"name": "Schnitzel", "price": 9.9},
                               {"name": "schnitzel ", "price": 9.9},
                               {"name": "Schnitzel", "price": 11.5}])
    rows = s.calls[2][2]["json"]
    assert [(d["name"], d["price"]) for d in rows] == [("Schnitzel", 9.9), ("Schnitzel", 11.5)]


def test_bulk_overlapping_regions_crawl_each_restaurant_once(monkeypatch):
    saved = []

    class FakeStore:
        def regions(self): return [{"name": "München", "lat": 48.14, "lng": 11.58, "radius_km": 17},
                                   {"name": "Landkreis Fürstenfeldbruck", "lat": 48.21, "lng": 11.26,
                                    "radius_km": 15}]
        def known_restaurants(self, ids): return {}
        def save_restaurant(self, r, prints, dishes): saved.append(r["id"])

    class FakeGemini:
        cost_usd = 0.0

    rest = [{"id": "osm-node-1", "name": "x", "lat": 48.17, "lng": 11.4, "website": "w1"}]

    import guenstig_crawler.extract as extract_mod
    monkeypatch.setattr(main_mod, "SupabaseStore", FakeStore)
    monkeypatch.setattr(main_mod, "fetch_restaurants", lambda *a: rest)  # in beiden Regionen
    monkeypatch.setattr(main_mod, "PoliteFetcher", lambda: None)
    monkeypatch.setattr(extract_mod, "GeminiExtractor", FakeGemini)
    monkeypatch.setattr(main_mod, "crawl_restaurant",
                        lambda *a: ({}, [{"name": "X", "price": 9, "category": "Hauptgericht"}], 1))
    assert main_mod.main(["--bulk", "--max-cost-usd", "1.0", "--workers", "2"]) == 0
    assert saved == ["osm-node-1"]


def test_kategorie_beim_speichern_und_ohne_spalte():
    st, s = store()
    r = {"id": "osm-node-1", "name": "N", "lat": 1, "lng": 2, "address": "", "phone": "", "website": "w", "hours": {}}
    st.save_restaurant(r, {"w": "abc"}, [{"name": "Pizza Salami", "price": 9.9},
                                         {"name": "Hausplatte", "price": 12.0, "kind": "fleisch"}])
    rows = s.calls[2][2]["json"]
    assert [row["kind"] for row in rows] == ["pizza", "fleisch"]

    # Spalte kind fehlt noch in Supabase: ohne Kategorie erneut speichern
    st, s = store()
    posts = []

    def post(url, **kw):
        posts.append(kw["json"])
        if url.endswith("/dishes") and "kind" in kw["json"][0]:
            resp = Resp(None, 400)
            resp.text = "Could not find the 'kind' column of 'dishes'"
            return resp
        return Resp(None, 201)

    s.post = post
    st.save_restaurant(r, {"w": "abc"}, [{"name": "Pizza Salami", "price": 9.9}])
    assert "kind" not in posts[-1][0] and not st.kind_column


class PagingSession(FakeSession):
    """Wie Supabase: höchstens 1000 Zeilen je Anfrage."""

    def __init__(self, restaurants, dishes):
        super().__init__()
        self.restaurants, self.dishes = restaurants, dishes

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        p = kw.get("params", {})
        if url.endswith("/dishes"):
            ids = p["restaurant_id"][4:-1].split(",")
            rows = [d for d in self.dishes if d["restaurant_id"] in ids]
        else:
            rows = self.restaurants
        off = int(p.get("offset", 0))
        return Resp(rows[off:off + min(int(p.get("limit", 1000)), 1000)])


def test_lokale_mit_vielen_gerichten_gehen_nicht_verloren():
    # 100 Lokale mit je 12 Gerichten = 1200 Zeilen: früher wurden nur die
    # ersten 1000 gelesen und die letzten Lokale galten als "ohne Gerichte"
    # (Behlerhaisl bekam deshalb nie Öffnungszeiten von der Webseite).
    rest = [{"id": f"osm-node-{i:03d}", "name": f"L{i}", "website": "w"} for i in range(100)]
    dishes = [{"restaurant_id": r["id"], "price": 9.0} for r in rest for _ in range(12)]
    s = PagingSession(rest, dishes)
    st = SupabaseStore("https://x.supabase.co", "geheim", session=s)
    assert len(st.restaurants_needing_hours(500)) == 100
    prices = st.dish_prices([r["id"] for r in rest])
    assert len(prices) == 100 and all(len(v) == 12 for v in prices.values())


def test_forget_empty_since_loescht_keine_lokale_mit_gerichten():
    rest = [{"id": f"osm-node-{i:03d}"} for i in range(100)]
    dishes = [{"restaurant_id": r["id"], "price": 9.0} for r in rest for _ in range(12)]
    s = PagingSession(rest, dishes)
    st = SupabaseStore("https://x.supabase.co", "geheim", session=s)
    assert st.forget_empty_since("2026-12-01T00:00:00Z") == 0
    assert not [c for c in s.calls if c[0] == "DELETE"]


def test_empty_phone_does_not_overwrite_stored_one(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k")
    store = SupabaseStore()
    sent = []
    ok = type("R", (), {"status_code": 201, "text": ""})()
    store.session.post = lambda url, **kw: sent.append(kw["json"]) or ok
    r = {"id": "a", "name": "N", "lat": 1, "lng": 2, "address": "", "phone": "", "website": "w", "hours": {}}
    store.save_restaurant(r, {}, None)
    store.save_restaurant({**r, "phone": "+49891112223"}, {}, None)
    assert "phone" not in sent[0] and sent[1]["phone"] == "+49891112223"

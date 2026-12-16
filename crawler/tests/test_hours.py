import json

import guenstig_crawler.__main__ as main_mod
from guenstig_crawler.extract import GeminiExtractor, GroqExtractor
from guenstig_crawler.fetch import MenuSource
from guenstig_crawler.supabase_store import SupabaseStore
from guenstig_crawler.website_hours import (clean_hours, find_hours_link, hours_from_jsonld,
                                            hours_snippet)

FOOTER = """<html><body><nav>Home</nav><main><h1>Willkommen</h1><p>Bayerische Küche</p></main>
<footer><h3>Öffnungszeiten</h3><p>Mo–Fr 11:30 – 14:30 und 17:30 – 23:00</p>
<p>Samstag 12 – 23 Uhr</p><p>Sonntag Ruhetag</p><p>Impressum</p></footer></body></html>"""


def test_jsonld_specification():
    html = """<script type="application/ld+json">{"@context":"https://schema.org","@type":"Restaurant",
    "openingHoursSpecification":[{"@type":"OpeningHoursSpecification",
      "dayOfWeek":["https://schema.org/Monday","Tuesday"],"opens":"11:00:00","closes":"22:00:00"},
      {"dayOfWeek":"Saturday","opens":"12:00","closes":"24:00"}]}</script>"""
    assert hours_from_jsonld(html) == {"1": [["11:00", "22:00"]], "2": [["11:00", "22:00"]],
                                       "6": [["12:00", "00:00"]]}


def test_jsonld_opening_hours_string_and_graph():
    html = """<script type="application/ld+json">{"@graph":[{"@type":"WebSite"},
      {"@type":"Restaurant","openingHours":["Mo-Fr 11:00-22:00","Sa 12:00-23:00"]}]}</script>"""
    assert hours_from_jsonld(html) == {str(d): [["11:00", "22:00"]] for d in range(1, 6)} | {
        "6": [["12:00", "23:00"]]}


def test_jsonld_broken_is_ignored():
    assert hours_from_jsonld('<script type="application/ld+json">{kaputt</script>') == {}


def test_snippet_includes_footer_and_is_short():
    snip = hours_snippet(FOOTER)
    assert "Öffnungszeiten" in snip and "17:30" in snip and "Samstag 12 – 23 Uhr" in snip
    assert len(snip) <= 1500
    assert hours_snippet("<p>Bayerische Küche, frisch gekocht</p>") == ""


def test_find_hours_link():
    html = '<a href="/speisekarte">Karte</a><a href="/kontakt">Kontakt</a><a href="/oeffnungszeiten">Zeiten</a>'
    assert find_hours_link(html, "https://lokal.de/") == "https://lokal.de/oeffnungszeiten"


def test_clean_hours_filters_nonsense():
    raw = [{"day": 1, "from": "11:30", "to": "14:30"}, {"day": 1, "from": "17:30", "to": "23:00"},
           {"day": 8, "from": "10:00", "to": "12:00"}, {"day": 2, "from": "abc", "to": "12:00"},
           {"day": "6", "from": "12:00", "to": "24:00"}, {"day": 3, "from": "10:00", "to": "10:00"}]
    assert clean_hours(raw) == {"1": [["11:30", "14:30"], ["17:30", "23:00"]], "6": [["12:00", "00:00"]]}
    assert clean_hours(None) == {}


class Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text, self.headers = data, status, "", {}

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class Session:
    def __init__(self, payload):
        self.payload, self.bodies = payload, []

    def post(self, url, json=None, **kw):
        self.bodies.append(json)
        return Resp(self.payload)


def gemini_payload(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}


def test_gemini_returns_dishes_and_hours_in_one_call():
    s = Session(gemini_payload({"dishes": [{"name": "Schnitzel", "price": 12.5, "category": "Hauptgericht"}],
                                "hours": [{"day": 2, "from": "11:00", "to": "22:00"}]}))
    dishes, hours = GeminiExtractor(api_key="k", model="m", session=s).extract_with_hours(
        MenuSource("u", "html", text="Schnitzel 12,50"), "Öffnungszeiten Di 11-22")
    assert dishes[0]["name"] == "Schnitzel" and hours == {"2": [["11:00", "22:00"]]}
    assert len(s.bodies) == 1
    assert "Öffnungszeiten Di 11-22" in s.bodies[0]["contents"][0]["parts"][0]["text"]


def test_gemini_hours_only():
    s = Session(gemini_payload({"hours": [{"day": 7, "from": "10:00", "to": "15:00"}]}))
    assert GeminiExtractor(api_key="k", model="m", session=s).extract_hours("So 10-15") == {
        "7": [["10:00", "15:00"]]}


def test_groq_hours_only():
    s = Session({"choices": [{"message": {"content": json.dumps(
        {"hours": [{"day": 1, "from": "09:00", "to": "18:00"}]})}}]})
    assert GroqExtractor(api_key="k", models=["m"], session=s).extract_hours("Mo 9-18") == {
        "1": [["09:00", "18:00"]]}


class FakeExtractor:
    def __init__(self, hours):
        self.hours, self.snippets = hours, []

    def extract_with_hours(self, source, snippet=""):
        self.snippets.append(snippet)
        return [{"name": "Pasta", "price": 9.5, "category": "Hauptgericht"}], self.hours


def run_crawl(monkeypatch, r, html, hours):
    src = MenuSource("https://lokal.de", "html", text="Pasta 9,50 Pizza 8,50 Salat 7,50", html=html)
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda w, f: [src, src])
    ex = FakeExtractor(hours)
    main_mod.crawl_restaurant(r, None, ex, {})
    return ex


def test_crawl_adds_web_hours_when_osm_has_none(monkeypatch):
    r = {"website": "lokal.de", "hours": {}}
    ex = run_crawl(monkeypatch, r, FOOTER, {"1": [["11:30", "14:30"]]})
    assert r["web_hours"] == {"1": [["11:30", "14:30"]]}
    assert ex.snippets[0] and ex.snippets[1] == ""  # Auszug nur beim ersten Aufruf


def test_crawl_skips_when_osm_has_hours(monkeypatch):
    r = {"website": "lokal.de", "hours": {"1": [["10:00", "20:00"]]}}
    ex = run_crawl(monkeypatch, r, FOOTER, {"2": [["11:00", "12:00"]]})
    assert "web_hours" not in r and ex.snippets[0] == ""


def test_crawl_marks_checked_when_nothing_found(monkeypatch):
    r = {"website": "lokal.de", "hours": {}}
    run_crawl(monkeypatch, r, FOOTER, {})
    assert r["web_hours"] == {}


class StoreSession:
    def __init__(self, fail_first=False):
        self.headers, self.calls, self.fail_first = {}, [], fail_first

    def post(self, url, json=None, **kw):
        self.calls.append(("POST", url, json))
        if self.fail_first and len(self.calls) == 1:
            r = Resp(None, 400)
            r.text = 'column "web_hours" of relation "restaurants" does not exist'
            r.request, r.url = type("R", (), {"method": "POST"})(), url
            return r
        return Resp(None, 201)

    def delete(self, url, **kw):
        return Resp(None, 200)


def test_save_restaurant_writes_web_hours_and_survives_missing_column():
    r = {"id": "osm-node-1", "name": "N", "lat": 1, "lng": 2, "address": "", "phone": "",
         "website": "w", "hours": {}, "web_hours": {"1": [["11:00", "22:00"]]}}
    s = StoreSession()
    SupabaseStore("https://x.supabase.co", "k", session=s).save_restaurant(r, {}, None)
    assert s.calls[0][2]["web_hours"] == {"1": [["11:00", "22:00"]]}
    s = StoreSession(fail_first=True)
    st = SupabaseStore("https://x.supabase.co", "k", session=s)
    st.save_restaurant(r, {}, None)
    assert "web_hours" not in s.calls[1][2] and st.web_hours_column is False


def test_neu_einlesen_holt_fehlende_oeffnungszeiten(monkeypatch):
    import guenstig_crawler.__main__ as m

    saved = []

    class Store:
        def save_web_hours(self, rid, hours): saved.append((rid, hours))

    monkeypatch.setattr(m, "hours_from_website",
                        lambda url, f, e: {"3": [["10:30", "18:45"]]} if "behler" in url else None)
    rows = [{"id": "a", "name": "Behler Haisl", "website": "https://behlerhaisl.metro.rest/", "hours": {}, "web_hours": None},
            {"id": "b", "name": "Mit OSM", "website": "https://x.de", "hours": {"1": [["11:00", "22:00"]]}},
            {"id": "c", "name": "Offline", "website": "https://offline.de", "hours": {}, "web_hours": None}]
    assert m.fill_missing_hours(Store(), None, rows, fetcher=object()) == 1
    assert saved == [("a", {"3": [["10:30", "18:45"]]})]

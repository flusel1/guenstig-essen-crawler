import json as js

from guenstig_crawler.extract import GroqExtractor
from guenstig_crawler.translate import run_translate


class R:
    status_code, headers, text = 200, {}, ""

    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self):
        self.calls = 0

    def post(self, url, json, timeout, headers):
        self.calls += 1
        texts = json["messages"][1]["content"].split("\n")
        mapping = {t: "EN " + t for t in texts if t != "Unbekannt"}
        mapping["Erfunden"] = "Made up"  # nicht angefragt: wird ignoriert
        return R({"choices": [{"message": {"content": js.dumps({"t": mapping})}}]})


class FakeStore:
    def __init__(self, names, specials, error=None):
        self.todo = {"names": set(names), "specials": set(specials)}
        self.saved = []
        self.error = error
        self.near = []

    def recently_used_restaurant_ids(self):
        return ["osm-near"]

    def texts_without_english(self, limit, restaurant_ids=None):
        if self.error:
            raise RuntimeError(self.error)
        if restaurant_ids is not None:
            return {"names": set(self.near), "specials": set()}
        return self.todo

    def save_english(self, field, de, en):
        self.saved.append((field, de, en))


def test_uebersetzt_namen_und_angebote():
    store = FakeStore(["Schweinebraten", "Unbekannt", "Mittagstisch"], ["Mittagstisch"])
    session = FakeSession()
    run_translate(store, 100, GroqExtractor(api_key="x", models=["m"], session=session))
    assert sorted(store.saved) == [
        ("name", "Mittagstisch", "EN Mittagstisch"),
        ("name", "Schweinebraten", "EN Schweinebraten"),
        ("special", "Mittagstisch", "EN Mittagstisch"),
    ]
    assert session.calls == 1


def test_ohne_spalten_kein_absturz():
    store = FakeStore([], [], error="Supabase GET: 400 column dishes.name_en does not exist")
    assert run_translate(store, 100, GroqExtractor(api_key="x", models=["m"], session=FakeSession())) == 0
    assert store.saved == []


def test_naehe_zuerst():
    store = FakeStore(["Apfelstrudel", "Zwiebelrostbraten"], [])
    store.near = ["Zwiebelrostbraten"]
    session = FakeSession()
    groq = GroqExtractor(api_key="x", models=["m"], session=session)
    sent = []
    orig = session.post

    def post(url, json, timeout, headers):
        sent.append(json["messages"][1]["content"])
        return orig(url, json, timeout, headers)

    session.post = post
    run_translate(store, 100, groq)
    assert sent[0].split("\n")[0] == "Zwiebelrostbraten"

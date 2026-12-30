import json as js

from guenstig_crawler.extract import GroqExtractor
from guenstig_crawler.kategorie import KINDS, rule_kind, run_classify


def test_stichwoerter():
    assert rule_kind("Pizza Thunfisch") == "pizza"
    assert rule_kind("Spaghetti Carbonara") == "pasta"
    assert rule_kind("Wiener Schnitzel mit Pommes") == "schnitzel"
    assert rule_kind("Döner Teller") == "doener"
    assert rule_kind("Cheeseburger") == "burger"
    assert rule_kind("Chicken Tikka Masala") == "asiatisch"
    assert rule_kind("Currywurst mit Pommes") == "fleisch"
    assert rule_kind("Tomatensuppe") == "suppe"
    assert rule_kind("Caesar Salad mit Hähnchen") == "salat"
    assert rule_kind("Lachsfilet mit Reis") == "fisch"
    assert rule_kind("Schweinebraten mit Knödel") == "fleisch"
    assert rule_kind("Polenta mit Gemüse") is None  # "ente" nur als ganzes Wort
    assert rule_kind("Kaiserschmarrn") is None
    assert rule_kind("Risotto mit Pilzen") is None  # Risotto ist keine Pasta (Michael)
    assert set(KINDS) >= {"pizza", "pasta", "sonstiges"}


class R:
    status_code, headers, text = 200, {}, ""

    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p

    def raise_for_status(self):
        pass


class FakeSession:
    def post(self, url, json, timeout, headers):
        names = json["messages"][1]["content"].split("\n")
        mapping = {n: "sonstiges" if n == "Kaiserschmarrn" else "fleisch" for n in names
                   if n != "Unklar"}
        mapping["Erfunden"] = "pizza"  # nicht angefragt: wird ignoriert
        mapping["Bowl"] = "quatsch"  # unbekannte Kategorie: wird ignoriert
        return R({"choices": [{"message": {"content": js.dumps({"k": mapping})}}]})


class FakeStore:
    def __init__(self, names, error=None):
        self.names, self.error, self.saved = set(names), error, {}

    def names_without_kind(self, limit):
        if self.error:
            raise RuntimeError(self.error)
        return self.names

    def save_kind(self, name, kind):
        self.saved[name] = kind


def test_stichwort_dann_ki():
    store = FakeStore(["Pizza Salami", "Kaiserschmarrn", "Hausplatte", "Unklar", "Bowl"])
    run_classify(store, 100, GroqExtractor(api_key="x", models=["m"], session=FakeSession()))
    assert store.saved == {"Pizza Salami": "pizza", "Kaiserschmarrn": "sonstiges",
                           "Hausplatte": "fleisch", "Unklar": "sonstiges", "Bowl": "sonstiges"}


def test_fehlende_spalte_ist_kein_fehler():
    store = FakeStore([], error="column dishes.kind does not exist")
    assert run_classify(store, 100, GroqExtractor(api_key="x", models=["m"])) == 0
    assert store.saved == {}


class GemResp:
    status_code = 200

    def __init__(self, names):
        self.names = names

    def raise_for_status(self):
        pass

    def json(self):
        k = {n: "pasta" for n in self.names}
        return {"candidates": [{"content": {"parts": [{"text": js.dumps({"k": k})}]}}],
                "usageMetadata": {"promptTokenCount": 1_000_000, "candidatesTokenCount": 0}}


class GemSession:
    def __init__(self):
        self.calls = 0

    def post(self, url, headers, json, timeout):
        self.calls += 1
        text = json["contents"][0]["parts"][0]["text"]
        return GemResp(text.split("--- GERICHTE ---\n")[1].split("\n"))


def test_bezahlt_mit_kostendeckel(monkeypatch):
    import guenstig_crawler.kategorie as kat
    from guenstig_crawler.extract import GeminiExtractor

    monkeypatch.setattr(kat, "BATCH", 2)
    session = GemSession()
    gem = GeminiExtractor(api_key="x", model="m", session=session, price_in=0.25, price_out=1.5)
    ai = kat.GeminiChat(0.4, extractor=gem)  # jeder Aufruf kostet hier 0,25 $
    store = FakeStore(["Hausplatte", "Gnocchi-Auflauf", "Kaiserschmarrn", "Bowl", "Teller 4", "Teller 5"])
    run_classify(store, 100, ai)
    assert session.calls == 2  # danach Kostendeckel erreicht
    # Gnocchi per Stichwort, dazu 2 x 2 per KI; "Teller 5" bleibt für später
    assert len(store.saved) == 5 and "Teller 5" not in store.saved and abs(ai.cost_usd - 0.5) < 1e-9


def test_sushi_namen():
    for n in ["Chori Sake", "Sake Abo", "Spicy Maguro", "Kappa Maki", "California Roll"]:
        assert rule_kind(n) == "asiatisch", n
    assert rule_kind("Sakeria Pasta") == "pasta"


def test_lokal_kontext():
    from guenstig_crawler.kategorie import kinds_from_context
    rows = [
        # Sushi-Lokal: überwiegend Asiatisch -> "Hausspezial" auch Asiatisch
        {"id": 1, "restaurant_id": "s", "name": "Lachs Nigiri", "kind": "asiatisch"},
        {"id": 2, "restaurant_id": "s", "name": "Bento Box", "kind": "asiatisch"},
        {"id": 3, "restaurant_id": "s", "name": "Ramen", "kind": "asiatisch"},
        {"id": 4, "restaurant_id": "s", "name": "Hausspezial", "kind": "sonstiges"},
        {"id": 5, "restaurant_id": "s", "name": "Chori Sake", "kind": None},
        # gemischtes Lokal: nichts ändern
        {"id": 6, "restaurant_id": "m", "name": "Pizza", "kind": "pizza"},
        {"id": 7, "restaurant_id": "m", "name": "Burger", "kind": "burger"},
        {"id": 8, "restaurant_id": "m", "name": "Schnitzel", "kind": "schnitzel"},
        {"id": 9, "restaurant_id": "m", "name": "Hausplatte", "kind": "sonstiges"},
    ]
    assert kinds_from_context(rows) == {4: "asiatisch", 5: "asiatisch"}


def test_kein_salat():
    # Michael, 30.12.2026: standen in der App unter "Salate"
    assert rule_kind("Gemüse Sandwich") == "sonstiges"
    assert rule_kind("Fruchtplatte") == "sonstiges"
    assert rule_kind("Obstsalat") == "sonstiges"
    assert rule_kind("Caesar Wrap") == "sonstiges"
    # Salat nur als Beilage
    assert rule_kind("Zander mit Salat") == "fisch"
    assert rule_kind("Leberkäse mit Kartoffelsalat") == "fleisch"
    assert rule_kind("Hähnchen Sandwich mit Salat") == "fleisch"
    assert rule_kind("Ofenkartoffel mit Salat") is None  # entscheidet die KI
    # echte Salate bleiben
    for n in ["Salat mit Weichkäse", "Salat mit Hähnchen", "Gemischter Salat mit Baguette",
              "Hähnchenstreifen auf Blattsalat", "Tomaten und Gurkensalat", "Insalata Mista",
              "Wurstsalat", "Mit Käse gefüllter Salat"]:
        assert rule_kind(n) == "salat", n


def test_falsche_salate_werden_berichtigt():
    from guenstig_crawler.kategorie import kinds_from_context
    names = ["Gemüse Sandwich", "Fruchtplatte", "Zander mit Salat", "Ofenkartoffel mit Salat",
             "Tomaten Mozzarella", "Salat mit Weichkäse", "Bunter Salat", "Griechischer Salat",
             "Thunfischsalat", "Nudelsalat"]
    rows = [{"id": i, "restaurant_id": "m", "name": n, "kind": "salat"} for i, n in enumerate(names)]
    rows += [{"id": 20, "restaurant_id": "m", "name": "Hausteller", "kind": "sonstiges"},
             {"id": 21, "restaurant_id": "m", "name": "Obstplatte", "kind": None}]
    changes = kinds_from_context(rows)
    # "Hausteller" wird nicht zum Salat, nur weil das Lokal viele Salate hat
    assert changes == {0: "sonstiges", 1: "sonstiges", 2: "fisch", 3: "sonstiges", 21: "sonstiges"}
    for r in rows:
        r["kind"] = changes.get(r["id"], r["kind"])
    assert kinds_from_context(rows) == {}  # zweiter Lauf ändert nichts mehr

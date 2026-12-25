import json

import pytest

from guenstig_crawler.extract import GroqExtractor, MultiExtractor, QuotaExhausted
from guenstig_crawler.fetch import MenuSource


class R:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code, self._p, self.headers, self.text = status, payload, headers or {}, text

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def ok(dishes):
    return R(200, {"choices": [{"message": {"content": json.dumps({"dishes": dishes})}}]})


class Seq:
    def __init__(self, responses):
        self.responses, self.bodies = list(responses), []

    def post(self, url, json, timeout, headers):
        self.bodies.append(json)
        return self.responses.pop(0)


SRC = MenuSource("u", "html", text="Schnitzel 9,90")


def test_groq_parses_and_truncates():
    s = Seq([ok([{"name": "Schnitzel", "price": 9.9, "category": "Hauptgericht"}])])
    g = GroqExtractor(api_key="k", models=["m1"], session=s, sleep=lambda x: None)
    out = g.extract(MenuSource("u", "html", text="Schnitzel 9,90 € " + "x" * 50_000))
    assert out[0]["name"] == "Schnitzel"
    assert len(s.bodies[0]["messages"][1]["content"]) == 10_000
    assert s.bodies[0]["response_format"] == {"type": "json_object"}


def test_groq_waits_on_minute_limit_and_switches_model_on_daily_limit():
    waits = []
    s = Seq([R(429, headers={"retry-after": "7"}),          # Minutenlimit -> warten
             R(429, headers={"retry-after": "3600"}),       # Tageslimit m1 -> nächstes Modell
             ok([{"name": "A", "price": 5, "category": "Hauptgericht"}])])
    g = GroqExtractor(api_key="k", models=["m1", "m2"], session=s, sleep=waits.append)
    assert g.extract(SRC)[0]["name"] == "A"
    assert waits == [8.0]
    assert [b["model"] for b in s.bodies] == ["m1", "m1", "m2"]


def test_groq_all_models_exhausted():
    s = Seq([R(429, headers={"retry-after": "3600"})])
    with pytest.raises(QuotaExhausted):
        GroqExtractor(api_key="k", models=["m1"], session=s, sleep=lambda x: None).extract(SRC)


def test_groq_rejects_empty_text():
    with pytest.raises(ValueError):
        GroqExtractor(api_key="k", models=["m"], session=Seq([])).extract(MenuSource("u", "pdf", data=b"kaputt"))


def test_multi_falls_back():
    class Empty:
        def extract(self, s): raise QuotaExhausted("leer")

    class Good:
        def extract(self, s): return ["ok"]

    m = MultiExtractor([Empty(), Good()])
    assert m.extract(SRC) == ["ok"] and m.extract(SRC) == ["ok"]
    with pytest.raises(QuotaExhausted):
        MultiExtractor([Empty()]).extract(SRC)


def test_pdf_mit_getrenntem_preisblock_wird_nicht_geraten(monkeypatch):
    # Fall THE CLUB Gräfelfing: erst alle Namen, dann alle Preise
    from guenstig_crawler import extract
    text = "WIENER SCHNITZEL\nTHE CLUB BURGER\nCAESAR SALAD\n31,50\n19,50\n19,50\n kl.  9,50\ngr.15,50\n7,50\n"
    monkeypatch.setattr(extract, "pdf_to_text", lambda data, *a, **k: text)
    s = Seq([])  # keine Anfrage erlaubt
    assert GroqExtractor(api_key="k", models=["m"], session=s).extract(MenuSource("u", "pdf", data=b"x")) == []


def test_preise_mit_mehreren_groessen_sind_kein_preisblock():
    from guenstig_crawler.extract import prices_detached
    assert not prices_detached("Pizza Margherita\n8,50\n10,50\n14,00\nPizza Salami\n9,50\n11,50\n15,00\n")
    assert not prices_detached("CAESAR SALAD      15,50\nBURGER     19,50\n" * 5)


def test_ausverkaufte_shop_artikel_fallen_weg():
    # Fall Waldheim Gräfelfing: Onlineshop zum Vorbestellen
    from guenstig_crawler.extract import drop_sold_out
    text = ("Schnellansicht\nGulaschsuppe\n8,00 €\nIn den Warenkorb\nHinzugefügt!\nSchnellansicht\n"
            "Roulade\n13,00 €\nAusverkauft\nAusverkauft\nHinzugefügt!\n"
            "Kürbissuppe (vegan)\n6,00 €\nAusverkauft\nAusverkauft\n")
    dishes = [{"name": "Gulaschsuppe", "price": 8.0}, {"name": "Roulade", "price": 13.0},
              {"name": "Kürbissuppe", "price": 6.0}]
    assert [d["name"] for d in drop_sold_out(dishes, text)] == ["Gulaschsuppe"]

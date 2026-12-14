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

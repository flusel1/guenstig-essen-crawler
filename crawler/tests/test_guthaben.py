"""Guthaben nur auf Freigabe: der bezahlte GEMINI_API_KEY darf ohne Kostendeckel nie benutzt werden."""
import re
from pathlib import Path

import pytest

from guenstig_crawler import extract, refresh

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "crawler.yml"


def test_normale_laeufe_nehmen_den_bezahlten_schluessel_nicht(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "bezahlt")
    monkeypatch.setenv("GROQ_API_KEY", "groq")
    monkeypatch.delenv("GEMINI_FREE_API_KEY", raising=False)
    assert [type(e).__name__ for e in extract.build_extractor().extractors] == ["GroqExtractor"]


def test_gratis_schluessel_kommt_vor_groq(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "bezahlt")
    monkeypatch.setenv("GEMINI_FREE_API_KEY", "gratis")
    monkeypatch.setenv("GROQ_API_KEY", "groq")
    *gemini, last = extract.build_extractor().extractors
    assert [g.model for g in gemini] == extract.FREE_GEMINI_MODELS
    assert {g.api_key for g in gemini} == {"gratis"} and type(last).__name__ == "GroqExtractor"


def test_gratis_tageslimit_wechselt_sofort(monkeypatch):
    monkeypatch.setattr(extract.time, "sleep", lambda s: pytest.fail("darf nicht warten"))

    class Antwort:
        status_code = 429
        text = '{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}'

    class Session:
        def post(self, *a, **k):
            return Antwort()

    with pytest.raises(extract.QuotaExhausted):
        extract.GeminiExtractor(api_key="x", session=Session()).extract_hours("Mo 11-22 Uhr")


def test_workflow_gibt_bezahlten_schluessel_nur_schritten_mit_kostendeckel():
    head, *steps = re.split(r"(?m)^(?=      - )", WORKFLOW.read_text(encoding="utf-8"))
    assert "secrets.GEMINI_API_KEY" not in head
    paid = [s for s in steps if "secrets.GEMINI_API_KEY" in s]
    assert paid
    for s in paid:
        assert re.search(r"--[a-z-]*(max-cost-usd|paid-usd) ", s) or "== 'texte_lesen'" in s, s[:80]


def test_geaenderte_karten_kommen_vor_den_oeffnungszeiten():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.index("- name: Speisekarten auffrischen") < text.index("- name: Öffnungszeiten nachtragen")


def test_groq_lehnt_zu_lange_karten_ab_wenn_gemini_eingerichtet_ist(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "groq")
    lang = extract.MenuSource("u", "html", text="\n".join(f"Gericht {i} 9,90 €" for i in range(1500)))
    monkeypatch.delenv("GEMINI_FREE_API_KEY", raising=False)
    allein = extract.build_extractor()
    assert not allein.on_backup and allein.extractors[0]._text(lang)
    monkeypatch.setenv("GEMINI_FREE_API_KEY", "gratis")
    beide = extract.build_extractor()
    assert not beide.on_backup
    beide.extractors = beide.extractors[-1:]  # Gemini-Tageslimit leer
    assert beide.on_backup
    with pytest.raises(ValueError, match="wartet auf Gemini"):
        beide.extractors[0].extract(lang)


@pytest.mark.parametrize("ersatz, gespeichert", [(True, 0), (False, 1)])
def test_ersatz_ki_verdraengt_keine_vollen_karten(ersatz, gespeichert):
    class Ki:
        on_backup = ersatz

        def extract(self, s):
            return [{"name": "Suppe", "price": 7.0, "category": "Hauptgericht"}]

    class Store:
        saved = 0

        def dishes_of(self, i):
            return [{"name": f"G{n}", "price": 9.0, "category": "Hauptgericht", "source": "u"} for n in range(10)]

        def save_restaurant(self, *a):
            self.saved += 1

    store = Store()
    stats = {"checked": 0, "unchanged": 0, "updated": 0, "ai_calls": 0, "skipped": 0}
    refresh._handle([{"id": "1", "name": "Lokal", "dishes": 10, "fingerprint": {"u": "alt"}}],
                    [extract.MenuSource("u", "html", text="Suppe 7,00 €\nEis 3,00 €\nTee 2,00 €")], store, Ki(), stats, [5], 0)
    assert store.saved == gespeichert and stats["skipped"] == 1 - gespeichert


@pytest.mark.parametrize("reset", [False, True])
def test_gekuerzte_karten_vormerken(reset):
    class Store:
        ids = None

        def restaurants_for_refresh(self):
            return [{"id": "a", "name": "Wirt", "dishes": 3, "website": "https://wirt.de"},
                    {"id": "b", "name": "Wirt Filiale", "dishes": 3, "website": "https://wirt.de"},
                    {"id": "c", "name": "Wirt", "dishes": 40, "website": "https://anderer-wirt.de"}]

        def forget_fingerprints(self, ids):
            self.ids = ids

    store = Store()
    hits = refresh.reset_shortened(store, [{"name": "Wirt", "gerichte": 3}], reset=reset)
    assert [r["id"] for r in hits] == ["a", "b"]  # "c" ist inzwischen wieder vollständig
    assert store.ids == (["a", "b"] if reset else None)

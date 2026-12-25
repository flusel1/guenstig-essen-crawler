"""Guthaben nur auf Freigabe: der bezahlte GEMINI_API_KEY darf ohne Kostendeckel nie benutzt werden."""
import re
from pathlib import Path

import pytest

from guenstig_crawler import extract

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

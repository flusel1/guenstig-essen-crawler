"""Gestaltete PDF, von der die KI nur einen Teil liest (Ruff's Imbisskarte, 27.12.2026)."""
import pytest

from guenstig_crawler import extract as ex
from guenstig_crawler.fetch import MenuSource

KARTE = "\n".join(f"Burger {w}  {p},90\nBrioche Bun, Beef und Salat" for w, p in zip(
    ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta", "Theta", "Iota", "Kappa"), range(6, 16)))
ALLE = [{"name": f"Burger {w}", "price": 9.9, "category": "Hauptgericht"}
        for w in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta", "Theta")]


def lies(monkeypatch, erst, dann, text=KARTE):
    monkeypatch.setattr(ex, "pdf_to_text", lambda data, timeout=0: text)
    ki = ex.GeminiExtractor(api_key="x")
    gefragt = []

    def request(source, snippet=""):
        gefragt.append(source.kind)
        if isinstance(dann, Exception) and source.kind == "html":
            raise dann
        return {"dishes": erst if source.kind == "pdf" else dann}
    monkeypatch.setattr(ki, "_request", request)
    monkeypatch.setattr(ki, "_parse", lambda data: data)
    return ki.extract(MenuSource("u.pdf", "pdf", data=b"x")), gefragt


def test_zu_wenige_gerichte_werden_aus_dem_text_nachgelesen(monkeypatch):
    dishes, gefragt = lies(monkeypatch, ALLE[:3], ALLE)
    assert len(dishes) == 8 and gefragt == ["pdf", "html"]


def test_vollstaendige_karte_kostet_keine_zweite_anfrage(monkeypatch):
    assert lies(monkeypatch, ALLE[:4], ALLE)[1] == ["pdf"]


@pytest.mark.parametrize("dann", [[], ALLE[:2], ValueError("kaputt"), ex.QuotaExhausted("leer")])
def test_erstes_ergebnis_bleibt_wenn_der_text_nicht_mehr_bringt(monkeypatch, dann):
    assert len(lies(monkeypatch, ALLE[:3], dann)[0]) == 3


def test_zeilen_mit_preis():
    assert ex.dish_lines("Classic Smash  6,90 8,90\nBacon + 2,00\n8 Stück\nCola 3,90\nChili Cheese   12,90") == 2

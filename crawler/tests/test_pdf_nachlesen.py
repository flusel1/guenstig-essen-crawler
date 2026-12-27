"""Gestaltete PDF, von der die KI nur einen Teil liest (Ruff's Imbisskarte, 27.12.2026)."""
import pytest

from guenstig_crawler import extract as ex
from guenstig_crawler.fetch import MenuSource

KARTE = """Truffled Fries  8,50
Belgische Pommes, Parmesan und Trüffel Mayo
Süßkartoffel-Pommes 6,90
Classic Smash  6,90 8,90
Easy Cheesy  7,90
Crispy Chicken  8,90
Cheese   9,90
Brioche Bun, Beef, doppelt Cheddar, Salat
BBQ  11,90
Holy Guacamoly  11,90
Chili Cheese   12,90
Truffled Beef   13,90
Bacon + 2,00
Alle Burger bis 8,90"""


def dish(name, price):
    return {"name": name, "price": price, "category": "Hauptgericht"}


ERST = [dish("Truffled Fries", 8.5), dish("Süßkartoffel-Pommes", 6.9), dish("Classic Smash", 6.9),
        dish("Easy Cheesy", 7.9), dish("Crispy Chicken", 8.9)]
REST = [dish("Cheese", 9.9), dish("BBQ", 11.9), dish("Holy Guacamoly", 11.9),
        dish("Chili Cheese", 12.9), dish("Truffled Beef", 13.9)]


class KI:
    def __init__(self, erst, dann):
        self.erst, self.dann, self.gefragt = erst, dann, []

    def extract_with_hours(self, source, snippet=""):
        return self.extract(source), {1: []}

    def extract(self, source):
        self.gefragt.append(source)
        if source.kind == "pdf":
            return self.erst
        if isinstance(self.dann, Exception):
            raise self.dann
        return self.dann


def lies(monkeypatch, erst, dann, text=KARTE):
    monkeypatch.setattr(ex, "pdf_to_text", lambda data, timeout=0: text)
    ki = KI(erst, dann)
    dishes, hours = ex.MultiExtractor([ki]).extract_with_hours(MenuSource("u.pdf", "pdf", data=b"x"))
    assert hours == {1: []}
    return dishes, ki.gefragt


def test_uebersehene_zeilen_werden_nachgetragen(monkeypatch):
    dishes, gefragt = lies(monkeypatch, ERST, REST)
    assert dishes == ERST + REST and [s.kind for s in gefragt] == ["pdf", "html"]
    hinweis = gefragt[1].text.split("HINWEIS")[1]
    assert "Chili Cheese 12.90" in hinweis and "Easy Cheesy" not in hinweis


def test_nachgetragen_wird_nur_was_auf_der_karte_steht(monkeypatch):
    dann = REST[:1] + ERST[:1] + [dish("BBQ", 7.5), dish("Pizza Salami", 11.9)]
    assert lies(monkeypatch, ERST, dann)[0] == ERST + REST[:1]


def test_vollstaendige_karte_kostet_keine_zweite_anfrage(monkeypatch):
    assert len(lies(monkeypatch, ERST + REST[:1], REST)[1]) == 1


@pytest.mark.parametrize("dann", [[], ValueError("kaputt"), ex.QuotaExhausted("leer")])
def test_erstes_ergebnis_bleibt_wenn_die_nachfrage_nichts_bringt(monkeypatch, dann):
    assert lies(monkeypatch, ERST, dann)[0] == ERST


def test_reine_beilagen_sind_kein_hauptgericht():
    raw = [dish("Süßkartoffel-Pommes", 6.9), dish("Onion Rings", 7.9), dish("Currywurst mit Pommes", 8.9)]
    assert [d["category"] for d in ex.clean_dishes(raw)] == ["Beilage", "Beilage", "Hauptgericht"]

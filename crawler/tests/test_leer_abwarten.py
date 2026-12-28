"""Ein Lokal wird erst leer, wenn ein zweiter Lauf es bestätigt (Ellerfeldschänke, 28.12.2026)."""
from guenstig_crawler.fetch import MenuSource
from test_refresh import MENU, FakeExtractor, FakeStore, row, run

URL = "https://a.de"
ALT = {"name": "Gyros", "price": 12.9, "category": "Hauptgericht", "source": URL}


class Leer(FakeExtractor):
    def extract(self, source):
        super().extract(source)
        return []


def lauf(prints, extractor, old=(ALT,)):
    store = FakeStore([row("a", URL, prints, dishes=len(old))], old_dishes=list(old))
    stats = run(store, extractor, {URL: MENU})
    assert len(store.saved) == 1
    return store.saved[0][1], store.saved[0][2], stats


def test_erst_der_zweite_leere_lauf_leert():
    prints, dishes, stats = lauf({URL: "p:alt"}, Leer())
    assert dishes is None and stats["leer_abwarten"] == 1  # alte Gerichte bleiben
    ki = Leer()
    prints, dishes, stats = lauf(prints, ki)  # Seite unverändert, trotzdem neu gelesen
    assert ki.calls == 1 and dishes == [] and "leer_abwarten" not in stats
    assert prints == {URL: MenuSource(URL, "html", text=MENU).price_fingerprint}


def test_zweiter_lauf_findet_wieder_gerichte():
    prints, _, _ = lauf({URL: "p:alt"}, Leer())
    prints, dishes, _ = lauf(prints, FakeExtractor())
    assert [d["name"] for d in dishes] == ["Neues Schnitzel"]
    assert not any(p.endswith("|leer") for p in prints.values())


def test_seite_mit_merker_ist_verschwunden():
    ki = Leer()
    same = MenuSource(URL, "html", text=MENU).price_fingerprint
    _, dishes, _ = lauf({URL: same, "https://a.de/karte": "p:x|leer"}, ki)
    assert ki.calls == 1 and dishes == []


def test_abgelaufene_wochenkarte_wird_sofort_geleert():
    _, dishes, _ = lauf({URL: "p:alt"}, Leer(), old=[{**ALT, "validTo": "2020-01-05"}])
    assert dishes == []


def test_ohne_alte_gerichte_kein_merker():
    prints, dishes, _ = lauf({URL: "p:alt"}, Leer(), old=[])
    assert dishes == [] and not prints[URL].endswith("|leer")

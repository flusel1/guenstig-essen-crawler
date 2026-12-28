"""Gewechselte Gerichte bei gleichen Preisen (Mittagsmenü zum Festpreis, 25.12.2026)."""
from guenstig_crawler import __main__ as main_mod
from guenstig_crawler.extract import QuotaExhausted
from guenstig_crawler.fetch import MARK, MenuSource
from guenstig_crawler.gerichte import kept_print, menu_switched, missing_dishes, print_with_mark
from guenstig_crawler import refresh as rf

URL = "https://a.de"
OLD = "Mittagsmenü\nRindergulasch mit Spätzle\n9,90 €\nLinsensuppe\n7,50 €\nKäsespätzle\n8,90 €"
NEW = OLD.replace("Rindergulasch mit Spätzle", "Wiener Schnitzel")
NAMES = ["Rindergulasch mit Spätzle", "Linsensuppe", "Käsespätzle"]


def page(text, url=URL):
    return MenuSource(url, "html", text=text)


def test_switched_dish_is_noticed_although_prices_are_equal():
    assert page(OLD).price_fingerprint == page(NEW).price_fingerprint  # die Lücke
    fp = page(OLD).price_fingerprint
    assert not menu_switched(page(OLD), NAMES, fp)
    assert menu_switched(page(NEW), NAMES, fp)


def test_spelling_differences_are_no_switch():
    text = "Ćevapčići\nRinder-\ngulasch\nKä\u00adse\u00adspätzle\nCrème brûlée\nSCHWEINEBRATEN"
    assert not missing_dishes(["Cevapcici (kleine Portion)", "Rindergulasch", "Käsespätzle", "Creme Brulee",
                               "Schweinebraten", "Ei"], text)
    assert len(missing_dishes(["Forelle Müllerin"], text)) == 1


def test_pdf_and_pages_without_prices_are_not_checked():
    assert not menu_switched(MenuSource("k.pdf", "pdf", data=b"x"), NAMES, "p:1")
    assert not menu_switched(page("Wegen Umbau geschlossen"), NAMES, "p:1")


def test_mark_keeps_fingerprint_valid():
    marked = print_with_mark(page(NEW), NAMES)
    assert marked.startswith(page(NEW).price_fingerprint + MARK)
    assert page(NEW).same_as(marked) and kept_print(page(NEW), marked) == marked
    assert not page(NEW.replace("9,90", "10,90")).same_as(marked)
    assert not menu_switched(page(NEW), NAMES, marked)  # bekannt, nicht noch einmal
    assert menu_switched(page(NEW.replace("Linsensuppe", "Forelle")), NAMES, marked)  # neuer Wechsel
    assert print_with_mark(page(OLD), NAMES) == page(OLD).price_fingerprint
    old_style = page(OLD).fingerprint  # Fingerabdruck über den ganzen Text (bis Dezember 2026)
    assert kept_print(page(OLD), old_style) == page(OLD).price_fingerprint


class Store:
    """Merkt sich Gespeichertes, damit mehrere Tage nacheinander laufen können."""

    def __init__(self, text, names):
        self.prints = {URL: page(text).price_fingerprint}
        self.dishes = [{"name": n, "price": 9.9, "category": "Hauptgericht", "source": URL} for n in names]

    def restaurants_for_refresh(self):
        return [{"id": "a", "name": "A", "lat": 0, "lng": 0, "address": "", "phone": "", "website": URL,
                 "hours": {}, "fingerprint": dict(self.prints), "checked_at": None, "dishes": len(self.dishes),
                 "names": {URL: [d["name"] for d in self.dishes]}}]

    def dishes_of(self, _id):
        return [dict(d) for d in self.dishes]

    def save_restaurant(self, _r, prints, dishes):
        self.prints = prints
        if dishes is not None:
            self.dishes = dishes


class Extractor:
    def __init__(self, *names, quota=99):
        self.names, self.calls, self.quota = names, 0, quota

    def extract(self, _source):
        if self.calls >= self.quota:
            raise QuotaExhausted("leer")
        self.calls += 1
        return [{"name": n, "price": 9.9, "category": "Hauptgericht"} for n in self.names]


def day(monkeypatch, store, extractor, text):
    monkeypatch.setattr(rf, "collect_menu_sources", lambda website, fetcher: [page(text)])
    return rf.run_refresh(store, extractor, workers=1, fetcher_factory=object)


def test_refresh_reads_switched_menu_once(monkeypatch):
    store, ex = Store(OLD, NAMES), Extractor("Wiener Schnitzel", "Linsensuppe", "Käsespätzle")
    assert day(monkeypatch, store, ex, OLD)["unchanged"] == 1 and ex.calls == 0
    stats = day(monkeypatch, store, ex, NEW)
    assert stats["gewechselt"] == 1 and stats["updated"] == 1 and ex.calls == 1
    assert "Wiener Schnitzel" in [d["name"] for d in store.dishes]
    assert day(monkeypatch, store, ex, NEW)["unchanged"] == 1 and ex.calls == 1


def test_renamed_dishes_do_not_cost_ai_every_day(monkeypatch):
    """Die KI übersetzt "Fried eggs": Der Name steht nie auf der Seite."""
    text = "Fried eggs\n7,90 €\nPancakes\n8,90 €\nSalad\n9,90 €"
    store, ex = Store(text, ["Spiegeleier"]), Extractor("Spiegeleier")
    for _ in range(4):
        day(monkeypatch, store, ex, text)
    assert ex.calls == 1  # einmal lesen, dann gemerkt, auch über unveränderte Tage


def test_switched_menu_waits_when_quota_is_empty(monkeypatch):
    store = Store(OLD, NAMES)
    before = dict(store.prints)
    assert day(monkeypatch, store, Extractor(quota=0), NEW)["skipped"] == 1
    assert store.prints == before and len(store.dishes) == 3
    ex = Extractor("Wiener Schnitzel")
    day(monkeypatch, store, ex, NEW)
    assert ex.calls == 1  # am nächsten Tag nachgeholt


def test_area_crawl_keeps_marks(monkeypatch):
    marked = print_with_mark(page(NEW), NAMES)
    monkeypatch.setattr(main_mod, "collect_menu_sources", lambda url, f: [page(NEW)])
    ex = Extractor("Wiener Schnitzel")
    assert main_mod.crawl_restaurant({"website": URL}, None, ex, {URL: marked}) == ({URL: marked}, None, 0)
    # Kette mit Wochenkarte: gleiche Preise, andere Gerichte
    prints, dishes, calls = main_mod.crawl_restaurant(
        {"website": URL}, None, ex, {URL: page(OLD).price_fingerprint}, want_hours=False, names={URL: NAMES})
    assert calls == 1 and dishes[0]["name"] == "Wiener Schnitzel" and prints[URL] == page(NEW).price_fingerprint


def test_failed_reading_keeps_old_dishes_and_retries(monkeypatch):
    """Shirley's Submarine Sandwiches (26.12.2026): ein Gericht gewechselt, die KI fand 0 statt 30."""
    store, before = Store(OLD, NAMES), page(OLD).price_fingerprint
    stats = day(monkeypatch, store, Extractor(), NEW)
    assert stats["skipped"] == 1 and stats["updated"] == 0
    assert len(store.dishes) == 3 and store.prints == {URL: before}
    ex = Extractor("Wiener Schnitzel", "Linsensuppe", "Käsespätzle")
    assert day(monkeypatch, store, ex, NEW)["updated"] == 1 and len(store.dishes) == 3


def test_really_shorter_menu_is_saved(monkeypatch):
    text = "Betriebsferien\nGutschein\n9,90 €\nKaffee\n7,50 €\nKuchen\n8,90 €"
    store = Store(OLD, NAMES)
    # Ganz leer wird das Lokal erst, wenn der nächste Lauf es bestätigt
    assert day(monkeypatch, store, Extractor(), text)["leer_abwarten"] == 1 and len(store.dishes) == 3
    assert day(monkeypatch, store, Extractor(), text)["updated"] == 1 and store.dishes == []


def test_unreadable_ai_answer_is_an_error():
    import pytest
    from guenstig_crawler.extract import GeminiExtractor

    ex = GeminiExtractor(api_key="k")
    ex._request = lambda *_: {"candidates": [{"content": {"parts": [{"text": '{"dishes": [{"name": "Schni'}]}}]}
    with pytest.raises(ValueError):
        ex.extract(page(OLD))
    ex._request = lambda *_: {"candidates": [{"content": {"parts": [{"text": '{"dishes": []}'}]}}]}
    assert ex.extract(page(OLD)) == []

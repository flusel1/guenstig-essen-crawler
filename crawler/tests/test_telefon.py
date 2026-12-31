"""Telefonnummern von der Webseite (Amca's Kebab Gröbenzell, 31.12.2026)."""
import pytest

import guenstig_crawler.refresh as rf
from guenstig_crawler.fetch import MenuSource
from guenstig_crawler.telefon import Areas, normalize, phone_in, read_phone

from test_refresh import MENU, FakeExtractor, FakeStore, row


@pytest.mark.parametrize("raw,want", [
    ("+498920001270", "+498920001270"), ("089 / 2000 12-70", "+498920001270"),
    ("+49 (0) 89 20001270", "+498920001270"), ("+49 089 20001270", "+498920001270"),
    ("0049 89 20001270", "+498920001270"), ("tel%20089%2020001270", "+498920001270"),
    ("0123456789", ""), ("0900 1234567", ""), ("+43 1 5551234", ""), ("089", ""), ("", ""),
])
def test_normalize(raw, want):
    assert normalize(raw) == want


def test_order_schema_link_text():
    schema = '<script type="application/ld+json">{"@type":"Restaurant","telephone":"089 111 2223"}</script>'
    link = '<a href="tel:+49893334445">Anrufen</a>'
    assert phone_in(schema + link) == "+49891112223"
    assert phone_in(link + "<p>Tel. 089 5556667</p>") == "+49893334445"
    assert phone_in("<footer><p>Telefon:</p><p>089 5556667</p></footer>") == "+49895556667"


def test_unclear_or_foreign_numbers_are_ignored():
    assert phone_in('<a href="tel:0891112223">Nord</a><a href="tel:0894445556">Süd</a>') == ""
    assert phone_in("<p>Telefax: 089 5556667</p><p>Fax 089 5556667</p>") is None
    assert phone_in("<p>Tel./Fax: 089 5556667</p>") is None
    assert phone_in("<p>Hotel 0891112223, Bestellnummer 0891112223</p>") is None
    assert phone_in('<a href="tel:01711234888">Handy</a><a href="tel:0894445556">Laden</a>') == "+49894445556"


class Fetcher:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url):
        self.asked.append(url)
        if url not in self.pages:
            return None
        return type("R", (), {"headers": {"Content-Type": "text/html"}, "text": self.pages[url], "url": url})()


def test_imprint_only_when_home_has_none():
    home = '<a href="/impressum">Impressum</a>'
    f = Fetcher({"https://a.de/impressum": "<p>Telefon 089 5556667</p>"})
    assert read_phone(home, "https://a.de/", f) == "+49895556667"
    f = Fetcher({})
    assert read_phone(home + '<a href="tel:0891112223">x</a>', "https://a.de/", f) == "+49891112223"
    assert f.asked == []


def test_no_mobile_from_imprint_but_from_home():
    home = '<a href="/impressum">Impressum</a>'
    f = Fetcher({"https://a.de/impressum": "<p>Mobil 0171 1234888</p>"})
    assert read_phone(home, "https://a.de/", f) == ""
    assert read_phone("<p>Mobil 0171 1234888</p>", "https://a.de/", f) == "+491711234888"


def test_area_code_must_occur_nearby():
    areas = Areas([{"lat": 48.14, "lng": 11.57, "phone": "089 1112223"},
                   {"lat": 51.5, "lng": 7.1, "phone": "0209 111222"}])
    here = {"lat": 48.15, "lng": 11.47}
    assert areas.fits("+49895556667", here)
    assert not areas.fits("+4920997260337", here)
    assert areas.fits("+491711234888", here)


def refresh(rows, monkeypatch):
    html = '<a href="tel:0891112223">Anrufen</a>'
    monkeypatch.setattr(rf, "collect_menu_sources", lambda website, fetcher, skip=None: [
        MenuSource(website, "html", text=MENU, html=html, final_url=website)])
    store, phones = FakeStore(rows), {}
    save = store.save_restaurant
    store.save_restaurant = lambda r, p, d: (phones.__setitem__(r["id"], r["phone"]), save(r, p, d))
    stats = rf.run_refresh(store, FakeExtractor(), workers=2, fetcher_factory=lambda: Fetcher({}))
    return phones, stats


def test_refresh_saves_missing_phone_and_keeps_known(monkeypatch):
    phones, stats = refresh([{**row("a", "https://a.de", {}), "lat": 48.1, "lng": 11.5},
                             {**row("b", "https://b.de", {}), "phone": "089 4445556",
                              "lat": 48.1, "lng": 11.6}], monkeypatch)
    assert phones == {"a": "+49891112223", "b": "089 4445556"}
    assert stats["telefon"] == 1


def test_refresh_ignores_sites_shared_by_branches(monkeypatch):
    phones, _ = refresh([{**row("a", "https://a.de/nord", {}), "lat": 48.1, "lng": 11.5},
                         {**row("b", "https://a.de/sued", {}), "lat": 48.2, "lng": 11.6}], monkeypatch)
    assert set(phones.values()) == {""}

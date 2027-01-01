"""Kaputte Adressen auf einer Webseite dürfen den Lauf nicht abbrechen (Burger King Kassel, 1.1.2027)."""
import pytest

import guenstig_crawler.__main__ as main_mod
from guenstig_crawler.adressen import join_url
from guenstig_crawler.fetch import find_menu_images, find_menu_links
from guenstig_crawler.filialen import _links
from guenstig_crawler.telefon import _contact_links
from guenstig_crawler.website_hours import find_hours_link

SEITE = "https://x.de/speisekarte"
KAPUTT = "https://[bild/speisekarte.jpg"


def test_join_url():
    assert join_url(SEITE, "/a.jpg") == "https://x.de/a.jpg"
    assert join_url(SEITE, KAPUTT) == "" == join_url("", KAPUTT)


@pytest.mark.parametrize("bild", [
    f'<img src="{KAPUTT}">', f'<a href="{KAPUTT}"><img src="{KAPUTT}"></a>', f'<img srcset="{KAPUTT} 800w">'])
def test_kaputtes_bild_wird_uebergangen(bild):
    assert find_menu_images(bild + '<img src="/gut.jpg">', SEITE) == ["https://x.de/gut.jpg"]


def test_kaputte_links_werden_uebergangen():
    html = f'<a href="{KAPUTT}">Kontakt Speisekarte</a><a href="/kontakt">Kontakt Speisekarte</a>'
    gut = "https://x.de/kontakt"
    assert find_menu_links(html, SEITE) == [gut]
    assert find_hours_link(html, SEITE) == gut
    assert _contact_links(html, SEITE) == [(gut, False)]
    assert [u for u, _ in _links(html, SEITE)] == [gut]


def test_fehler_bei_einem_lokal_stoppt_den_lauf_nicht(monkeypatch):
    saved = []

    class FakeStore:
        def pending_areas(self, n): return [{"cell": "c", "lat": 48.14, "lng": 11.58, "requests": 1}]
        def known_restaurants(self, ids): return {}
        def save_restaurant(self, r, prints, dishes): saved.append(r["id"])
        def mark_area_crawled(self, cell): pass

    def crawl(r, f, e, old):
        if r["id"] == "osm-node-1":
            raise ValueError("Invalid IPv6 URL")
        return {}, [], 0

    monkeypatch.setattr(main_mod, "SupabaseStore", FakeStore)
    monkeypatch.setattr(main_mod, "fetch_restaurants", lambda *a: [
        {"id": "osm-node-1", "name": "kaputt", "lat": 48.14, "lng": 11.58, "website": "a"},
        {"id": "osm-node-2", "name": "gut", "lat": 48.141, "lng": 11.58, "website": "b"}])
    monkeypatch.setattr(main_mod, "PoliteFetcher", lambda: None)
    monkeypatch.setattr(main_mod, "build_extractor", lambda: None)
    monkeypatch.setattr(main_mod, "crawl_restaurant", crawl)
    assert main_mod.main(["--supabase", "--limit", "5"]) == 0
    assert saved == ["osm-node-2"]

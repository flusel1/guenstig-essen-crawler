"""Gasthof Groß, Bergkirchen (27.12.2026): Karten unter /speisen-getraenke, Link ohne Text."""
from guenstig_crawler import fetch
from guenstig_crawler import refresh as rf
from guenstig_crawler.osm import is_paused
from test_refresh import FakeExtractor, FakeStore, MENU, row, run

GROSS = "osm-node-7516038993"
HOME = '<a href="kontakt"></a><a href="speisen-getraenke"></a><a href="gasthof">Gasthof</a>'
SUB = "".join(f'<a href="Speisekarten/{n}.pdf">{n}</a>' for n in (
    "Mittagskarte", "Tageskarte", "Menüvorschläge", "Speisekarte", "SpeisekarteEnglisch",
    "Sonntagskarte", "Getränkekarte"))


def test_speisen_page_is_found_and_regular_card_wins(monkeypatch):
    class Resp:
        def __init__(self, url, text, ctype="text/html"):
            self.url, self.text, self.headers, self.content = url, text, {"Content-Type": ctype}, b"%PDF"

    class F:
        def get(self, url):
            if url.endswith(".pdf"):
                return Resp(url, "", "application/pdf")
            return Resp(url, SUB if "speisen" in url else HOME)

    monkeypatch.setattr(fetch, "_with_browser_if_needed", lambda url, h: (h, fetch.visible_text(h)))
    sources = fetch.collect_menu_sources("https://g.de/", F())
    names = [s.url.rsplit("/", 1)[-1] for s in sources if s.kind == "pdf"]
    assert names == ["Mittagskarte.pdf", "Tageskarte.pdf", "Speisekarte.pdf"]


def test_weak_link_never_displaces_other_links():
    html = ('<a href="/speisen">Speisen</a><a href="/aktion">Aktion</a>'
            '<a href="/speisekarte">Karte</a><a href="/menuevorschlaege-menu">Feiern</a>')
    assert fetch.find_menu_links(html, "https://g.de/") == [
        "https://g.de/speisekarte", "https://g.de/aktion", "https://g.de/menuevorschlaege-menu", "https://g.de/speisen"]


def test_party_menu_is_still_read_if_alone():
    links = fetch.find_menu_links('<a href="/Menüvorschläge.pdf">Menüs</a>', "https://g.de/")
    assert links == ["https://g.de/Menüvorschläge.pdf"]


def test_paused_until_reopening(monkeypatch):
    assert is_paused(GROSS, "2027-01-30") and not is_paused(GROSS, "2027-01-31")
    assert not is_paused("osm-node-1", "2026-12-27")
    pages = {"https://a.de": MENU, "https://b.de": MENU}
    monkeypatch.setattr(rf, "is_paused", lambda i: i == GROSS)
    store = FakeStore([row(GROSS, "https://a.de", {}, 0), row("b", "https://b.de", {}, 0)])
    run(store, FakeExtractor(), pages)
    assert [s[0] for s in store.saved] == ["b"]

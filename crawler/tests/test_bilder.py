"""Speisekarten, die nur als Fotos auf der Webseite stehen (Wirtshaus in Gröbenzell)."""
import pytest

import guenstig_crawler.fetch as fe
from guenstig_crawler.extract import GeminiExtractor, GroqExtractor
from guenstig_crawler.fetch import MenuSource, collect_menu_sources, find_menu_images

BIG = b"x" * fe.MIN_IMAGE_BYTES
HOME = '<a href="/unsere-speisekarten/">Unsere Speisekarten</a><img src="/terrasse.jpg">' + "Willkommen " * 50
MENU = ('<nav><img src="/nav.png"></nav><p>' + "Unsere Karten " * 40 + '</p><img src="/logo.png">'
        '<a href="javascript:" data-href="/gross/1.jpg"><img src="/klein/1.jpg"></a>'
        '<img src="/s.png" srcset="/s,w_400.png 400w, /s,w_1600.png 1600w">'
        '<img src="/symbol.png"><img src="data:image/png;base64,AAAA">')


class Resp:
    def __init__(self, url, content, ctype):
        self.url, self.content, self.headers = url, content, {"Content-Type": ctype}
        self.text = content.decode()


class Fetcher:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def get(self, url):
        self.asked.append(url)
        hit = self.pages.get(url)
        return Resp(url, *hit) if hit else None


def pages(menu=MENU):
    return {"https://w.de/": (HOME.encode(), "text/html"),
            "https://w.de/unsere-speisekarten/": (menu.encode(), "text/html"),
            "https://w.de/gross/1.jpg": (BIG, "image/jpeg"),
            "https://w.de/s,w_1600.png": (BIG + b"2", "image/png; q=1"),
            "https://w.de/symbol.png": (b"klein", "image/png")}


def test_finds_largest_version_and_skips_logo_and_navigation():
    assert find_menu_images(MENU, "https://w.de/unsere-speisekarten/") == [
        "https://w.de/gross/1.jpg", "https://w.de/s,w_1600.png", "https://w.de/symbol.png"]


def test_other_pages_only_images_named_like_a_menu():
    html = '<img src="/terrasse.jpg"><img src="/Speisekarte-1.jpg"><img src="/2.jpg" alt="Mittagskarte">'
    assert find_menu_images(html, "https://w.de/") == ["https://w.de/Speisekarte-1.jpg", "https://w.de/2.jpg"]


def test_photos_become_one_source():
    sources = collect_menu_sources("https://w.de/", Fetcher(pages()))
    assert [s.kind for s in sources] == ["html", "html", "images"]
    photos = sources[-1]
    assert photos.url == "https://w.de/unsere-speisekarten/#bilder"
    assert [m for m, _ in photos.images] == ["image/jpeg", "image/png"]  # Symbol ist zu klein
    assert photos.same_as(photos.price_fingerprint)
    assert photos.price_fingerprint != MenuSource("x", "images", images=photos.images[:1]).price_fingerprint


def test_no_photos_when_prices_are_text():
    f = Fetcher(pages(MENU + "<p>Schnitzel 9,90 €</p><p>Braten 12,90 €</p><p>Gulasch 11,50 €</p>"))
    assert [s.kind for s in collect_menu_sources("https://w.de/", f)] == ["html", "html"]
    assert not any(u.endswith((".jpg", ".png")) for u in f.asked)


def test_gemini_gets_all_photos_in_high_resolution():
    sent = {}

    class Session:
        def post(self, url, json, **kw):
            sent.update(json)
            answer = '{"dishes": [{"name": "Schweinsbraten", "price": 13.9, "category": "Hauptgericht"}]}'

            class R:
                status_code = 200
                raise_for_status = staticmethod(lambda: None)
                json = staticmethod(lambda: {"candidates": [{"content": {"parts": [{"text": answer}]}}]})
            return R()
    src = MenuSource("https://w.de/#bilder", "images", images=[("image/jpeg", b"a"), ("image/png", b"b")])
    dishes = GeminiExtractor(api_key="k", session=Session()).extract(src)
    assert [d["name"] for d in dishes] == ["Schweinsbraten"]
    mimes = [p["inline_data"]["mime_type"] for p in sent["contents"][0]["parts"][1:]]
    assert mimes == ["image/jpeg", "image/png"]
    assert sent["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_HIGH"


def test_groq_refuses_photos_instead_of_saving_nothing():
    with pytest.raises(ValueError):
        GroqExtractor(api_key="k").extract(MenuSource("u", "images", images=[("image/png", b"a")]))


def _gemini(answers):
    """Gemini-Attrappe: je Anfrage die nächste Antwort (Liste von Gerichten oder None = kaputt)."""
    import json as js
    sent = []

    class Session:
        def post(self, url, json, **kw):
            answer = answers[len(sent)]
            sent.append(json["contents"][0]["parts"])
            text = "kaputt" if answer is None else js.dumps({"dishes": answer})

            class R:
                status_code = 200
                raise_for_status = staticmethod(lambda: None)
                json = staticmethod(lambda: {"candidates": [{"content": {"parts": [{"text": text}]}}]})
            return R()
    return GeminiExtractor(api_key="k", session=Session()), sent


def dish(name, price=9.9):
    return {"name": name, "price": price, "category": "Hauptgericht"}


def test_many_photos_are_read_in_small_groups():
    src = MenuSource("u#bilder", "images", images=[("image/png", bytes([i])) for i in range(14)])
    gemini, sent = _gemini([[dish("Schnitzel")], [dish("Gulasch")], [], [dish("Schnitzel"), dish("Pizza")]])
    dishes, _ = gemini.extract_with_hours(src, "Mo-So 11-23 Uhr")
    assert [d["name"] for d in dishes] == ["Schnitzel", "Gulasch", "Pizza"]  # Doppeltes nur einmal
    assert [len(parts) - 1 for parts in sent] == [4, 4, 4, 2] and src.ai_requests == 4
    assert ["11-23 Uhr" in parts[0]["text"] for parts in sent] == [True, False, False, False]
    assert MenuSource("u", "pdf", data=b"x").ai_requests == 1


def test_unreadable_answer_for_one_group_fails_whole_menu():
    src = MenuSource("u#bilder", "images", images=[("image/png", bytes([i])) for i in range(6)])
    gemini, _ = _gemini([[dish("Schnitzel")], None])
    with pytest.raises(ValueError):
        gemini.extract(src)

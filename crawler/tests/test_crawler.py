import json
from datetime import date

from guenstig_crawler.extract import GeminiExtractor, clean_dishes, keep_cheapest
from guenstig_crawler.fetch import MenuSource, find_menu_links, visible_text
from guenstig_crawler.opening_hours import parse_opening_hours
from guenstig_crawler.osm import element_to_restaurant


def test_opening_hours_common_forms():
    h = parse_opening_hours("Mo-Fr 11:00-22:00; Sa 12:00-23:00")
    assert h["1"] == [["11:00", "22:00"]] and h["5"] == [["11:00", "22:00"]]
    assert h["6"] == [["12:00", "23:00"]] and "7" not in h


def test_opening_hours_split_and_off():
    h = parse_opening_hours("Mo-Su 11:30-14:30,17:30-22:30; Mo off")
    assert "1" not in h
    assert h["2"] == [["11:30", "14:30"], ["17:30", "22:30"]]


def test_opening_hours_unknown_and_midnight():
    assert parse_opening_hours("nach Vereinbarung") == {}
    assert parse_opening_hours("Fr,Sa 18:00-02:00")["5"] == [["18:00", "02:00"]]
    assert len(parse_opening_hours("24/7")) == 7


def test_osm_element():
    r = element_to_restaurant({"type": "node", "id": 1, "lat": 48.1, "lon": 11.5, "tags": {
        "name": "Test", "addr:street": "Weg", "addr:housenumber": "3", "addr:postcode": "80331",
        "addr:city": "München", "website": "https://x.de", "opening_hours": "Mo 10:00-12:00"}})
    assert r["address"] == "Weg 3, 80331 München"
    assert r["hours"] == {"1": [["10:00", "12:00"]]}


def test_find_menu_links_prefers_menu_and_pdf():
    html = """<a href="/impressum">Impressum</a><a href="/speisekarte">Speisekarte</a>
    <a href="https://cdn.example.org/mittagskarte.pdf">Mittagskarte</a>
    <a href="https://facebook.com/x">Menu bei Facebook</a>"""
    links = find_menu_links(html, "https://wirt.de/")
    assert "https://wirt.de/speisekarte" in links
    assert "https://cdn.example.org/mittagskarte.pdf" in links
    assert not any("facebook" in l or "impressum" in l for l in links)


def test_visible_text_strips_scripts():
    assert visible_text("<script>x()</script><p>Schnitzel 9,90 €</p>") == "Schnitzel 9,90 €"


def test_clean_dishes_validates():
    out = clean_dishes([
        {"name": "Schnitzel", "price": 9.9, "days": [2], "special": "Schnitzeltag", "from": "", "to": ""},
        {"name": "Schnitzel", "price": 9.9},            # doppelt
        {"name": "Teurer Fehler", "price": 990},       # unplausibel
        {"name": "Ohne Preis", "price": None},
        {"name": "Mittag", "price": "8.5", "from": "11:30", "to": "14:30", "days": [1, 2, 3, 4, 5, 6, 7]},
    ])
    assert [d["name"] for d in out] == ["Schnitzel", "Mittag"]
    assert out[0]["days"] == [2] and out[0]["special"] == "Schnitzeltag"
    assert "days" not in out[1] and out[1]["from"] == "11:30"


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, headers, json, timeout):
        self.calls.append((url, json))
        dishes = {"dishes": [{"name": "Pasta del giorno", "price": 8.5, "days": [1, 2, 3, 4, 5]}]}
        return FakeResponse({"candidates": [{"content": {"parts": [{"text": __import__("json").dumps(dishes)}]}}]})


def test_extractor_sends_text_and_parses():
    s = FakeSession()
    ex = GeminiExtractor(api_key="k", model="m", session=s, today=date(2026, 12, 9))
    out = ex.extract(MenuSource("https://x.de", "html", text="Pasta del giorno 8,50"))
    assert out == [{"name": "Pasta del giorno", "price": 8.5, "category": "Sonstiges",
                    "vegetarian": False, "days": [1, 2, 3, 4, 5]}]
    url, body = s.calls[0]
    assert "/models/m:generateContent" in url
    assert "Mittwoch" in body["contents"][0]["parts"][0]["text"]


def test_extractor_sends_pdf_inline():
    s = FakeSession()
    GeminiExtractor(api_key="k", model="m", session=s).extract(MenuSource("u", "pdf", data=b"%PDF"))
    assert s.calls[0][1]["contents"][0]["parts"][1]["inline_data"]["mime_type"] == "application/pdf"


def test_keep_cheapest_keeps_offers_and_drops_sides():
    dishes = [{"name": f"G{i}", "price": 10 + i, "category": "Hauptgericht"} for i in range(15)]
    dishes += [{"name": "Brezn", "price": 1.5, "category": "Beilage"},
               {"name": "Mini-Snack", "price": 5.5, "category": "Hauptgericht"},
               {"name": "Schnitzeltag", "price": 13, "category": "Hauptgericht", "days": [2]},
               {"name": "Mittag", "price": 9.9, "category": "Mittagstisch", "from": "11:30", "to": "14:00"}]
    out = keep_cheapest(dishes, 5)
    names = [d["name"] for d in out]
    assert "Brezn" not in names and "Mini-Snack" not in names and "G5" not in names
    assert "Schnitzeltag" in names and "Mittag" in names
    assert len(out) == 7


def test_all_dishes_from_6_to_16_euro_are_kept():
    """Wunsch Michael 14.12.2026: nicht nur die 10 günstigsten, sondern alle
    Hauptgerichte von 6 bis einschließlich 16 €."""
    dishes = [{"name": f"G{i}", "price": 6 + i * 0.5, "category": "Hauptgericht"} for i in range(30)]
    dishes += [{"name": "Teures Angebot", "price": 24.9, "category": "Hauptgericht", "days": [5]},
               {"name": "Steak", "price": 16.5, "category": "Hauptgericht"}]
    out = keep_cheapest(dishes)
    prices = [d["price"] for d in out]
    assert len(out) == 21 and min(prices) == 6 and max(prices) == 16.0
    assert "Steak" not in [d["name"] for d in out] and "Teures Angebot" not in [d["name"] for d in out]


def test_prompt_asks_for_all_dishes_up_to_16_euro():
    from guenstig_crawler.extract import PROMPT
    assert "ALLE Hauptgerichte" in PROMPT and "16 Euro" in PROMPT and "15" not in PROMPT


def test_keep_cheapest_drops_duplicates_from_same_page_twice():
    """Ratsstuben Dalmacija-Grill: "/" und "/index.html" sind dieselbe Seite,
    jedes Gericht stand deshalb zweimal in der Datenbank."""
    page = [{"name": "Cevapcici (kleine Portion)", "price": 10.9, "category": "Hauptgericht"},
            {"name": "Fleischspieß", "price": 11.5, "category": "Hauptgericht"}]
    out = keep_cheapest(page + [dict(d) for d in page], 10)
    assert [d["name"] for d in out] == ["Cevapcici (kleine Portion)", "Fleischspieß"]
    # gleicher Name, anderer Preis bleibt (z. B. Mittagskarte und Abendkarte)
    out = keep_cheapest(page + [{"name": "Fleischspieß", "price": 15.9, "category": "Hauptgericht"}], 10)
    assert len(out) == 3


def test_prompt_marks_small_portions():
    from guenstig_crawler.extract import PROMPT
    assert "Kleine Portionen" in PROMPT and "(kleine Portion)" in PROMPT


def test_same_page_under_two_addresses_is_read_once(monkeypatch):
    from guenstig_crawler import fetch

    class Resp:
        def __init__(self, url, text):
            self.url, self.text, self.headers, self.content = url, text, {"Content-Type": "text/html"}, b""

    html = '<html><body><a href="/index.html">Speisekarte</a> Cevapcici 10,90 €</body></html>'

    class F:
        def get(self, url):
            return Resp(url, html)

    monkeypatch.setattr(fetch, "_with_browser_if_needed", lambda url, h: (h, "Cevapcici 10,90 €"))
    monkeypatch.setattr(fetch, "find_menu_links", lambda h, u: ["https://r.de/index.html"])
    sources = fetch.collect_menu_sources("https://r.de/", F())
    assert [s.url for s in sources] == ["https://r.de/"]


def test_portion_headings_are_highlighted_for_ai():
    from guenstig_crawler.extract import mark_portion_sections
    text = "Grill\nCevapcici\n15,90€\nKleine Portionen\nCevapcici\n10,90€\nFür unsere kleinen Gäste:\nSchnitzel 8,50 €"
    out = mark_portion_sections(text).splitlines()
    assert out[3].startswith("### ABSCHNITT") and "(kleine Portion)" in out[3]
    assert "(Kinderteller)" in out[6]
    assert out[:3] == ["Grill", "Cevapcici", "15,90€"]
    # normale Zeilen mit diesen Wörtern bleiben unverändert
    assert mark_portion_sections("Kinderschnitzel mit Pommes 8,50 €") == "Kinderschnitzel mit Pommes 8,50 €"


DALMACIJA = """Grillspezialitäten
Cevapcici
15,90€
Hackfleischröllchen mit Djuvecreis
Kleine Portionen
Kleines Schnitzel
11,50€
Mit Pommes frites
Fleischspieß
11,50€
Mit Pommes frites
Cevapcici
10,90€
Mit Pommes frites
Leber vom Rost
12,90€
Jungbullenleber mit Pommes frites
Spaghetti Bolognese
11,90€
mit Fleischsoße
Spaghetti Carbonara
12,90€
Schafskäse
11,90€
gebacken mit Toastbrot
Lachsfilet
19,90€
Fischgerichte
Calamari
21,90€"""


def test_small_portions_are_labelled_without_ai():
    """Ratsstuben Dalmacija-Grill: Die KI gab "Cevapcici 10,90 €" ohne Hinweis aus,
    auf der Webseite steht es unter "Kleine Portionen" (normal 15,90 €)."""
    from guenstig_crawler.extract import label_portions
    dishes = [{"name": "Cevapcici", "price": 10.9}, {"name": "Cevapcici", "price": 15.9},
              {"name": "Fleischspieß", "price": 11.5}, {"name": "Calamari", "price": 21.9},
              {"name": "Lachsfilet", "price": 19.9},
              {"name": "Kleines Schnitzel (kleine Portion)", "price": 11.5}]
    names = [d["name"] for d in label_portions(dishes, DALMACIJA)]
    assert names == ["Cevapcici (kleine Portion)", "Cevapcici", "Fleischspieß (kleine Portion)",
                     "Calamari", "Lachsfilet", "Kleines Schnitzel (kleine Portion)"]
    # ohne solche Überschrift bleibt alles, wie es ist
    assert label_portions([{"name": "Cevapcici", "price": 10.9}], "Cevapcici 10,90 €")[0]["name"] == "Cevapcici"


def test_pdfs_linked_on_menu_subpage_are_fetched(monkeypatch):
    """Ming House: /speisekarte/ hat keine Preise, nur PDF-Links."""
    from guenstig_crawler import fetch

    home = '<html><body><a href="/speisekarte/">Speisekarte</a></body></html>'
    sub = ('<html><body>'
           '<a href="/up/SpeisekarteFINAL.pdf">Speisekarte</a>'
           '<a href="/up/Mittag_MenuFINAL.pdf">Mittagsmenü</a>'
           '<a href="/up/HappyHour_Menu_FINAL.pdf">Happy Hour Menü</a>'
           '<a href="/up/Weinkarte_FINAL.pdf">Weinkarte</a>'
           '<a href="/up/Getraenkekarte_FINAL.pdf">Getränkekarte</a>'
           '</body></html>')

    class Resp:
        def __init__(self, url, text, ctype="text/html"):
            self.url, self.text, self.headers, self.content = url, text, {"Content-Type": ctype}, b"%PDF"

    asked = []

    class F:
        def get(self, url):
            asked.append(url)
            if url.endswith(".pdf"):
                return Resp(url, "", "application/pdf")
            return Resp(url, sub if "speisekarte" in url else home)

    monkeypatch.setattr(fetch, "_with_browser_if_needed", lambda url, h: (h, fetch.visible_text(h)))
    sources = fetch.collect_menu_sources("https://ming.de/", F())
    pdfs = [s.url for s in sources if s.kind == "pdf"]
    assert pdfs == ["https://ming.de/up/Mittag_MenuFINAL.pdf", "https://ming.de/up/SpeisekarteFINAL.pdf",
                    "https://ming.de/up/HappyHour_Menu_FINAL.pdf"]
    assert not any("wein" in u.lower() or "getraenk" in u.lower() for u in asked)


def test_kids_heading_fuer_die_kleinen_is_highlighted():
    # Stadl Kart-Palast: Kindergerichte 7,90 wurden als Mittagstisch gespeichert
    from guenstig_crawler.extract import mark_portion_sections
    out = mark_portion_sections("SALATE\n FÜR DIE KLEINEN               \nPUTENSCHNITZEL\n7,90").splitlines()
    assert "(Kinderteller)" in out[1] and out[2] == "PUTENSCHNITZEL"


def test_invented_dish_from_drinks_card_is_dropped():
    from guenstig_crawler.extract import drop_invented
    drinks = "CHIANTI CLASSICO 6,90\nCAIPIRINHA\nCachaca mit Limettensaft\n9,80\n7,90\n" * 20
    dishes = [{"name": "Classic-Pizzen", "price": 7.9}, {"name": "Caipirinha (Happy Hour)", "price": 7.9}]
    assert [d["name"] for d in drop_invented(dishes, drinks)] == ["Caipirinha (Happy Hour)"]
    # kurzer Text (z. B. eingescannte PDF): nichts verwerfen
    assert len(drop_invented(dishes, "Getränke")) == 2
    # Silbentrennung am Zeilenende
    assert drop_invented([{"name": "Schweinebraten", "price": 9.9}], "Schweine-\nbraten 9,90 " + "x " * 200)


def test_week_range_from_header_is_added():
    from guenstig_crawler.extract import add_week_range
    text = "\n07.12.26 - 11.12.26\n\nAus der Stadl Küche\nSpareribs\n11,80 €\nAlle Classic-Pizzen in Klein 7,40 €"
    out = add_week_range([{"name": "Spareribs", "price": 11.8},
                          {"name": "X", "price": 8, "validFrom": "2026-12-01", "validTo": "2026-12-02"}], text)
    assert (out[0]["validFrom"], out[0]["validTo"]) == ("2026-12-07", "2026-12-11")
    assert out[1]["validTo"] == "2026-12-02"
    # Zeitraum nicht oben oder lange Speisekarte: nichts ändern
    assert "validTo" not in add_week_range([{"name": "a", "price": 9}], "Karte\n" * 8 + "24.12.26 - 26.12.26")[0]
    assert "validTo" not in add_week_range([{"name": "a", "price": 9}], text + "x" * 4000)[0]


def test_drinks_pdfs_are_recognised():
    from guenstig_crawler.fetch import is_drinks_pdf
    assert is_drinks_pdf("https://cdn.x/_l3iLRgGUPWQOdVt_Getr%C3%A4nkeHerbst2026_v3.pdf")
    assert is_drinks_pdf("https://x.de/weinkarte.pdf")
    assert not is_drinks_pdf("https://x.de/SpeisekarteHerbst2026.pdf")
    assert not is_drinks_pdf("https://x.de/speisen-und-getraenke.pdf")
    assert not is_drinks_pdf("https://x.de/getraenke")  # keine PDF


def test_unreadable_pdf_text_keeps_dishes():
    from guenstig_crawler.extract import drop_invented
    assert len(drop_invented([{"name": "Schnitzel", "price": 9.9}], "\x01\x02 ##?? qqqq " * 100)) == 1
    assert not drop_invented([{"name": "Pizza mit Salami", "price": 9}], "Cola mit Eis 3,00 " * 30)


def test_fix_encoding_utf8_without_charset():
    """Fall Nemo Schifferstadt: Server schickt kein charset, Seite ist UTF-8."""
    import requests
    from guenstig_crawler.fetch import fix_encoding, price_lines
    r = requests.Response()
    r._content = "Die Margherita\n10€\nGroßer Salat 9 €".encode("utf-8")
    r.headers["Content-Type"] = "text/html"
    r.encoding = "ISO-8859-1"
    fix_encoding(r)
    assert "10€" in r.text and price_lines(r.text)
    r2 = requests.Response()
    r2._content = "Schnitzel 12,50 €".encode("cp1252")
    r2.headers["Content-Type"] = "text/html"
    r2.encoding = "ISO-8859-1"
    fix_encoding(r2)  # kein gültiges UTF-8: unverändert lassen
    assert r2.encoding == "ISO-8859-1"


def test_speisenkarte_pdf_next_to_weekly_and_daily_card_is_fetched(monkeypatch):
    """Pfälzer Residenz Weinstube (16.12.2026): Unterseite verlinkt Speisen-, Wochen-
    und Tageskarte als PDF. Nur 2 wurden geholt, die reguläre Speisenkarte fehlte."""
    from guenstig_crawler import fetch

    home = '<html><body><a href="/speisenkarte.html">Unsere Speisenkarten</a></body></html>'
    sub = ('<html><body>Hier finden Sie neben unserer regulären '
           '<a href="/files/pfaelzerweinstube/PDFs/Speisenkarte.pdf">Speisekarte</a> auch eine '
           '<a href="/files/pfaelzerweinstube/PDFs/Wochenkarte.pdf">Wochenkarte</a> und eine '
           '<a href="/files/pfaelzerweinstube/PDFs/Tageskarte.pdf">Tageskarte</a>'
           '<a href="/files/pfaelzerweinstube/PDFs/Weinkarte.pdf">Unsere Weine</a></body></html>')

    class Resp:
        def __init__(self, url, text, ctype="text/html"):
            self.url, self.text, self.headers, self.content = url, text, {"Content-Type": ctype}, b"%PDF"

    class F:
        def get(self, url):
            if url.endswith(".pdf"):
                return Resp(url, "", "application/pdf")
            return Resp(url, sub if "speisenkarte" in url else home)

    monkeypatch.setattr(fetch, "_with_browser_if_needed", lambda url, h: (h, fetch.visible_text(h)))
    sources = fetch.collect_menu_sources("https://www.pfaelzerweinstube.de/", F())
    names = [s.url.rsplit("/", 1)[-1] for s in sources if s.kind == "pdf"]
    assert names[0] == "Speisenkarte.pdf"
    assert sorted(names) == ["Speisenkarte.pdf", "Tageskarte.pdf", "Wochenkarte.pdf"]


def test_scanned_pdf_is_read_in_high_resolution():
    """Eingescannte Karte ohne Text: Gemini soll sie in hoher Auflösung ansehen."""
    from test_pdf_text import _pdf_with_text
    s = FakeSession()
    GeminiExtractor(api_key="k", model="m", session=s).extract(MenuSource("u", "pdf", data=b"%PDF"))
    assert s.calls[0][1]["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_HIGH"
    # PDF mit lesbarem Text und normale Webseiten: wie bisher
    text_pdf = _pdf_with_text("Schweinebraten mit Knoedel und Salat 12,90 Euro " * 3)
    GeminiExtractor(api_key="k", model="m", session=s).extract(MenuSource("u", "pdf", data=text_pdf))
    GeminiExtractor(api_key="k", model="m", session=s).extract(MenuSource("u", "html", text="Pizza 9,90 €"))
    assert "mediaResolution" not in s.calls[1][1]["generationConfig"]
    assert "mediaResolution" not in s.calls[2][1]["generationConfig"]

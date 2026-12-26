from datetime import date

from guenstig_crawler.extract import QuotaExhausted
from guenstig_crawler.fetch import MenuSource, price_lines, trim_to_prices
from guenstig_crawler import refresh as rf

NOW = 1_800_000_000.0  # fester Zeitpunkt für die Tests


def iso(seconds_ago: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).isoformat()


def test_price_fingerprint_ignores_non_price_changes():
    a = MenuSource("u", "html", text="Heute ist Montag\nSchnitzel 9,90 €\nBesucher: 100")
    b = MenuSource("u", "html", text="Heute ist Dienstag\nSchnitzel   9,90 €\nBesucher: 101")
    c = MenuSource("u", "html", text="Heute ist Montag\nSchnitzel 10,90 €")
    assert a.price_fingerprint == b.price_fingerprint != c.price_fingerprint
    assert b.same_as(a.price_fingerprint) and not c.same_as(a.price_fingerprint)
    # alter Fingerabdruck (ganzer Text) wird noch verstanden
    assert a.same_as(a.fingerprint) and not b.same_as(a.fingerprint)
    assert not a.same_as(None)
    assert price_lines("x\nPizza 8,50") == ["Pizza 8,50"]


def test_split_euro_sign_is_noticed():
    """Gasthaus zur Alten Schule (Gröbenzell): "€" und Zahl stehen in eigenen Zeilen.
    Der Fingerabdruck war dadurch leer und Änderungen der Karte fielen nie auf."""
    menu = "€\n30\nWiener Schnitzel\nBratkartoffeln\n€\n30\n€\n12,5\nKinderschnitzel\n€\n12,5"
    assert price_lines(menu) == ["30", "30", "12,5", "12,5"]
    a = MenuSource("u", "html", text=menu)
    b = MenuSource("u", "html", text=menu.replace("30", "28"))
    empty = MenuSource("u", "html", text="ohne Preise").price_fingerprint
    assert not b.same_as(a.price_fingerprint) and not a.same_as(empty)
    assert price_lines("9\n€\nSuppe\n14\nEUR\nGulasch") == ["9", "14"]


def test_split_euro_sign_keeps_other_fingerprints():
    """Überwiegend normale Karten behalten ihren Fingerabdruck (sonst KI für alle)."""
    assert price_lines("Pizza 8,50 €\nPasta 9,50 €\n€\n9\nSuppe") == ["Pizza 8,50 €", "Pasta 9,50 €"]
    assert price_lines("8,50\n€\nPizza\n0\nWarenkorb\n2026") == ["8,50"]


def test_trim_keeps_split_prices():
    filler = [f"Text über unsere Geschichte Zeile {i} " * 3 for i in range(300)]
    out = trim_to_prices("\n".join(filler[:150] + ["Pizza 8,50 €"] + filler[150:] + ["€", "14", "Gulasch"]))
    assert "Gulasch" in out and "Pizza" in out and "Zeile 100 " not in out


def test_trim_keeps_prices_and_head():
    filler = [f"Text über unsere Geschichte Zeile {i} " * 3 for i in range(300)]
    lines = ["Wochenkarte KW 50"] + filler[:150] + ["Gulasch", "mit Knödel", "9,90 €"] + filler[150:]
    out = trim_to_prices("\n".join(lines))
    assert "Wochenkarte KW 50" in out and "Gulasch" in out and "9,90 €" in out
    assert len(out) < len("\n".join(lines)) / 3
    assert trim_to_prices("kurz 9,90") == "kurz 9,90"


def test_due_order_and_intervals():
    rows = [
        {"id": "leer-alt", "checked_at": iso(40 * 86400), "dishes": 0},
        {"id": "leer-neu", "checked_at": iso(5 * 86400), "dishes": 0},
        {"id": "gerichte", "checked_at": iso(3 * 86400), "dishes": 5},
        {"id": "gerichte-frisch", "checked_at": iso(3600), "dishes": 5},
        {"id": "angebot", "checked_at": iso(30 * 3600), "dishes": 5, "offers": 1},
        {"id": "abgelaufen", "checked_at": iso(3600), "dishes": 5, "offers": 1, "valid_to": "2026-12-01"},
        {"id": "nie", "checked_at": None, "dishes": 0},
    ]
    order = [r["id"] for r in rf.due_in_order(rows, now=NOW, today=date(2026, 12, 10))]
    assert order[0] == "abgelaufen"
    assert set(order) == {"abgelaufen", "gerichte", "angebot", "leer-alt", "nie"}
    assert order.index("gerichte") < order.index("leer-alt")


def test_merge_keeps_unchanged_sources():
    old = [{"name": "A", "source": "u1"}, {"name": "B", "source": "u2"}, {"name": "C", "source": "weg"}]
    out = rf.merge_dishes(old, {"u2": [{"name": "B2", "source": "u2"}]}, {"u1", "u2"})
    assert [d["name"] for d in out] == ["A", "B2"]


class FakeStore:
    def __init__(self, rows, old_dishes=None):
        self.rows, self.saved, self.old = rows, [], old_dishes or []

    def restaurants_for_refresh(self):
        return self.rows

    def dishes_of(self, rid):
        return [dict(d) for d in self.old]

    def save_restaurant(self, r, prints, dishes):
        self.saved.append((r["id"], prints, dishes))


class FakeExtractor:
    def __init__(self, quota=99):
        self.calls, self.quota = 0, quota

    def extract(self, source):
        if self.calls >= self.quota:
            raise QuotaExhausted("leer")
        self.calls += 1
        return [{"name": "Neues Schnitzel", "price": 11.5, "category": "Hauptgericht"}]


MENU = "Speisekarte\nSchnitzel 9,90 €\nGulasch 10,50 €\nPizza 8,00 €"


def row(i, website, prints, dishes=3):
    return {"id": i, "name": i, "lat": 0, "lng": 0, "address": "", "phone": "", "website": website,
            "hours": {}, "fingerprint": prints, "checked_at": None, "dishes": dishes}


def run(store, extractor, pages, **kw):
    import guenstig_crawler.refresh as mod
    orig = mod.collect_menu_sources
    mod.collect_menu_sources = lambda website, fetcher: [MenuSource(website, "html", text=pages[website])]
    try:
        return rf.run_refresh(store, extractor, workers=3, fetcher_factory=object, **kw)
    finally:
        mod.collect_menu_sources = orig


def test_refresh_uses_ai_only_for_changed_sites():
    same = MenuSource("https://a.de", "html", text=MENU).price_fingerprint
    store = FakeStore([
        row("a", "https://a.de", {"https://a.de": same}),
        row("b", "https://b.de", {"https://b.de": "p:alt"}),
        row("b2", "https://www.b.de/", {"https://b.de": "p:alt"}),  # Filiale, gleiche Webseite
        row("kette", "https://www.vinzenzmurr.de", {}),
    ], old_dishes=[{"name": "Alt", "price": 9.0, "category": "Hauptgericht", "source": "https://b.de"}])
    ex = FakeExtractor()
    stats = run(store, ex, {"https://a.de": MENU, "https://b.de": MENU, "https://www.b.de/": MENU})
    assert ex.calls == 1  # nur einmal für beide Filialen von b
    assert stats["unchanged"] == 1 and stats["updated"] == 2
    saved = {i: d for i, _, d in store.saved}
    assert saved["a"] is None  # unverändert: Gerichte bleiben
    assert [d["name"] for d in saved["b"]] == ["Neues Schnitzel"]
    assert "kette" not in saved


def test_refresh_continues_without_ai_when_quota_empty():
    same = MenuSource("https://a.de", "html", text=MENU).price_fingerprint
    store = FakeStore([row("x", "https://x.de", {}), row("a", "https://a.de", {"https://a.de": same})])
    stats = run(store, FakeExtractor(quota=0), {"https://a.de": MENU, "https://x.de": MENU})
    assert stats["skipped"] == 1 and stats["unchanged"] == 1
    assert [i for i, _, _ in store.saved] == ["a"]  # x bleibt fällig für morgen


def test_refresh_respects_ai_call_limit():
    store = FakeStore([row(c, f"https://{c}.de", {}) for c in "abc"])
    ex = FakeExtractor()
    stats = run(store, ex, {f"https://{c}.de": MENU for c in "abc"}, max_ai_calls=2)
    assert ex.calls == 2 and stats["skipped"] == 1


def test_store_restaurants_for_refresh():
    from guenstig_crawler.supabase_store import SupabaseStore

    class R:
        def __init__(self, data):
            self._d, self.status_code, self.text = data, 200, ""

        def json(self):
            return self._d

    class S:
        headers: dict = {}

        def get(self, url, params=None, **kw):
            if params.get("offset", "0") != "0":
                return R([])
            if url.endswith("/restaurants"):
                return R([{"id": "a", "website": "w"}, {"id": "b", "website": "w2"}])
            return R([{"restaurant_id": "a", "name": "A", "days": [], "valid_to": "2026-12-12"},
                      {"restaurant_id": "a", "days": [2], "valid_to": "2026-12-11"},
                      {"restaurant_id": "a", "name": "B", "days": []},
                      {"restaurant_id": "b", "name": "Cevapcici", "price": 10.9, "checked": "2026-12-12"},
                      {"restaurant_id": "b", "name": "cevapcici ", "price": 10.9, "checked": "2026-12-10"}])

    rows = SupabaseStore("https://x.supabase.co", "k", session=S()).restaurants_for_refresh()
    a, b = rows
    assert a["dishes"] == 3 and a["offers"] == 2 and a["valid_to"] == "2026-12-11"
    assert a["regular_prices"] == [0.0]
    assert b["dishes"] == 2 and b["valid_to"] is None and b["oldest_checked"] == "2026-12-10"
    assert b["duplicates"] and not a.get("duplicates") and "_seen" not in a
    assert rf.needs_rerun(b) and not rf.needs_rerun(a)


def test_old_selection_with_cheap_dishes_is_rerun():
    """Maya Coffee & More (Gröbenzell): 10 Gerichte aus der Erstbefüllung, drei
    davon unter 6 € (in der App ausgeblendet) -> Karte neu auswerten, auch wenn
    sich die Seite nicht geändert hat."""
    cheap = [5.5, 5.9, 5.9, 6.2, 6.5, 6.9, 7.5, 8.5, 8.5, 9.5]
    assert rf.needs_rerun({"regular_prices": cheap})
    assert not rf.needs_rerun({"regular_prices": [6.2] * 9 + [17.5]})  # alle bis 16 € schon da
    assert not rf.needs_rerun({"regular_prices": [5.5, 7.0]})  # Karte hat nur wenige Gerichte
    rows = [{"id": "frisch", "checked_at": iso(3600), "dishes": 10, "regular_prices": cheap},
            {"id": "gerichte", "checked_at": iso(3 * 86400), "dishes": 5}]
    assert [r["id"] for r in rf.due_in_order(rows, now=NOW, today=date(2026, 12, 10))] == ["frisch", "gerichte"]

    same = MenuSource("https://m.de", "html", text=MENU).price_fingerprint
    r = row("m", "https://m.de", {"https://m.de": same}, dishes=10)
    r["regular_prices"] = cheap
    store = FakeStore([r])
    ex = FakeExtractor()
    stats = run(store, ex, {"https://m.de": MENU})
    assert ex.calls == 1 and stats["updated"] == 1


def test_old_ten_dish_selection_is_rerun_once():
    """Bis 13.12.2026 nur die 10 günstigsten gespeichert: sind alle 10 bis 16 €,
    fehlen vermutlich weitere -> einmal neu auswerten, danach nicht mehr."""
    ten = [6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 9.5, 10.0, 11.0, 12.5]
    assert rf.needs_rerun({"regular_prices": ten, "oldest_checked": "2026-12-12"})
    assert rf.needs_rerun({"regular_prices": ten})
    # schon mit der neuen Regel gespeichert: nicht noch einmal
    assert not rf.needs_rerun({"regular_prices": ten, "oldest_checked": "2026-12-14"})
    assert not rf.needs_rerun({"regular_prices": ten * 2, "oldest_checked": "2026-12-20"})
    # weniger als 10: entscheidet sich erst an der Webseite (menu_is_longer)
    assert not rf.needs_rerun({"regular_prices": ten[:9], "oldest_checked": "2026-12-12"})
    # das teuerste über 16 €: alle bis 16 € sind schon gespeichert
    assert not rf.needs_rerun({"regular_prices": ten[:9] + [18.0], "oldest_checked": "2026-12-12"})
    stats = rf.selection_stats([{"id": "a", "website": "https://a.de", "dishes": 10,
                                 "regular_prices": ten, "oldest_checked": "2026-12-12"},
                                {"id": "b", "website": "https://b.de", "dishes": 2,
                                 "regular_prices": [5.0, 19.0]}])
    assert stats["alte_auswahl"] == 1 and stats["gerichte"] == 12
    assert stats["ueber_16"] == 1 and stats["unter_6"] == 1


def test_small_old_selection_is_reread_if_menu_is_longer():
    """Bayern Döner (Zirndorf): am 10.12.2026 nur 6 der 41 Gerichte gespeichert.
    Die Seite änderte sich nie, also blieb es dabei."""
    long_menu = "\n".join(f"Pizza {i}\n{7 + i % 6},00€" for i in range(20)) + "\nCola\n2,50€"
    short_menu = "\n".join(f"Pizza {i}\n8,00€" for i in range(6)) + "\nCola\n2,50€\nSteak\n24,00€"

    def go(menu, checked, dishes=6):
        same = MenuSource("https://b.de", "html", text=menu).price_fingerprint
        r = row("b", "https://b.de", {"https://b.de": same}, dishes=dishes)
        r["oldest_checked"] = checked
        ex = FakeExtractor()
        stats = run(FakeStore([r]), ex, {"https://b.de": menu})
        return ex.calls, stats

    calls, stats = go(long_menu, "2026-12-10")
    assert calls == 1 and stats["updated"] == 1 and stats["nachgelesen"] == 1
    assert go(long_menu, "2026-12-14")[0] == 0  # schon mit der neuen Regel gelesen: nur einmal
    assert go(short_menu, "2026-12-10")[0] == 0  # Karte hat wirklich nicht mehr
    assert rf.prices_in_window(MenuSource("u", "html", text="Menü 5,90 € / 9,90 €\n16,00 €\n16,50 €")) == 2


def test_small_old_selections_are_limited_per_run(monkeypatch):
    monkeypatch.setattr(rf, "SMALL_OLD_PER_RUN", 2)
    menu = "\n".join(f"Pizza {i}\n9,00€" for i in range(20))
    rows, pages = [], {}
    for i in range(4):
        url = f"https://b{i}.de"
        rows.append(row(f"b{i}", url, {url: MenuSource(url, "html", text=menu).price_fingerprint}, dishes=6))
        rows[-1]["oldest_checked"] = "2026-12-10"
        pages[url] = menu
    ex = FakeExtractor()
    stats = run(FakeStore(rows), ex, pages)
    assert ex.calls == 2 and stats["unchanged"] == 2


def test_prices_with_one_decimal_or_without_cents_are_recognised():
    from guenstig_crawler.fetch import has_prices
    maya = "Avocadobrot 9,5 €\nStrammer Max 9,5 €\nFlammkuchen 10,5 €"
    assert has_prices(maya)
    assert has_prices("Pizza 12 €\nPasta 11 EUR\nSalat € 8")
    assert has_prices("Schnitzel 12,-\nGulasch 11,-\nSuppe 5,-")
    assert not has_prices("Geöffnet 11:30 bis 22:00\nTel. 089 123456\nseit 1998")
    assert price_lines("Avocadobrot 9,5 €\nZutaten") == ["Avocadobrot 9,5 €"]


def test_saved_dishes_all_have_same_keys():
    """Supabase lehnt eine Sammel-Einfügung ab, wenn die Zeilen verschiedene Felder haben
    (Fehler PGRST102 beim ersten Auffrischen am 11.12.2026)."""
    from guenstig_crawler.supabase_store import SupabaseStore

    posted = []

    class R:
        status_code, text = 201, ""

        def json(self):
            return []

    class S:
        headers: dict = {}

        def post(self, url, json=None, **kw):
            posted.append((url, json))
            return R()

        def delete(self, url, **kw):
            return R()

    st = SupabaseStore("https://x.supabase.co", "k", session=S())
    r = {"id": "a", "name": "N", "lat": 0, "lng": 0, "address": "", "phone": "", "website": "w", "hours": {}}
    st.save_restaurant(r, {}, [{"name": "Alt", "price": 9, "name_en": "Old"}, {"name": "Neu", "price": 10}])
    rows = [j for u, j in posted if u.endswith("/dishes")][0]
    assert len({tuple(sorted(x)) for x in rows}) == 1
    assert rows[0]["name_en"] == "Old" and rows[1]["name_en"] is None


def test_paid_refresh_stops_when_ai_empty():
    store = FakeStore([row(c, f"https://{c}.de", {}) for c in "abcdef"])
    stats = run(store, FakeExtractor(quota=0), {f"https://{c}.de": MENU for c in "abcdef"},
                stop_without_ai=True)
    assert stats["skipped"] == 1  # nach dem ersten "Guthaben leer" ist Schluss


def test_reset_empty_ones_go_first_but_capped(monkeypatch):
    """Ming House (Gröbenzell): nach der PDF-Verbesserung zurückgesetzt, soll
    nicht wochenlang hinter Lokalen mit Gerichten warten."""
    monkeypatch.setattr(rf, "PROMOTE_RESET_EMPTY", 1)
    rows = [{"id": "gerichte", "checked_at": iso(3 * 86400), "dishes": 5},
            {"id": "ming", "checked_at": None, "dishes": 0},
            {"id": "ming2", "checked_at": None, "dishes": 0}]
    assert [r["id"] for r in rf.due_in_order(rows, now=NOW, today=date(2026, 12, 10))] == ["ming", "gerichte", "ming2"]


def test_reread_by_name_replaces_all_dishes_even_if_unchanged():
    import guenstig_crawler.refresh as mod
    same = MenuSource("https://stadl.de", "html", text=MENU).price_fingerprint
    store = FakeStore([row("Stadl", "https://stadl.de", {"https://stadl.de": same}),
                       row("Anderes", "https://x.de", {}), row("Pschorrstadl", "https://p.de", {})],
                      old_dishes=[{"name": "Classic-Pizzen", "price": 7.9, "category": "Mittagstisch",
                                   "source": "https://stadl.de"}])
    ex = FakeExtractor()
    orig = mod.collect_menu_sources
    mod.collect_menu_sources = lambda website, fetcher: [MenuSource(website, "html", text=MENU)]
    try:
        stats = rf.reread_by_name(store, ex, "stadl", fetcher_factory=object)
    finally:
        mod.collect_menu_sources = orig
    assert ex.calls == 1 and stats["updated"] == 1
    assert [(i, [d["name"] for d in ds]) for i, _, ds in store.saved] == [("Stadl", ["Neues Schnitzel"])]


def test_paid_rerun_only_touches_old_selection():
    """Bezahlter Nachlese-Lauf: nur Lokale mit alter 10er-Auswahl, sonst nichts."""
    ten = [6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 9.5, 10.0, 11.0, 12.5]
    old = row("alt", "https://alt.de", {}, dishes=10)
    old["regular_prices"], old["oldest_checked"] = ten, "2026-12-12"
    other = row("faellig", "https://faellig.de", {}, dishes=5)
    other["checked_at"] = None
    store = FakeStore([old, other])
    ex = FakeExtractor()
    stats = run(store, ex, {"https://alt.de": MENU, "https://faellig.de": MENU}, only_rerun=True)
    assert ex.calls == 1 and stats["updated"] == 1


def test_reread_by_name_keeps_all_dishes_6_to_16():
    """Neu einlesen speichert alle Gerichte von 6 bis 16 €, nicht nur 10 (Fall Ming House, 14.12.2026)."""
    import guenstig_crawler.refresh as mod

    class Many(FakeExtractor):
        def extract(self, source):
            self.calls += 1
            return [{"name": f"Gericht {i}", "price": 6.5 + i * 0.5, "category": "Hauptgericht"}
                    for i in range(15)]

    store = FakeStore([row("Ming House", "https://ming.de", {})])
    orig = mod.collect_menu_sources
    mod.collect_menu_sources = lambda website, fetcher: [MenuSource(website, "html", text=MENU)]
    try:
        rf.reread_by_name(store, Many(), "ming house", fetcher_factory=object)
    finally:
        mod.collect_menu_sources = orig
    assert len(store.saved[0][2]) == 15


def test_only_scans_rereads_unchanged_scanned_pdfs():
    """Einmal-Lauf nach PR #13: eingescannte PDF-Karten erneut (hohe Auflösung) lesen,
    auch wenn sie sich nicht geändert haben und das Lokal noch nicht fällig ist."""
    import guenstig_crawler.refresh as mod
    from test_pdf_text import _pdf_with_text

    scan = MenuSource("https://scan.de/Speisenkarte.pdf", "pdf", data=b"%PDF-1.4 nur ein Bild")
    text_pdf = MenuSource("https://text.de/karte.pdf", "pdf",
                          data=_pdf_with_text("Schweinebraten mit Knoedel und Salat 12,90 Euro " * 3))
    fresh = iso(0)
    rows = [row("scan", "https://scan.de", {scan.url: scan.price_fingerprint}),
            row("text", "https://text.de", {text_pdf.url: text_pdf.price_fingerprint}),
            row("html", "https://html.de", {"https://html.de": "p:x"})]
    for r in rows:
        r["checked_at"] = fresh  # nicht fällig
    sources = {"https://scan.de": [scan], "https://text.de": [text_pdf]}
    store = FakeStore(rows)
    ex = FakeExtractor()
    orig = mod.collect_menu_sources
    asked = []
    mod.collect_menu_sources = lambda website, fetcher: asked.append(website) or sources[website]
    try:
        stats = rf.run_refresh(store, ex, workers=2, fetcher_factory=object, only_scans=True)
    finally:
        mod.collect_menu_sources = orig
    assert sorted(asked) == ["https://scan.de", "https://text.de"]  # nur Lokale mit PDF
    assert ex.calls == 1 and stats["updated"] == 1 and stats["ohne_scan"] == 1
    saved = {i: d for i, _, d in store.saved}
    assert [d["name"] for d in saved["scan"]] == ["Neues Schnitzel"] and "text" not in saved
    # ohne den Schalter: nichts fällig, nichts gelesen
    store2 = FakeStore([dict(r) for r in rows])
    assert rf.run_refresh(store2, FakeExtractor(), workers=2, fetcher_factory=object)["checked"] == 0


def test_has_pdf_source():
    assert rf.has_pdf_source({"fingerprint": {"https://x.de/a/Karte.PDF?v=2": "p:1"}})
    assert not rf.has_pdf_source({"fingerprint": {"https://x.de/": "p:1"}})
    assert not rf.has_pdf_source({"fingerprint": None})


def test_only_scans_leaves_other_changes_for_daily_run():
    """Geänderte normale Seite neben einem Scan: nicht bezahlt auswerten, alter
    Fingerabdruck bleibt, damit der tägliche Lauf sie als geändert erkennt."""
    import guenstig_crawler.refresh as mod
    scan = MenuSource("https://s.de/scan.pdf", "pdf", data=b"%PDF bild")
    page = MenuSource("https://s.de/", "html", text=MENU)
    new_pdf = MenuSource("https://s.de/neu.pdf", "pdf", data=b"%PDF neu")  # auch Scan
    store = FakeStore([row("s", "https://s.de", {scan.url: "p:altscan", page.url: "p:altseite"})])
    ex = FakeExtractor()
    orig = mod.collect_menu_sources
    mod.collect_menu_sources = lambda website, fetcher: [page, scan, new_pdf]
    try:
        rf.run_refresh(store, ex, workers=1, fetcher_factory=object, only_scans=True)
    finally:
        mod.collect_menu_sources = orig
    assert ex.calls == 2  # nur die beiden Scans
    _, prints, _ = store.saved[0]
    assert prints == {page.url: "p:altseite", scan.url: scan.price_fingerprint,
                      new_pdf.url: new_pdf.price_fingerprint}


def test_only_scans_never_loses_dishes():
    import guenstig_crawler.refresh as mod
    scan = MenuSource("https://s.de/scan.pdf", "pdf", data=b"%PDF bild")
    old = [{"name": f"G{i}", "price": 9.0 + i, "category": "Hauptgericht", "source": scan.url} for i in range(3)]
    store = FakeStore([row("s", "https://s.de", {scan.url: "p:alt"})], old_dishes=old)

    class Empty(FakeExtractor):
        def extract(self, source):
            self.calls += 1
            return []
    orig = mod.collect_menu_sources
    mod.collect_menu_sources = lambda website, fetcher: [scan]
    try:
        stats = rf.run_refresh(store, Empty(), workers=1, fetcher_factory=object, only_scans=True)
    finally:
        mod.collect_menu_sources = orig
    assert store.saved == [] and stats["skipped"] == 1

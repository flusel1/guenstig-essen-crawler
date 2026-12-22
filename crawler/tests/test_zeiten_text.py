from guenstig_crawler.website_hours import hours_snippet
from guenstig_crawler.zeiten_text import check_hours, run, text_print
from test_zeiten_vergleich import OSM, WEB, Fetcher, _lokal, _refresh, html

TEXT = "Öffnungszeiten\nDienstag bis Samstag\n9:00 - 22:00 Uhr\nMontag Ruhetag"


class Seiten(Fetcher):
    pages = {**Fetcher.pages,
             "https://di-sa.example/": "".join(f"<p>{z}</p>" for z in TEXT.splitlines()),
             "https://saison.example/": "<p>Öffnungszeiten Sommer</p><p>Montag 9:00 - 22:00 Uhr</p>"}


class KI:
    cost_usd = 0.0

    def __init__(self, antwort=WEB):
        self.antwort, self.fragen = antwort, 0

    def extract_hours(self, snippet):
        self.fragen += 1
        self.cost_usd += 1.0
        return self.antwort


class Store:
    def __init__(self, rows, spalte=True):
        self.rows, self.spalte, self.zeiten = rows, spalte, []

    def has_text_column(self):
        return self.spalte

    def restaurants_with_osm_hours(self):
        return self.rows

    def save_text_hours(self, rid, hours, text):
        self.zeiten.append((rid, hours, text))


def lokal(i, site, text=None, web=None):
    return {**_lokal(i, site, web=web), "web_hours_text": text}


def lesen(rows, ki=None, **kw):
    store, ki = Store(rows, kw.pop("spalte", True)), ki or KI()
    stats = run(store, ki, workers=1, fetcher_factory=Seiten, **kw)
    return store, ki, stats


def test_check_hours():
    assert check_hours(WEB, TEXT) == WEB
    assert check_hours(WEB, "Di-Sa ab 9:00 Uhr") == {}  # Ende erfunden
    abend = {"5": [["17:00", "00:00"]], "6": [["17:00", "00:00"]]}
    assert check_hours(abend, "Fr, Sa 17 - 24 Uhr") == abend
    assert check_hours(abend, "Fr, Sa 5 pm bis Mitternacht") == abend


def test_text_print_achtet_nur_auf_zeiten():
    assert text_print(TEXT) == text_print("Willkommen, mit Freude\n" + TEXT)
    assert text_print(TEXT) != text_print(TEXT.replace("22:00", "21:00"))
    assert text_print(TEXT) != text_print(TEXT.replace("Montag", "Sonntag"))


def test_probe_speichert_nichts(capsys):
    store, ki, stats = lesen([lokal("a", "https://di-sa.example/")], probe=5, spalte=False)
    assert store.zeiten == [] and ki.fragen == 1 and stats["anderer_tag"] == 1
    assert "Dienstag bis Samstag" in capsys.readouterr().err


def test_lesen_speichert_und_ueberspringt():
    store, ki, stats = lesen([
        lokal("neu", "https://di-sa.example/"), lokal("schema", "https://maya.example/"),
        lokal("leer", "https://leer.example/"), lokal("saison", "https://saison.example/"),
        lokal("schon", "https://di-sa.example/?2", text="abc")])
    text = text_print(hours_snippet(Seiten.pages["https://di-sa.example/"]))
    assert ki.fragen == 1  # nur "neu" braucht die KI
    assert sorted(store.zeiten)[0] == ("neu", WEB, text)
    assert [(z[0], z[1]) for z in store.zeiten] == [("neu", WEB), ("saison", None)]


def test_ohne_spalte_keine_kosten():
    store, ki, _ = lesen([lokal("a", "https://di-sa.example/")], spalte=False)
    assert ki.fragen == 0 and store.zeiten == []


def test_kostendeckel():
    Seiten.pages.update({f"https://k{i}.example/": Seiten.pages["https://di-sa.example/"] for i in range(5)})
    _, ki, _ = lesen([lokal(str(i), f"https://k{i}.example/") for i in range(5)], max_usd=2.0)
    assert ki.fragen == 2


def test_nur_geaenderte():
    store, ki, _ = lesen([lokal("a", "https://di-sa.example/", text="neu", web=OSM),
                          lokal("b", "https://leer.example/", text="neu", web=OSM),
                          lokal("c", "https://maya.example/")], only_changed=True)
    assert ki.fragen == 1
    assert [z[:2] for z in store.zeiten] == [("a", WEB), ("b", None)]


def test_refresh_behaelt_gelesene_zeiten(monkeypatch):
    import test_zeiten_vergleich as tv
    monkeypatch.setattr(tv, "Fetcher", Seiten)
    monkeypatch.setitem(Seiten.pages, "https://jetzt-schema.example/", html(range(2, 7)))
    alt = text_print(hours_snippet(Seiten.pages["https://di-sa.example/"]))
    rufe = []
    monkeypatch.setattr(tv, "EXTRA_METHODEN", {
        "save_text_hours": lambda self, *a: rufe.append(a),
        "mark_text_hours_changed": lambda self, rid: rufe.append((rid, "neu"))})
    assert _refresh(monkeypatch, [lokal("a", "https://di-sa.example/", text=alt, web=WEB)]).zeiten == []
    assert rufe == []  # Text unverändert: nichts tun, vor allem nicht löschen
    _refresh(monkeypatch, [lokal("a", "https://di-sa.example/", text="anders", web=WEB)])
    _refresh(monkeypatch, [lokal("b", "https://di-sa.example/", text="neu", web=WEB)])  # schon vorgemerkt
    _refresh(monkeypatch, [lokal("c", "https://jetzt-schema.example/", text=alt, web=OSM)])
    assert rufe == [("a", "neu"), ("c", WEB, None)]


def test_liefer_und_mittagszeiten_sind_unklar():
    from guenstig_crawler.zeiten_text import is_unclear
    assert is_unclear("Mittags-Angebot\nnur lieferbar von Montag-Freitag von 11:00 Uhr bis 15:00 Uhr")
    assert is_unclear("Liefer\nzeiten\nMontag\n11:30 - 14:30")
    assert is_unclear("Warme Küche\nMontag – Freitag\n16:30 – 22:00")
    assert not is_unclear("Mittagstisch 11:30 – 15:00\nÖffnungszeiten\nMontag 11:30 – 24:00 Uhr")
    assert not is_unclear("Mo - So\n18:00 - 23:00 Uhr")


def test_zu_grosse_abweichung_bleibt_bei_osm():
    from guenstig_crawler.zeiten_text import clean_up, too_different
    alle = {str(d): [["09:00", "22:00"]] for d in range(1, 8)}
    nur_we = {"6": alle["6"], "7": alle["7"]}
    assert too_different(alle, nur_we)
    assert too_different(alle, {d: [["11:30", "14:30"]] for d in alle})  # nur mittags gelesen
    assert not too_different(OSM, WEB)  # Maya: ein Tag getauscht
    assert not too_different(WEB, alle)  # mehr offen als bisher
    store, ki, _ = lesen([{**lokal("a", "https://di-sa.example/"), "hours": alle}], KI(nur_we))
    assert store.zeiten[0][1] == {}
    store = Store([{**lokal("falsch", "x", text="abc", web=nur_we), "hours": alle},
                   lokal("gut", "x", text="abc", web=WEB), lokal("schema", "x", web=nur_we)])
    assert clean_up(store) == 1 and store.zeiten == [("falsch", None, "abc")]

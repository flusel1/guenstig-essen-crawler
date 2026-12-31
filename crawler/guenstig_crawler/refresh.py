"""Tägliches Auffrischen aller gespeicherten Lokale (kostenlos).

Webseiten abzurufen kostet nichts, nur die KI ist knapp. Deshalb:
1. Viele Webseiten gleichzeitig abrufen (mehrere "Abrufer", jeder höflich
   mit Pause und robots.txt).
2. Mit dem letzten Stand vergleichen (Fingerabdruck der Preiszeilen, dazu
   ob die gespeicherten Gerichte noch auf der Seite stehen).
   Unverändert: nur "geprüft am" aktualisieren, keine KI.
3. Nur geänderte Seiten an die KI schicken, Gerichte der übrigen Seiten bleiben.
4. Wichtiges zuerst: abgelaufene Wochen-/Mittagskarten, dann Lokale mit
   Angeboten, dann übrige Lokale mit Gerichten; Lokale ohne Preise selten.
"""
from __future__ import annotations

import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone

from .extract import ALL_DISHES_SINCE, MAX_PRICE, MIN_PRICE, OLD_LIMIT, QuotaExhausted, is_scanned_pdf, keep_cheapest, source_text
from .fetch import PRICE_RE, PoliteFetcher, collect_menu_sources, has_prices, price_lines, site_key
from .filialen import Branches, Part, parts_of
from .gerichte import kept_print, menu_switched, print_with_mark, read_too_little
from .osm import CHAINS, EXTRA_WEBSITES, is_paused
from .telefon import Areas, read_phone
from .website_hours import read_hours
from .zeiten_text import NEW_TEXT, text_print

DAY = 86400
# Wie oft prüfen (Tage)
EVERY_OFFERS = 1  # Lokale mit Mittagstisch/Angebotstagen/Wochenkarte
EVERY_DISHES = 2  # übrige Lokale mit Gerichten
PROMOTE_RESET_EMPTY = 40  # so viele zurückgesetzte Leere je Lauf vorziehen
EVERY_EMPTY = 30  # Lokale, bei denen keine Preise gefunden wurden
SLACK = 3 * 3600  # Läufe starten nicht sekundengenau
SMALL_OLD_PER_RUN = 100  # so viele kleine alte Auswahlen je Lauf neu lesen (schont das Gratis-Kontingent)
SMALL_OLD_MARGIN = 3  # so viele Preise mehr als gespeicherte Gerichte müssen auf der Seite stehen


def needs_rerun(r: dict, max_per_restaurant: int = 0) -> bool:
    """Gespeicherte Gerichte sind eine alte Auswahl, die Karte neu auswerten."""
    if r.get("duplicates"):
        # Gericht doppelt gespeichert (gleiche Seite unter zwei Adressen, z. B.
        # "/" und "/index.html"): neu auswerten, dann auch mit Portionshinweis
        # wie "(kleine Portion)" (Fall Ratsstuben Dalmacija-Grill, 11.12.2026).
        return True
    return old_selection(r)


def old_selection(r: dict) -> bool:
    """Bis 13.12.2026 wurden nur die 10 günstigsten Hauptgerichte gespeichert.
    Sind es "volle" 10 und liegen sie alle bis 16 €, gibt es auf der Karte
    vermutlich weitere Gerichte bis 16 €, die damals verworfen wurden. Dasselbe
    gilt, wenn einige unter 6 € liegen (Erstbefüllung vor der 6-€-Grenze, z. B.
    Maya Coffee & More). Nach dem Neu-Auswerten tragen die Gerichte ein neues
    Prüfdatum, dann nicht noch einmal."""
    prices = r.get("regular_prices") or []
    if len(prices) < OLD_LIMIT:
        return False
    oldest = r.get("oldest_checked")
    if oldest and oldest >= ALL_DISHES_SINCE:
        return False
    return max(prices) <= MAX_PRICE or any(p < MIN_PRICE for p in prices)


def small_old_selection(r: dict) -> bool:
    """Vor dem 14.12.2026 gespeichert, aber weniger als 10 Gerichte. Die KI sollte
    damals nur die günstigsten nennen und gab manchmal noch weniger zurück. Die
    Karte kann also trotzdem länger sein (Bayern Döner Zirndorf, 26.12.2026:
    6 Gerichte gespeichert, 41 auf der Karte)."""
    oldest = r.get("oldest_checked")
    return bool(r.get("dishes")) and r["dishes"] < OLD_LIMIT and bool(oldest) and oldest < ALL_DISHES_SINCE


def prices_in_window(source) -> int:
    """Wie viele Preise von 6 bis 16 € stehen auf dieser Seite oder in dieser PDF? (ohne KI)"""
    count = 0
    for line in price_lines(source_text(source)):
        for hit in PRICE_RE.findall(line) or [line]:
            number = re.search(r"\d+(?:[.,]\d{1,2})?", hit)
            count += bool(number) and MIN_PRICE <= float(number.group().replace(",", ".")) <= MAX_PRICE
    return count


def menu_is_longer(r: dict, sources: list) -> bool:
    """Kleine alte Auswahl, obwohl auf einer Seite deutlich mehr passende Preise stehen."""
    return small_old_selection(r) and any(
        prices_in_window(s) >= r["dishes"] + SMALL_OLD_MARGIN for s in sources if s.kind != "images")


def interval_days(r: dict) -> int:
    if r.get("offers"):
        return EVERY_OFFERS
    if r.get("dishes"):
        return EVERY_DISHES
    return EVERY_EMPTY


def _age(r: dict, now: float) -> float:
    c = r.get("checked_at")
    if not c:
        return 10_000 * DAY
    return now - datetime.fromisoformat(c).timestamp()


def due_in_order(rows: list[dict], now: float | None = None, today: date | None = None) -> list[dict]:
    """Fällige Lokale, das Dringendste zuerst."""
    now = now if now is not None else time.time()
    today_s = (today or date.today()).isoformat()
    due = []
    promoted = 0
    for r in rows:
        age = _age(r, now)
        expired = bool(r.get("valid_to")) and r["valid_to"] < today_s
        rerun = needs_rerun(r)
        if expired or rerun or age >= interval_days(r) * DAY - SLACK:
            # 0 = abgelaufene Karte, 1 = alte Auswahl neu auswerten, 2 = mit Gerichten, 3 = ohne;
            # innerhalb: am längsten überfällig zuerst
            group = 0 if expired else (1 if rerun else (2 if r.get("dishes") else 3))
            if group == 3 and not r.get("checked_at") and promoted < PROMOTE_RESET_EMPTY:
                # zum Neu-Auswerten zurückgesetzt (leere_neu_pruefen), z. B. nach
                # einer Crawler-Verbesserung: ein paar davon gleich mit drannehmen,
                # sonst warten sie hinter tausenden Lokalen mit Gerichten
                group, promoted = 1, promoted + 1
            due.append((group, -age / (interval_days(r) * DAY), r))
    due.sort(key=lambda x: (x[0], x[1]))
    return [r for _, _, r in due]


def selection_stats(rows: list[dict]) -> dict:
    """Zahlen zur Umstellung "alle Gerichte 6 bis 16 €" (kostenlos, ohne KI)."""
    with_dishes = [r for r in rows if r.get("dishes")]
    old = [r for r in rows if old_selection(r)]
    above = sum(sum(1 for p in r.get("regular_prices") or [] if p > MAX_PRICE) for r in rows)
    below = sum(sum(1 for p in r.get("regular_prices") or [] if p < MIN_PRICE) for r in rows)
    return {"lokale": len(rows), "mit_gerichten": len(with_dishes),
            "gerichte": sum(r.get("dishes") or 0 for r in rows),
            "alte_auswahl": len(old), "webseiten_alte_auswahl": len(group_by_site(old)),
            "kleine_alte_auswahl": sum(small_old_selection(r) for r in rows),
            "ueber_16": above, "unter_6": below}


def is_chain_site(website: str) -> bool:
    key = site_key(website or "")
    return any(key.startswith(site_key(c["website"])) for c in CHAINS.values())


def group_by_site(rows: list[dict]) -> list[list[dict]]:
    """Filialen mit derselben Webseite nur einmal abrufen und auswerten."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(site_key(r["website"]) or r["id"], []).append(r)
    return list(groups.values())


def merge_dishes(old: list[dict], new_by_source: dict[str, list[dict]], urls: set[str]) -> list[dict]:
    """Gerichte unveränderter Seiten behalten, geänderte Seiten ersetzen,
    Gerichte von Seiten, die es nicht mehr gibt, verwerfen."""
    kept = [d for d in old if d.get("source") in urls and d.get("source") not in new_by_source]
    for dishes in new_by_source.values():
        kept.extend(dishes)
    return kept


def run_refresh(store, extractor, *, workers: int = 12, max_minutes: float = 30,
                max_ai_calls: int = 200, max_per_restaurant: int = 0,
                fetcher_factory=PoliteFetcher, stop_without_ai: bool = False,
                only_rerun: bool = False, keep=None, only_scans: bool = False,
                only_photos: bool = False) -> dict:
    """stop_without_ai: Lauf beenden, sobald keine KI mehr verfügbar ist
    (bezahlter Lauf: Guthaben/Deckel erreicht, ohne KI bringt er nichts mehr).
    only_rerun: nur Lokale mit alter Auswahl neu auswerten (bezahlter Nachlese-Lauf).
    only_scans: alle Lokale mit PDF-Karte abrufen (auch nicht fällige) und eingescannte
    PDFs neu auswerten, auch wenn sie sich nicht geändert haben (einmalig nach PR #13).
    only_photos: schon geprüfte Lokale ohne Gerichte abrufen und nur Speisekarten,
    die als Fotos auf der Seite stehen, auswerten (einmaliger Nachhol-Lauf)."""
    start = time.monotonic()
    rows = [r for r in store.restaurants_for_refresh()
            if not is_chain_site(r["website"]) and not is_paused(r["id"])]
    todo = due_in_order(rows)
    if only_rerun:
        todo = [r for r in todo if needs_rerun(r, max_per_restaurant)]
    if only_scans:
        todo = [r for r in rows if has_pdf_source(r)]
    if only_photos:
        todo = without_dishes(rows)
    if keep is not None:  # z. B. nur neue Overture-Lokale in bestimmten Regionen
        todo = [r for r in todo if keep(r)]
    groups = group_by_site(todo)
    print(f"Auffrischen: {len(rows)} Lokale mit Webseite, {len(todo)} fällig "
          f"({len(groups)} Webseiten), {workers} Abrufer, höchstens {max_minutes:.0f} Minuten; "
          f"{sum(needs_rerun(r, max_per_restaurant) for r in rows)} mit alter Auswahl "
          f"(nur 10 Gerichte oder welche unter 6 €)",
          file=sys.stderr)
    stats = {"checked": 0, "unchanged": 0, "updated": 0, "ai_calls": 0, "skipped": 0, "offline": 0}
    stop = threading.Event()
    local = threading.local()
    phone_lock = threading.Lock()
    areas = Areas(rows)
    ai_left = [max_ai_calls]
    # Filialen mit gemeinsamer Webseite: Zeiten lassen sich keinem Lokal zuordnen
    single = {g[0]["id"] for g in group_by_site(rows) if len(g) == 1}
    # Ketten: jede Filiale mit ihrer eigenen Karte (nicht in den bezahlten Einmal-Läufen)
    branches = None if only_scans or only_photos else Branches(rows)

    def fetch(group: list[dict]):
        if stop.is_set():
            return None, None, ""
        if not hasattr(local, "fetcher"):
            local.fetcher = fetcher_factory()
        try:
            parts = parts_of(group, branches, local.fetcher, collect_menu_sources)
        except Exception as e:  # noqa: BLE001 – eine Webseite darf den Lauf nicht stoppen
            print(f"  {group[0]['name']}: Abruf fehlgeschlagen {e}", file=sys.stderr)
            return [Part(group, [])], None, ""
        hours, snippet = None, ""
        sources = parts[0].sources
        page = parts[0].home or (sources and sources[0].html
                                 and (sources[0].html, sources[0].final_url or sources[0].url))
        if group[0]["id"] in single and page:
            try:
                hours, snippet = read_hours(*page, local.fetcher)
            except Exception as e:  # noqa: BLE001 – ohne Zeiten weiter, die Karte zählt
                print(f"  {group[0]['name']}: Öffnungszeiten nicht lesbar {e}", file=sys.stderr)
        r = group[0]
        if page and len(group) == 1 and not (r.get("phone") or "").strip() and branches and not branches.view(r):
            # Nur wenn die Webseite einem einzigen Lokal gehört, sonst wäre es
            # vielleicht die Nummer einer anderen Filiale. Gespeichert wird sie
            # zusammen mit der Karte (_save).
            try:
                phone = read_phone(*page, local.fetcher)
                r["phone"] = phone if areas.fits(phone, r) else ""
            except Exception as e:  # noqa: BLE001
                print(f"  {r['name']}: Telefonnummer nicht lesbar {e}", file=sys.stderr)
            if r.get("phone"):
                with phone_lock:
                    stats["telefon"] = stats.get("telefon", 0) + 1
        return parts, hours, snippet

    def out_of_time() -> bool:
        return time.monotonic() - start > max_minutes * 60

    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = [pool.submit(fetch, g) for g in groups]
        for fut in as_completed(futures):
            if out_of_time():
                print("Zeitlimit erreicht, Rest beim nächsten Lauf", file=sys.stderr)
                stop.set()
                break
            parts, hours, snippet = fut.result()
            if parts is None:
                continue
            if parts[0].sources:
                update_web_hours(store, parts[0].group[0], hours, stats, snippet)
            for part in parts:
                if not part.sources:  # Webseite gerade nicht erreichbar: Gerichte behalten, später erneut
                    stats["offline"] += len(part.group)
                    continue
                _handle(part.group, part.sources, store, extractor, stats, ai_left, max_per_restaurant,
                        force_scans=only_scans, only_photos=only_photos, stale=part.stale, own=part.own)
                for s in part.sources:
                    s.images = []  # Speicher freigeben, sonst sammeln sich im Lauf mehrere GB Fotos an
            if stop_without_ai and ai_left[0] <= 0:
                print("Keine KI mehr verfügbar, bezahlter Lauf endet", file=sys.stderr)
                stop.set()
                break
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)
    minutes = (time.monotonic() - start) / 60
    print(f"Fertig in {minutes:.0f} Min.: {stats['checked']} Lokale geprüft, davon "
          f"{stats['unchanged']} unverändert und {stats['updated']} neu ausgewertet "
          f"({stats['ai_calls']} KI-Aufrufe); {stats['skipped']} geändert, aber KI-Kontingent leer; "
          f"{stats['offline']} Webseiten nicht erreichbar; "
          f"{stats.get('gewechselt', 0)} mit gleichen Preisen, aber anderen Gerichten; "
          f"{stats.get('nachgelesen', 0)} mit zu kurzer alter Auswahl; "
          f"{stats.get('filialen', 0)} mit Karte der eigenen Filiale statt einer fremden; "
          f"{stats.get('leer_abwarten', 0)} plötzlich ohne Gerichte (alte bleiben bis zum nächsten Lauf); "
          f"{stats.get('zeiten', 0)} mit neuen Öffnungszeiten von der Webseite; "
          f"{stats.get('telefon', 0)} mit neuer Telefonnummer von der Webseite"
          + (f"; {stats.get('ohne_scan', 0)} ohne eingescannte Karte" if only_scans else "")
          + (f"; {stats.get('ohne_fotos', 0)} ohne Foto-Karte" if only_photos else ""), file=sys.stderr)
    return stats


def without_dishes(rows: list[dict]) -> list[dict]:
    """Schon geprüfte Lokale, bei denen keine Gerichte gefunden wurden."""
    return [r for r in rows if r.get("checked_at") and not r.get("dishes")]


def count_photo_menus(store, sample: int = 1500, workers: int = 32, max_minutes: float = 60,
                      fetcher_factory=PoliteFetcher, seed: int = 1) -> dict:
    """Bei wie vielen Lokalen ohne Gerichte steht die Karte (vermutlich) nur als
    Foto auf der Webseite? Ruft eine Zufallsauswahl ab und rechnet hoch.
    Keine KI, speichert nichts."""
    import random
    groups = group_by_site([r for r in without_dishes(store.restaurants_for_refresh())
                            if not is_chain_site(r["website"])])
    picked = random.Random(seed).sample(groups, min(sample, len(groups)))
    local = threading.local()
    start = time.monotonic()

    def look(group):
        if time.monotonic() - start > max_minutes * 60:
            return group, None
        if not hasattr(local, "fetcher"):
            local.fetcher = fetcher_factory()
        try:
            return group, collect_menu_sources(group[0]["website"], local.fetcher)
        except Exception:  # noqa: BLE001 – eine Webseite darf die Zählung nicht stoppen
            return group, []

    out = {"webseiten": len(groups), "stichprobe": 0, "erreichbar": 0, "mit_fotos": 0, "fotos": 0, "ki_anfragen": 0}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for group, sources in pool.map(look, picked):
            if sources is None:
                continue
            out["stichprobe"] += 1
            out["erreichbar"] += bool(sources)
            for s in sources:
                if s.kind == "images":
                    out["mit_fotos"] += 1
                    out["fotos"] += len(s.images)
                    out["ki_anfragen"] += s.ai_requests
                    print(f"  FOTO {group[0]['name']} | {s.url} | {len(s.images)} Bilder", file=sys.stderr)
    factor = len(groups) / max(1, out["stichprobe"])
    out["hochgerechnet_webseiten"] = round(out["mit_fotos"] * factor)
    out["hochgerechnet_ki_anfragen"] = round(out["ki_anfragen"] * factor)
    print(f"FOTO-ZAEHLUNG {out}", file=sys.stderr)
    return out


def update_web_hours(store, r: dict, hours: dict | None, stats: dict, snippet: str = "") -> None:
    """Maschinenlesbare Zeiten der Webseite (schema.org) in web_hours ablegen. Die
    App nimmt sie vor den OSM-Zeiten (nearby), die oft veraltet sind (Maya
    Gröbenzell, 22.12.2026). Die OSM-Zeiten bleiben unverändert in hours.

    Verschwinden sie von der Webseite, gelten wieder die OSM-Zeiten. Ohne
    OSM-Zeiten bleibt web_hours stehen (kann von der KI gelesen sein).

    Hat die KI die Zeiten aus dem Text gelesen (web_hours_text gesetzt), bleiben
    sie gültig. Ändert sich der Text, liest ihn der tägliche Nachtrag neu."""
    text = r.get("web_hours_text")
    if (EXTRA_WEBSITES.get(r["id"]) or {}).get("opening_hours"):
        hours, text = {}, None  # von Hand geprüfte Zeiten (stehen in hours) gewinnen
    if text and hours is not None:
        try:
            if hours:  # jetzt maschinenlesbar: braucht keine KI mehr
                store.save_text_hours(r["id"], hours, None)
                stats["zeiten"] = stats.get("zeiten", 0) + 1
            elif text != NEW_TEXT and text_print(snippet) != text:
                store.mark_text_hours_changed(r["id"])
        except Exception as e:  # noqa: BLE001
            print(f"    Öffnungszeiten {r['name']} nicht gespeichert: {e}", file=sys.stderr)
        return
    if hours is None or hours == (r.get("web_hours") or {}):
        return
    if not hours and not r.get("hours"):
        return
    try:
        store.save_web_hours(r["id"], hours or None)
        stats["zeiten"] = stats.get("zeiten", 0) + 1
    except Exception as e:  # noqa: BLE001
        print(f"    Öffnungszeiten {r['name']} nicht gespeichert: {e}", file=sys.stderr)


def has_pdf_source(r: dict) -> bool:
    """Wurde beim letzten Abruf eine PDF-Karte gelesen (am Fingerabdruck erkannt)?"""
    return any(u.lower().split("?")[0].split("#")[0].endswith(".pdf") for u in (r.get("fingerprint") or {}))


def _handle(group, sources, store, extractor, stats, ai_left, max_per_restaurant,
            force_scans: bool = False, only_photos: bool = False,
            stale: set | frozenset = frozenset(), own: bool = False) -> None:
    """stale: bisherige Quellen, die zu einer anderen Filiale gehören: deren Gerichte
    fallen weg, auch wenn sich sonst nichts geändert hat. own: sources ist die Karte
    der eigenen Filiale (filialen.py)."""
    first = group[0]
    old_prints = first.get("fingerprint") or {}
    prints = {s.url: kept_print(s, old_prints.get(s.url)) for s in sources}
    switched: list = []
    if needs_rerun(first, max_per_restaurant):
        changed = list(sources)  # alte Auswahl mit Gerichten unter 6 €: alles neu auswerten
    else:
        changed = [s for s in sources if not s.same_as(old_prints.get(s.url))]
        if not (only_photos or force_scans):
            # Gleiche Preise, aber andere Gerichte (Mittagsmenü zum Festpreis)
            names = first.get("names") or {}
            switched = [s for s in sources if s not in changed
                        and menu_switched(s, names.get(s.url) or [], old_prints.get(s.url))]
            if switched:
                stats["gewechselt"] = stats.get("gewechselt", 0) + 1
                print(f"  {first['name']}: gleiche Preise, aber andere Gerichte", file=sys.stderr)
                changed += switched
            if stats.get("nachgelesen", 0) < SMALL_OLD_PER_RUN and ai_left[0] > 0 and menu_is_longer(first, sources):
                stats["nachgelesen"] = stats.get("nachgelesen", 0) + 1
                print(f"  {first['name']}: nur {first['dishes']} Gerichte aus der alten Auswahl, Karte ist länger",
                      file=sys.stderr)
                changed = list(sources)
    if only_photos:
        # Nur neue Foto-Karten bezahlt lesen. Übrige Seiten behalten ihren alten
        # Fingerabdruck, damit der tägliche Lauf Änderungen dort weiter erkennt.
        changed = [s for s in changed if s.kind == "images"]
        if not changed:
            stats["ohne_fotos"] = stats.get("ohne_fotos", 0) + len(group)
            return
        prints = {s.url: s.price_fingerprint for s in sources if s.kind == "images"} | {
            s.url: old_prints[s.url] for s in sources if s.kind != "images" and s.url in old_prints}
    if force_scans:
        # Nur eingescannte Karten noch einmal (jetzt in hoher Auflösung) lesen. Andere
        # Änderungen bleiben für den täglichen Gratis-Lauf: deren alte Fingerabdrücke
        # behalten, damit er sie weiterhin als geändert erkennt.
        changed = [s for s in sources if is_scanned_pdf(s)]
        if not changed:
            stats["ohne_scan"] = stats.get("ohne_scan", 0) + len(group)
            return
        scan_urls = {s.url for s in changed}
        prints = {u: (fp if u in scan_urls else old_prints.get(u)) for u, fp in prints.items()}
        prints = {u: fp for u, fp in prints.items() if fp}
        print(f"  {first['name']}: Scan {', '.join(sorted(scan_urls))}", file=sys.stderr)
    if not changed and any((p or "").endswith(EMPTY_MARK) for p in old_prints.values()):
        changed = list(sources)  # letztes Mal leer: jetzt bestätigen
    if not changed and not stale:
        for r in group:
            _save(store, r, prints, None, stats)
            stats["unchanged"] += 1
        return
    worth_ai = [s for s in changed if s.kind != "html" or has_prices(s.text)]
    if worth_ai and ai_left[0] <= 0:
        stats["skipped"] += len(group)
        return
    new_by_source: dict[str, list[dict]] = {}
    calls = 0
    try:
        for s in worth_ai:
            found = extractor.extract(s)
            calls += s.ai_requests
            for d in found:
                d["source"] = s.url
            new_by_source[s.url] = found
    except QuotaExhausted as e:
        if ai_left[0] > 0:
            print(f"KI-Kontingent aufgebraucht ({e}); prüfe weiter ohne KI", file=sys.stderr)
        ai_left[0] = 0
        stats["skipped"] += len(group)
        return
    except Exception as e:  # noqa: BLE001
        print(f"  {first['name']}: KI-Fehler {e}", file=sys.stderr)
        return
    finally:
        stats["ai_calls"] += calls
        ai_left[0] -= calls
    for s in changed:  # geänderte Seite ohne Preise: deren alte Gerichte fallen weg
        new_by_source.setdefault(s.url, [])
    old = store.dishes_of(first["id"]) if first.get("dishes") else []
    if stale:
        old = [d for d in old if d.get("source") not in stale]
    dishes = keep_cheapest(merge_dishes(old, new_by_source, set(prints)), max_per_restaurant)
    if force_scans and len(dishes) < len(old):
        # Scan-Lauf soll nur ergänzen: liest die KI weniger als vorher, alte Gerichte behalten
        print(f"  {first['name']}: Scan ergab {len(dishes)} statt {len(old)} Gerichte, behalte die alten",
              file=sys.stderr)
        stats["skipped"] += len(group)
        return
    if getattr(extractor, "on_backup", False) and len(dishes) < len(old) / 2:
        print(f"  {first['name']}: Groq fand {len(dishes)} statt {len(old)} Gerichte, behalte die alten",
              file=sys.stderr)
        stats["skipped"] += len(group)
        return
    for s in switched:
        if read_too_little(s, [d["name"] for d in old if d.get("source") == s.url],
                           [d["name"] for d in dishes if d.get("source") == s.url]):
            print(f"  {first['name']}: KI fand zu wenige Gerichte ({len(dishes)} statt {len(old)}), "
                  "behalte die alten", file=sys.stderr)
            stats["skipped"] += len(group)
            return
    if own and stale and not dishes:
        print(f"  {first['name']}: Karte der Filiale ergab keine Gerichte, behalte die alten", file=sys.stderr)
        stats["skipped"] += len(group)
        return
    if old and not dishes and not calls:
        # Preise verschwunden, ohne dass die KI gefragt wurde (z. B. Fehlerseite):
        # lieber nichts löschen und beim nächsten Lauf erneut prüfen
        stats["skipped"] += len(group)
        return
    if not dishes and still_valid(old) and not any((p or "").endswith(EMPTY_MARK) for p in old_prints.values()):
        # Der Merker passt zu keinem Fingerabdruck: Der nächste Lauf liest neu und leert dann wirklich
        print(f"  {first['name']}: jetzt 0 statt {len(old)} Gerichte, behalte die alten bis zum nächsten Lauf",
              file=sys.stderr)
        stats["leer_abwarten"] = stats.get("leer_abwarten", 0) + len(group)
        for s in changed:
            if s.url in prints:
                prints[s.url] = s.price_fingerprint + EMPTY_MARK
        for r in group:  # bei Ketten nur die Gerichte, die nicht von einer anderen Filiale sind
            _save(store, r, prints, [dict(d) for d in old] if stale else None, stats)
        return
    if stale:
        stats["filialen"] = stats.get("filialen", 0) + len(group)
        print(f"  {first['name']}: {'eigene Filialkarte' if own else 'Karten anderer Filialen entfernt'}",
              file=sys.stderr)
    print(f"  {first['name']}: geändert, {len(dishes)} Gerichte (vorher {len(old)})", file=sys.stderr)
    for s in changed:
        if s.url in prints:
            prints[s.url] = print_with_mark(s, [d["name"] for d in dishes if d.get("source") == s.url])
    for r in group:
        _save(store, r, prints, [dict(d) for d in dishes], stats)
        stats["updated"] += 1


# Merker am Fingerabdruck: Beim letzten Lesen blieb kein Gericht übrig. Erst wenn der
# nächste Lauf das bestätigt, wird das Lokal geleert (Fall Ellerfeldschänke, 28.12.2026:
# die KI las 0 statt 9 Gerichte, beim nächsten Versuch wieder Hauptgerichte).
EMPTY_MARK = "|leer"


def still_valid(dishes: list[dict]) -> list[dict]:
    """Ohne abgelaufene Wochenkarten und Aktionen: die braucht niemand zu schützen."""
    today = date.today().isoformat()
    return [d for d in dishes if not d.get("validTo") or d["validTo"] >= today]


def _save(store, r, prints, dishes, stats) -> None:
    row = {k: r.get(k) for k in ("id", "name", "lat", "lng", "address", "phone", "website")}
    row["hours"] = r.get("hours") or {}
    try:
        store.save_restaurant(row, prints, dishes)
        stats["checked"] += 1
    except Exception as e:  # noqa: BLE001
        print(f"    Speichern {r['name']} fehlgeschlagen: {e}", file=sys.stderr)


def reset_shortened(store, entries: list[dict], reset: bool = False) -> list[dict]:
    """Karten, die Groq vom 23. bis 25.12.2026 gekürzt gespeichert hat, zum
    Neu-Einlesen vormerken (gekuerzte_karten.json, aus den Protokollen der Läufe).
    Nur Lokale, deren Stand noch der gekürzte ist. Ohne reset nur zeigen."""
    wanted = {(e["name"], e["gerichte"]) for e in entries}
    rows = [r for r in store.restaurants_for_refresh() if not is_chain_site(r["website"])]
    hits = [r for group in group_by_site(rows)
            if any((r["name"], r.get("dishes") or 0) in wanted for r in group) for r in group]
    print(f"{len(entries)} gekürzte Karten in der Liste, {len(hits)} Lokale noch auf diesem Stand", file=sys.stderr)
    for r in hits:
        print(f"  {r['name']}: {r.get('dishes') or 0} Gerichte | {r['website']}", file=sys.stderr)
    if reset:
        store.forget_fingerprints([r["id"] for r in hits])
        print(f"{len(hits)} vorgemerkt: der nächste Lauf liest sie neu", file=sys.stderr)
    return hits


def reread_by_name(store, extractor, text: str, max_per_restaurant: int = 0,
                   fetcher_factory=PoliteFetcher) -> dict:
    """Lokale, deren Name den Text enthält, sofort komplett neu auswerten
    (alle Seiten an die KI, alte Gerichte werden ersetzt). Für einzelne
    gemeldete Fehler, z. B. ein erfundener Preis, der sonst stehen bliebe,
    solange sich die Webseite nicht ändert (Fall Stadl Kart-Palast, 14.12.2026)."""
    needle = " ".join(text.lower().split())
    def name(r):
        return " ".join(str(r.get("name") or "").lower().split())
    every = store.restaurants_for_refresh()
    # genau gleicher Name zuerst ("Stadl" soll nicht auch "Pschorrstadl" treffen)
    rows = [r for r in every if needle and name(r) == needle] or \
        [r for r in every if needle and needle in name(r)]
    stats = {"checked": 0, "unchanged": 0, "updated": 0, "ai_calls": 0, "skipped": 0, "offline": 0}
    if len(rows) > 10:
        print(f"{len(rows)} Lokale passen zu '{text}', bitte genauer angeben", file=sys.stderr)
        return stats
    fetcher = fetcher_factory()
    branches = Branches(every)
    for part in [p for g in group_by_site(rows) for p in parts_of(g, branches, fetcher, collect_menu_sources)]:
        group, sources = part.group, part.sources
        print(f"Neu einlesen: {', '.join(r['name'] for r in group)} ({group[0]['website']})", file=sys.stderr)
        if not sources:
            print("  Webseite nicht erreichbar, nichts geändert", file=sys.stderr)
            stats["offline"] += len(group)
            continue
        for r in group:
            r["fingerprint"] = {}  # alles gilt als geändert
            r["dishes"] = 0  # alte Gerichte nicht übernehmen
        _handle(group, sources, store, extractor, stats, [len(sources) + 1], max_per_restaurant)
        for d in sorted(store.dishes_of(group[0]["id"]), key=lambda d: d["price"]):
            extra = {k: v for k, v in d.items() if k not in ("name", "price", "name_en", "special_en") and v}
            print(f"     {d['price']:6.2f} €  {d['name']}  {extra}", file=sys.stderr)
    print(f"{len(rows)} Lokale neu eingelesen: {stats}", file=sys.stderr)
    return stats

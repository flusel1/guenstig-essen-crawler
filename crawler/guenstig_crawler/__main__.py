"""Crawler starten.

Zwei Betriebsarten:

1. Supabase (für ganz Deutschland): arbeitet die Gebiete ab, in denen die
   App genutzt wurde (Tabelle crawl_areas), die meistgefragten zuerst.
    SUPABASE_URL=... SUPABASE_SERVICE_KEY=... GEMINI_API_KEY=... \\
        python -m guenstig_crawler --supabase --limit 30

2. JSON-Datei (zum lokalen Testen), Beispiel (Marienplatz, 500 m, höchstens 20 Restaurants):
    GEMINI_API_KEY=... python -m guenstig_crawler --lat 48.1374 --lng 11.5755 \\
        --radius 500 --limit 20 --out ../data/muenchen.json

Bereits ausgewertete Speisekarten werden über einen Fingerabdruck erkannt und
nicht erneut an die KI geschickt (spart das Free-Tier-Kontingent).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

from .doppelt import without_duplicates
from .extract import QuotaExhausted, build_extractor, keep_cheapest, source_text
from .fetch import PoliteFetcher, _with_browser_if_needed, collect_menu_sources, has_prices, price_lines, site_key
from .gerichte import kept_print, menu_switched, print_with_mark
from .opening_hours import parse_opening_hours
from .osm import CHAINS, EXTRA_WEBSITES, chain_key, fetch_chain_branches, fetch_restaurants, is_paused
from .supabase_store import SupabaseStore
from .website_hours import find_hours_link, hours_from_jsonld, hours_snippet
from math import cos, radians


class ExtractionFailed(RuntimeError):
    pass


def by_distance(lat: float, lng: float):
    def dist2(r: dict) -> float:
        dx = (r["lng"] - lng) * cos(radians(lat))
        return dx * dx + (r["lat"] - lat) ** 2
    return dist2


def crawl_restaurant(r: dict, fetcher: PoliteFetcher, extractor,
                     old_prints: dict, want_hours: bool = True,
                     names: dict[str, list[str]] | None = None) -> tuple[dict, list[dict] | None, int]:
    """Speisekarten eines Lokals holen und auswerten.

    Gibt (Fingerabdrücke, Gerichte, KI-Aufrufe) zurück. Gerichte = None heißt:
    Speisekarte unverändert, die KI wurde nicht gefragt.
    Wirft QuotaExhausted, wenn das KI-Kontingent aufgebraucht ist, und
    ExtractionFailed, wenn eine Quelle nicht ausgewertet werden konnte (dann
    wird nichts gespeichert und das Lokal beim nächsten Lauf erneut versucht).
    Fehlen in OpenStreetMap die Öffnungszeiten, werden sie von der Webseite
    gelesen (schema.org ohne KI, sonst im selben KI-Aufruf wie die Gerichte)
    und als r["web_hours"] hinterlegt.
    names: gespeicherte Gerichtnamen je Seite. Stehen sie nicht mehr dort, gilt
    die Karte trotz gleicher Preise als geändert.
    """
    sources = collect_menu_sources(r["website"], fetcher)
    prints = {s.url: s.price_fingerprint for s in sources}
    if sources and set(prints) == set(old_prints) and all(
            s.same_as(old_prints[s.url])
            and not menu_switched(s, (names or {}).get(s.url) or [], old_prints[s.url]) for s in sources):
        print("    unverändert, KI wird nicht gefragt", file=sys.stderr)
        return {s.url: kept_print(s, old_prints[s.url]) for s in sources}, None, 0
    snippet = ""
    if want_hours and not r.get("hours") and sources and sources[0].html:
        found_hours = hours_from_jsonld(sources[0].html)
        if found_hours:
            r["web_hours"] = found_hours
        else:
            snippet = hours_snippet(sources[0].html)
    dishes: list[dict] = []
    calls = 0
    for s in sources:
        if s.kind == "html" and not has_prices(s.text):
            continue  # keine Preise auf der Seite: KI sparen
        try:
            if want_hours and hasattr(extractor, "extract_with_hours"):
                found, hours = extractor.extract_with_hours(s, snippet)
                if not r.get("hours") and "web_hours" not in r:
                    if hours:
                        r["web_hours"] = hours
                    elif snippet:
                        r["web_hours"] = {}  # Auszug geprüft, nichts gefunden
                snippet = ""  # Auszug nur einmal mitschicken
            else:
                found = extractor.extract(s)
            calls += s.ai_requests
        except QuotaExhausted:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"    Fehler bei {s.url}: {e}", file=sys.stderr)
            raise ExtractionFailed(str(e)) from e
        for d in found:
            d["source"] = s.url
        dishes.extend(found)
        prints[s.url] = print_with_mark(s, [d["name"] for d in found])
    print(f"    {len(dishes)} Gerichte", file=sys.stderr)
    return prints, dishes, calls


def crawl_shared(r: dict, fetcher: PoliteFetcher, extractor, old_prints: dict,
                 cache: dict) -> tuple[dict, list[dict] | None, int]:
    """Wie crawl_restaurant, aber Filialen mit derselben Webseite werden nur
    einmal pro Lauf geholt und ausgewertet (spart KI-Kontingent)."""
    key = site_key(r.get("website", ""))
    hit = cache.get(key) if key else None
    if hit is not None:
        prints, dishes = hit
        print("    gleiche Webseite wie andere Filiale, Ergebnis übernommen", file=sys.stderr)
        if prints == old_prints:
            return prints, None, 0
        return prints, [dict(d) for d in dishes], 0
    prints, dishes, calls = crawl_restaurant(r, fetcher, extractor, old_prints)
    if key and dishes is not None:
        cache[key] = (prints, dishes)
    return prints, dishes, calls


def dedupe_branches(branches: dict[str, dict], min_dist_m: float = 60) -> dict[str, dict]:
    """Eine Filiale ist in OpenStreetMap oft doppelt (Punkt und Gebäude):
    Einträge, die näher als min_dist_m beieinander liegen, nur einmal behalten
    (Läden vor Imbissen, Punkte vor Flächen)."""
    order = sorted(branches.values(), key=lambda r: (r["amenity"] not in ("butcher", "bakery"),
                                                     not r["id"].startswith("osm-node")))
    kept: list[dict] = []
    deg = min_dist_m / 111_320
    for r in order:
        if not any(by_distance(k["lat"], k["lng"])(r) < deg * deg for k in kept):
            kept.append(r)
    return {r["id"]: r for r in kept}


def nachtrag_chain_branches(key: str, entries: dict | None = None) -> list[dict]:
    """Filialen einer Kette aus webseiten_nachtrag.json (Lokale, die in
    OpenStreetMap fehlen). Sie bekommen die zentrale Wochenkarte der Kette."""
    entries = EXTRA_WEBSITES if entries is None else entries
    out = []
    for rid, e in entries.items():
        if chain_key({"name": e.get("name", ""), "brand": e.get("kette", "")}) != key:
            continue
        out.append({"id": rid, "name": e["name"], "lat": e["lat"], "lng": e["lng"],
                    "address": e.get("address", ""), "phone": e.get("phone", ""),
                    "website": e["website"], "amenity": e.get("amenity", "butcher"),
                    "chain": key, "opening_hours_raw": e.get("opening_hours", ""),
                    "hours": parse_opening_hours(e.get("opening_hours", ""))})
    return out


def run_chains(store: SupabaseStore, fetcher: PoliteFetcher, extractor,
               max_per_restaurant: int = 0) -> int:
    """Ketten mit zentraler Wochenkarte (z. B. Vinzenzmurr): Karte einmal holen,
    allen Filialen in den Regionen zuordnen. Die KI wird nur gefragt, wenn sich
    die Karte geändert hat oder eine neue Filiale dazukam. Gibt die Zahl der
    gespeicherten Filialen zurück."""
    regions = store.regions()
    saved = 0
    for key, chain in CHAINS.items():
        branches: dict[str, dict] = {}
        for g in regions:
            for r in fetch_chain_branches(key, g["lat"], g["lng"], int(g["radius_km"] * 1000)):
                if r["amenity"]:  # nur Läden/Imbisse, keine Büros o. Ä.
                    branches[r["id"]] = r
        for r in nachtrag_chain_branches(key):  # fehlen in OpenStreetMap
            branches.setdefault(r["id"], r)
        found = branches
        branches = dedupe_branches(found)
        print(f"Kette {chain['name']}: {len(branches)} Filialen in OpenStreetMap", file=sys.stderr)
        if not branches:
            continue
        known = store.known_restaurants(list(found))
        for i, r in found.items():  # Doppelte (Punkt + Gebäude) nicht zweimal zeigen
            if i not in branches and (known.get(i) or {}).get("fingerprint"):
                store.save_restaurant(r, {}, [])
        old_prints = [(known.get(i) or {}).get("fingerprint") or {} for i in branches]
        old = old_prints[0] if all(p == old_prints[0] for p in old_prints) else {}
        names: dict[str, list[str]] = {}
        for d in store.dishes_of(next(iter(branches))) if old else []:
            names.setdefault(d.get("source") or "", []).append(d["name"])
        try:
            prints, dishes, _ = crawl_restaurant({"website": chain["menu_url"]}, fetcher,
                                                 extractor, old, want_hours=False, names=names)
        except (QuotaExhausted, ExtractionFailed) as e:
            print(f"  Karte von {chain['name']} nicht ausgewertet: {e}", file=sys.stderr)
            continue
        if dishes is None:
            continue  # Karte unverändert, alle Filialen aktuell
        dishes = keep_cheapest(dishes, max_per_restaurant)
        print(f"  {len(dishes)} Gerichte für alle Filialen: "
              f"{[(d['name'], d['price']) for d in dishes[:6]]}", file=sys.stderr)
        for r in branches.values():
            try:
                store.save_restaurant(r, prints, dishes)
                saved += 1
            except Exception as e:  # noqa: BLE001
                print(f"    Speichern {r['name']} fehlgeschlagen: {e}", file=sys.stderr)
        print(f"  Karte bei {saved} Filialen gespeichert", file=sys.stderr)
    return saved


def import_json(store: SupabaseStore, path: Path, max_per_restaurant: int) -> int:
    """Bereits gecrawlte Daten aus einer JSON-Datei nach Supabase übernehmen."""
    data = json.loads(path.read_text(encoding="utf-8"))
    cache = data.get("cache", {})
    count = 0
    for r in data["restaurants"]:
        entry = cache.get(r["id"], {})
        dishes = entry.get("dishes") or [
            {k: v for k, v in d.items() if k not in ("restaurantId", "checked")}
            for d in data["dishes"] if d["restaurantId"] == r["id"]]
        store.save_restaurant(r, entry.get("fingerprints", {}),
                              keep_cheapest(dishes, max_per_restaurant))
        count += 1
    print(f"{count} Restaurants aus {path} nach Supabase übernommen", file=sys.stderr)
    return count


def nachtrag_by_name(text: str, entries: dict | None = None) -> dict:
    """Einträge aus webseiten_nachtrag.json, deren Name den Text enthält. So kann
    "neu einlesen" ein frisch nachgetragenes Lokal sofort holen, statt bis zum
    nächsten täglichen Lauf zu warten (Fall FLORI Eichenau, 14.12.2026)."""
    entries = EXTRA_WEBSITES if entries is None else entries
    needle = " ".join(text.lower().split())
    return {rid: e for rid, e in entries.items()
            if needle and needle in " ".join(str(e.get("name", "")).lower().split())}


def run_nachtrag(store: SupabaseStore, fetcher: PoliteFetcher, extractor,
                 max_per_restaurant: int, entries: dict | None = None) -> int:
    """Lokale aus webseiten_nachtrag.json, die noch nie ausgewertet wurden,
    einmal auswerten und speichern. Danach übernimmt das Auffrischen.
    Bei schon eingelesenen Lokalen werden nur abweichende Öffnungszeiten auf
    die von Hand geprüften ("opening_hours") gesetzt, ohne KI."""
    entries = EXTRA_WEBSITES if entries is None else entries
    if not entries:
        return 0
    known = store.known_restaurants(list(entries))
    saved = 0
    for rid, e in entries.items():
        k = known.get(rid) or {}
        if k.get("checked_at") and (k.get("website") or e["website"]) == e["website"]:
            hours = parse_opening_hours(e.get("opening_hours", ""))
            if hours and hours != k.get("hours"):
                store.save_hours(rid, hours)
                print(f"Nachtrag: {e['name']} – Öffnungszeiten korrigiert: {hours}", file=sys.stderr)
                saved += 1
            continue  # schon mit dieser Webseite eingelesen (neue/geänderte Webseite: neu holen)
        if chain_key({"name": e.get("name", ""), "brand": e.get("kette", "")}):
            continue  # Kettenfiliale: bekommt die Karte in run_chains
        r = {"id": rid, "name": e["name"], "lat": e["lat"], "lng": e["lng"],
             "address": e.get("address", ""), "phone": e.get("phone", ""),
             "website": e["website"],
             "hours": parse_opening_hours(e.get("opening_hours", "")) or k.get("hours")}
        print(f"Nachtrag: {r['name']} – {r['website']}", file=sys.stderr)
        try:
            prints, dishes, _ = crawl_restaurant(r, fetcher, extractor, {})
        except ExtractionFailed:
            continue
        store.save_restaurant(r, prints, keep_cheapest(dishes or [], max_per_restaurant))
        saved += 1
    return saved


def run_supabase(args) -> int:
    store = SupabaseStore()
    if args.import_json:
        import_json(store, args.import_json, args.max_per_restaurant)
    if args.seed:
        lat, lng = (float(x) for x in args.seed.split(","))
        store.add_area(lat, lng)
    if args.forget_empty_since:
        n = store.forget_empty_since(args.forget_empty_since)
        print(f"{n} Lokale ohne Gerichte zurückgesetzt", file=sys.stderr)
    fetcher, extractor = PoliteFetcher(), build_extractor()
    try:
        run_chains(store, fetcher, extractor, args.max_per_restaurant)
    except Exception as e:  # noqa: BLE001 – Ketten dürfen den normalen Lauf nicht stoppen
        print(f"Ketten übersprungen: {e}", file=sys.stderr)
    if args.chains:
        return 0
    try:
        run_nachtrag(store, fetcher, extractor, args.max_per_restaurant)
    except QuotaExhausted as e:
        print(f"KI-Kontingent aufgebraucht, Lauf endet: {e}", file=sys.stderr)
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"Webseiten-Nachtrag übersprungen: {e}", file=sys.stderr)
    areas = store.pending_areas(args.areas)
    print(f"{len(areas)} Gebiete warten auf den Crawler", file=sys.stderr)
    site_cache: dict = {}
    budget, ai_calls, saved = args.limit, 0, 0
    for area in areas:
        if budget <= 0:
            break
        print(f"Gebiet {area['cell']} ({area['requests']} Anfragen)", file=sys.stderr)
        try:
            found = fetch_restaurants(area["lat"], area["lng"], args.area_radius)
        except RuntimeError as e:
            print(f"  übersprungen: {e}", file=sys.stderr)
            continue
        restaurants = [r for r in found if r["website"] and not r.get("chain") and not is_paused(r["id"])]
        known = store.known_restaurants([r["id"] for r in restaurants])
        new = without_duplicates([r for r in restaurants if r["id"] not in known],
                                 store, area["lat"], area["lng"], args.area_radius)
        restaurants = [r for r in restaurants if r["id"] in known] + new
        fresh_cutoff = datetime.now(timezone.utc).timestamp() - args.recheck_days * 86400
        todo = [r for r in restaurants
                if r["id"] not in known
                or not known[r["id"]].get("checked_at")
                or datetime.fromisoformat(known[r["id"]]["checked_at"]).timestamp() < fresh_cutoff]
        todo.sort(key=lambda r: (r["id"] in known, by_distance(area["lat"], area["lng"])(r)))
        for r in todo[:budget]:
            print(f"  {r['name']} – {r['website']}", file=sys.stderr)
            old = (known.get(r["id"]) or {}).get("fingerprint") or {}
            try:
                prints, dishes, calls = crawl_shared(r, fetcher, extractor, old, site_cache)
            except QuotaExhausted as e:
                print(f"KI-Kontingent aufgebraucht, Lauf endet: {e}", file=sys.stderr)
                print(f"Fertig: {saved} Lokale gespeichert, {ai_calls} KI-Aufrufe", file=sys.stderr)
                return 0
            except ExtractionFailed:
                budget -= 1
                continue
            except Exception as e:  # noqa: BLE001 – ein Lokal darf den Lauf nicht stoppen
                print(f"    Abruf fehlgeschlagen: {e}", file=sys.stderr)
                budget -= 1
                continue
            ai_calls += calls
            budget -= 1
            if dishes is not None:
                dishes = keep_cheapest(dishes, args.max_per_restaurant)
            try:
                store.save_restaurant(r, prints, dishes)
                saved += 1
            except Exception as e:  # noqa: BLE001
                print(f"    Speichern fehlgeschlagen: {e}", file=sys.stderr)
        if len(todo) <= args.limit:  # Gebiet vollständig bearbeitet
            store.mark_area_crawled(area["cell"])
    print(f"Fertig: {saved} Lokale gespeichert, {ai_calls} KI-Aufrufe", file=sys.stderr)
    return 0


def hours_from_website(website: str, fetcher: PoliteFetcher, extractor, verbose: bool = False) -> dict | None:
    """Öffnungszeiten von Startseite oder Kontaktseite lesen.

    Reihenfolge (billig zuerst): Startseite, Seite hinter einem Link wie
    "Öffnungszeiten"/"Kontakt", zuletzt im Browser Knöpfe wie "Öffnungszeiten"
    oder "Info" anklicken (Bestellshops zeigen die Zeiten oft nur in einem
    Fenster). Je Seite erst schema.org-Daten (ohne KI), sonst ein kurzer
    Textauszug für die KI.

    Gibt die Zeiten zurück ({} = nichts gefunden) oder None, wenn die Seite
    gerade nicht erreichbar war (dann später erneut versuchen).
    """
    from .render import render

    website = website.strip().split()[0] if website.strip() else ""
    if not website:
        return {}
    if not website.startswith("http"):
        website = "https://" + website
    home = fetcher.get(website)
    if home is None:
        return None
    if "html" not in home.headers.get("Content-Type", "text/html"):
        return {}

    def from_html(html: str, where: str = "") -> dict:
        hours = hours_from_jsonld(html)
        if hours:
            return hours
        snippet = hours_snippet(html)
        found = extractor.extract_hours(snippet) if snippet and extractor else {}
        if verbose:
            print(f"    [Zeiten {where}] Auszug ({len(snippet)} Zeichen): {snippet[:600]!r} => {found}",
                  file=sys.stderr)
        return found

    # Bestellshops laden ihren Inhalt per JavaScript: dann im Browser öffnen
    home_html, _ = _with_browser_if_needed(home.url, home.text)
    hours = from_html(home_html, "Startseite")
    if hours:
        return hours
    link = find_hours_link(home_html, home.url)
    if verbose:
        print(f"    [Zeiten] Link zur Zeiten-/Kontaktseite: {link}", file=sys.stderr)
    page = fetcher.get(link) if link else None
    if page is not None and "html" in page.headers.get("Content-Type", "text/html"):
        hours = from_html(_with_browser_if_needed(page.url, page.text)[0], "Unterseite")
        if hours:
            return hours
    clicked = render(home.url, click_hours=True)
    if clicked:
        print("    Öffnungszeiten: Knöpfe im Browser angeklickt", file=sys.stderr)
        return from_html(clicked, "Browser")
    return {}


def fill_missing_hours(store, extractor, rows: list[dict], fetcher=None) -> int:
    """Beim Neu-Einlesen einzelner Lokale auch fehlende Öffnungszeiten sofort
    von der Webseite holen, statt auf den täglichen Nachtrag zu warten
    (Behlerhaisl, 16.12.2026: stand auf Platz 2.541 der Warteschlange)."""
    if len(rows) > 10:
        return 0
    fetcher = fetcher or PoliteFetcher()
    found = 0
    for r in rows:
        if r.get("hours") or r.get("web_hours") or not (r.get("website") or "").strip():
            continue
        hours = hours_from_website(r["website"], fetcher, extractor)
        if hours is None:
            print(f"  {r['name']}: Webseite nicht erreichbar, Öffnungszeiten später", file=sys.stderr)
            continue
        store.save_web_hours(r["id"], hours)
        found += bool(hours)
        print(f"  {r['name']}: Öffnungszeiten {hours or 'nicht gefunden'}", file=sys.stderr)
    return found


def run_hours_backfill(args) -> int:
    """Öffnungszeiten für bereits erfasste Lokale nachtragen.

    Normal: nur Groq (kostenlos), nacheinander. Mit --hours-max-cost-usd:
    bezahlte Gemini-KI, mehrere Lokale parallel, stoppt am Kostendeckel.
    """
    from concurrent.futures import ThreadPoolExecutor
    import threading

    from .extract import GeminiExtractor

    store = SupabaseStore()
    if args.hours_recheck:
        n = store.reset_empty_web_hours()
        print(f"{n} Lokale ohne gefundene Öffnungszeiten werden mit der neuen Suche erneut geprüft",
              file=sys.stderr)
    todo = store.restaurants_needing_hours(args.hours_backfill)
    # Filialen von Ketten: die Startseite der Kette kennt nicht die Zeiten der Filiale
    chain_sites = [site_key(c["website"]) for c in CHAINS.values()]
    todo = [r for r in todo if not any(site_key(r["website"] or "").startswith(c) for c in chain_sites)]
    paid = args.hours_max_cost_usd > 0
    print(f"Öffnungszeiten nachtragen: {len(todo)} Lokale"
          + (f", bezahlt, Kostendeckel {args.hours_max_cost_usd:.2f} $" if paid else ""), file=sys.stderr)
    extractor = GeminiExtractor() if paid else build_extractor(gemini=args.hours_with_gemini)
    local = threading.local()
    stop = threading.Event()
    lock = threading.Lock()
    stats = {"done": 0, "found": 0}

    deadline = time.monotonic() + args.hours_minutes * 60

    def work(r: dict) -> None:
        if stop.is_set():
            return
        if time.monotonic() > deadline:
            print(f"Zeitlimit ({args.hours_minutes:.0f} min) erreicht, Rest beim nächsten Lauf", file=sys.stderr)
            stop.set()
            return
        if paid and extractor.cost_usd >= args.hours_max_cost_usd:
            print("Kostendeckel erreicht, Rest beim nächsten Lauf", file=sys.stderr)
            stop.set()
            return
        if not hasattr(local, "fetcher"):
            local.fetcher = PoliteFetcher()
        try:
            hours = hours_from_website(r["website"], local.fetcher, extractor)
        except QuotaExhausted as e:
            print(f"KI-Kontingent/Guthaben aufgebraucht, Rest beim nächsten Lauf: {e}", file=sys.stderr)
            stop.set()
            return
        except Exception as e:  # noqa: BLE001 – ein Lokal darf den Lauf nicht stoppen
            print(f"  {r['name']}: Fehler {e}", file=sys.stderr)
            return
        if hours is None:
            hours = {}  # Seite nicht erreichbar: nicht jeden Tag erneut versuchen
        try:
            store.save_web_hours(r["id"], hours)
        except Exception as e:  # noqa: BLE001
            print(f"    Speichern fehlgeschlagen: {e}", file=sys.stderr)
            if "web_hours" in str(e):
                print("Spalte web_hours fehlt: bitte supabase/oeffnungszeiten_webseite.sql "
                      "in Supabase ausführen", file=sys.stderr)
                stop.set()
            return
        with lock:
            stats["done"] += 1
            stats["found"] += bool(hours)
            print(f"  [{stats['done']}/{len(todo)}] {r['name']}: {'gefunden' if hours else 'keine'}",
                  file=sys.stderr)

    # Gratis-KI (Groq) verträgt wenig parallel; der Browser läuft ohnehin höchstens 3-mal
    with ThreadPoolExecutor(max_workers=args.workers if paid else min(args.workers, 3)) as pool:
        list(pool.map(work, todo))
    cost = f", Kosten ca. {extractor.cost_usd:.2f} $" if paid else ""
    print(f"Fertig: bei {stats['found']} von {stats['done']} Lokalen Öffnungszeiten gefunden{cost}",
          file=sys.stderr)
    if not paid and not stop.is_set():  # Zeiten im Webseiten-Text, die sich geändert haben
        from .zeiten_text import run as run_zeiten_text
        run_zeiten_text(store, extractor, only_changed=True, limit=args.hours_backfill,
                        max_minutes=args.hours_minutes, workers=3)
    return 0


def load_previous(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"restaurants": [], "dishes": [], "cache": {}}


class CostCapped:
    """Bezahlte KI mit Kostendeckel: Ist er erreicht, verhält sie sich wie ein
    leeres Gratis-Kontingent (das Auffrischen prüft dann ohne KI weiter)."""

    def __init__(self, extractor, max_usd: float):
        self.inner, self.max_usd = extractor, max_usd

    @property
    def cost_usd(self) -> float:
        return self.inner.cost_usd

    def extract(self, source):
        if self.inner.cost_usd >= self.max_usd:
            raise QuotaExhausted(f"Kostendeckel {self.max_usd:.2f} $ erreicht")
        return self.inner.extract(source)


def run_bulk(args) -> int:
    """Erstbefüllung: alle Lokale der Regionen, mit bezahlter Gemini-KI und Kostendeckel.

    Nutzt nur Gemini (GEMINI_API_KEY). Stoppt, sobald --max-cost-usd erreicht ist,
    das Guthaben leer ist oder --limit Lokale bearbeitet wurden.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading

    from .extract import GeminiExtractor

    store = SupabaseStore()
    extractor = GeminiExtractor()
    local = threading.local()
    stop = threading.Event()
    lock = threading.Lock()
    stats = {"saved": 0, "with_dishes": 0, "failed": 0}
    site_cache: dict = {}

    regions = store.regions()
    if args.bulk_regions:
        wanted = {x.strip() for x in args.bulk_regions.split(",")}
        regions = [g for g in regions if g["name"] in wanted]
    todo: list[dict] = []
    for g in regions:
        try:
            found = fetch_restaurants(g["lat"], g["lng"], int(g["radius_km"] * 1000))
        except RuntimeError as e:
            print(f"Region {g['name']} übersprungen: {e}", file=sys.stderr)
            continue
        with_site = [r for r in found if r["website"] and not r.get("chain")]
        known = store.known_restaurants([r["id"] for r in with_site])
        new = [r for r in with_site if r["id"] not in known]
        new = without_duplicates(new, store, g["lat"], g["lng"], int(g["radius_km"] * 1000))
        new.sort(key=by_distance(g["lat"], g["lng"]))
        print(f"Region {g['name']}: {len(found)} Lokale, {len(with_site)} mit Webseite, "
              f"{len(new)} noch nicht erfasst", file=sys.stderr)
        todo.extend(new)
    # Regionen überlappen (z. B. München und Lkr. Fürstenfeldbruck): jedes Lokal
    # nur einmal, sonst speichern zwei Worker gleichzeitig und die Gerichte
    # stehen doppelt in der Datenbank.
    todo = list({r["id"]: r for r in todo}.values())[: args.limit]
    print(f"Bearbeite bis zu {len(todo)} Lokale, Kostendeckel {args.max_cost_usd:.2f} $", file=sys.stderr)

    deadline = time.monotonic() + args.hours_minutes * 60

    def work(r: dict) -> None:
        if stop.is_set():
            return
        if time.monotonic() > deadline:
            print(f"Zeitlimit ({args.hours_minutes:.0f} min) erreicht, Rest beim nächsten Lauf", file=sys.stderr)
            stop.set()
            return
        if extractor.cost_usd >= args.max_cost_usd:
            stop.set()
            return
        if not hasattr(local, "fetcher"):
            local.fetcher = PoliteFetcher()
        try:
            prints, dishes, _ = crawl_shared(r, local.fetcher, extractor, {}, site_cache)
        except QuotaExhausted as e:
            print(f"Guthaben/Kontingent erschöpft: {e}", file=sys.stderr)
            stop.set()
            return
        except Exception as e:  # noqa: BLE001 – ein Lokal darf den Lauf nicht stoppen
            if not isinstance(e, ExtractionFailed):
                print(f"    Fehler bei {r['website']}: {e}", file=sys.stderr)
            with lock:
                stats["failed"] += 1
            return
        dishes = keep_cheapest(dishes or [], args.max_per_restaurant)
        try:
            store.save_restaurant(r, prints, dishes)
        except Exception as e:  # noqa: BLE001
            print(f"    Speichern fehlgeschlagen: {e}", file=sys.stderr)
            return
        with lock:
            stats["saved"] += 1
            stats["with_dishes"] += bool(dishes)
            if stats["saved"] % 25 == 0:
                print(f"== {stats['saved']} Lokale, {stats['with_dishes']} mit Gerichten, "
                      f"Kosten bisher {extractor.cost_usd:.2f} $", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for f in as_completed([pool.submit(work, r) for r in todo]):
            f.result()
    print(f"Fertig: {stats['saved']} Lokale gespeichert ({stats['with_dishes']} mit Gerichten), "
          f"{stats['failed']} fehlgeschlagen, Kosten ca. {extractor.cost_usd:.2f} $", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Speisekarten-Crawler")
    ap.add_argument("--lat", type=float, default=48.1374)
    ap.add_argument("--lng", type=float, default=11.5755)
    ap.add_argument("--radius", type=int, default=500)
    ap.add_argument("--limit", type=int, default=30, help="max. Restaurants mit Webseite pro Lauf")
    ap.add_argument("--out", type=Path, default=Path("../data/muenchen.json"))
    ap.add_argument("--max-per-restaurant", type=int, default=0,
                    help="nur die N günstigsten Hauptgerichte je Restaurant (0 = alle von 6 bis 16 €)")
    ap.add_argument("--app-out", type=Path, default=None,
                    help="zusätzlich eine schlanke Datei für die App schreiben")
    ap.add_argument("--supabase", action="store_true", help="Gebiete aus Supabase abarbeiten")
    ap.add_argument("--areas", type=int, default=5, help="max. Gebiete pro Lauf (Supabase)")
    ap.add_argument("--area-radius", type=int, default=1000, help="Radius je Gebiet in m (Supabase)")
    ap.add_argument("--recheck-days", type=int, default=14, help="Lokale nach so vielen Tagen neu prüfen")
    ap.add_argument("--import-json", type=Path, default=None,
                    help="vorhandene Datei (z. B. ../data/muenchen.json) nach Supabase übernehmen")
    ap.add_argument("--forget-empty-since", default="",
                    help="Lokale ohne Gerichte, die seit diesem Zeitpunkt geprüft wurden, erneut prüfen")
    ap.add_argument("--chains", action="store_true",
                    help="nur Ketten mit zentraler Wochenkarte (z. B. Vinzenzmurr) aktualisieren (Supabase)")
    ap.add_argument("--seed", default="", help="Gebiet 'lat,lng' zusätzlich einreihen (Supabase)")
    ap.add_argument("--bulk", action="store_true",
                    help="Erstbefüllung aller Lokale der Regionen (bezahlte Gemini-KI)")
    ap.add_argument("--bulk-regions", default="", help="nur diese Regionen (Komma-getrennt)")
    ap.add_argument("--max-cost-usd", type=float, default=1.0, help="Kostendeckel für --bulk")
    ap.add_argument("--workers", type=int, default=6, help="parallele Lokale bei --bulk")
    ap.add_argument("--zeiten-12h", default="", choices=["", "pruefen", "zuruecksetzen", "vergleichen",
                                                              "texte_probe", "texte_lesen", "texte_pruefen"],
                    help="Webseiten-Zeiten mit altem AM/PM-Lesefehler zeigen bzw. zum Neueinlesen löschen; "
                         "vergleichen = OSM-Zeiten mit den Webseiten vergleichen (ohne KI, speichert nichts); "
                         "texte_probe/texte_lesen = Zeiten aus dem Text der Webseite mit bezahlter "
                         "Gemini-KI lesen (probe: 40 Lokale, speichert nichts)")
    ap.add_argument("--hours-recheck", action="store_true",
                    help="Lokale, bei denen bisher keine Öffnungszeiten gefunden wurden, erneut prüfen")
    ap.add_argument("--hours-minutes", type=float, default=25, help="Zeitlimit für den Öffnungszeiten-Nachtrag")
    ap.add_argument("--hours-backfill", type=int, default=0,
                    help="Öffnungszeiten für bis zu N bereits erfasste Lokale von der Webseite nachtragen")
    ap.add_argument("--hours-with-gemini", action="store_true",
                    help="beim Nachtragen auch Gemini nutzen (sonst nur das kostenlose Groq)")
    ap.add_argument("--hours-max-cost-usd", type=float, default=0,
                    help="Nachtrag mit bezahlter Gemini-KI und diesem Kostendeckel (0 = kostenlos über Groq)")
    ap.add_argument("--translate", type=int, default=0,
                    help="bis zu N Gerichtnamen/Angebote ins Englische übersetzen (kostenlos über Groq)")
    ap.add_argument("--translate-max-cost-usd", type=float, default=0,
                    help="Übersetzen mit bezahlter Gemini-KI statt Groq, mit diesem Kostendeckel (US-Dollar)")
    ap.add_argument("--classify", type=int, default=0,
                    help="bis zu N Gerichtnamen in Kategorien einordnen (Stichwörter, sonst kostenlos Groq)")
    ap.add_argument("--classify-max-cost-usd", type=float, default=0,
                    help="Kategorien mit bezahlter Gemini-KI statt Groq, mit diesem Kostendeckel (US-Dollar)")
    ap.add_argument("--refresh", action="store_true",
                    help="alle gespeicherten Lokale auffrischen: parallel abrufen, KI nur bei Änderung")
    ap.add_argument("--recheck-empty", default="",
                    help="'START/ENDE' (ISO): Lokale ohne Gerichte aus diesem Prüfzeitraum beim Auffrischen neu auswerten")
    ap.add_argument("--recheck-all-empty", action="store_true",
                    help="Alle Lokale ohne Gerichte bald neu abrufen, Fingerabdruck behalten (KI nur bei neuen Preisen)")
    ap.add_argument("--paid-usd", type=float, default=0,
                    help="Auffrischen mit bezahlter Gemini-KI bis zu diesem Kostendeckel (US-Dollar)")
    ap.add_argument("--nur-neue-overture", default="",
                    help="mit --refresh: nur noch nie gelesene Overture-Lokale in diesen Regionen (Komma-getrennt)")
    ap.add_argument("--only-scans", action="store_true",
                    help="beim Auffrischen alle Lokale mit PDF-Karte abrufen und eingescannte PDFs neu auswerten")
    ap.add_argument("--only-photos", action="store_true",
                    help="beim Auffrischen nur Lokale ohne Gerichte, deren Karte als Fotos auf der Seite steht")
    ap.add_argument("--only-rerun", action="store_true",
                    help="beim Auffrischen nur Lokale mit alter 10er-Auswahl neu auswerten")
    ap.add_argument("--refresh-minutes", type=float, default=30, help="Zeitlimit fürs Auffrischen")
    ap.add_argument("--refresh-ai-calls", type=int, default=200, help="höchstens so viele KI-Aufrufe beim Auffrischen")
    ap.add_argument("--test-url", default="", help="nur diese Webseite auswerten und Ergebnis zeigen")
    ap.add_argument("--pruef-ort", default="",
                    help="'lat,lng': Lokale dort in OSM und Supabase auflisten (kostenlos, ohne KI)")
    ap.add_argument("--suche-name", default="",
                    help="Lokale mit diesem Namen in Supabase zeigen, samt Gerichten (kostenlos, ohne KI)")
    ap.add_argument("--neu-einlesen", default="",
                    help="Lokale mit diesem Namen sofort komplett neu auswerten (kostenlos über Groq/Gemini-Gratis)")
    ap.add_argument("--overture", default="",
                    help="'alle', Regionsname oder 'lat,lng,meter': fehlende Lokale aus Overture Maps "
                         "ungeprüft eintragen (kostenlos, ohne KI)")
    ap.add_argument("--overture-nur-zeigen", action="store_true",
                    help="mit --overture: nur anzeigen, nichts eintragen")
    ap.add_argument("--statistik", action="store_true",
                    help="Zahlen zu gespeicherten Lokalen/Gerichten zeigen (kostenlos, ohne KI)")
    ap.add_argument("--place-ids", type=int, default=0,
                    help="Google-Kennungen suchen: höchstens so viele Essentials-Abrufe (10.000/Monat frei)")
    ap.add_argument("--place-ids-pro", type=int, default=40,
                    help="höchstens so viele Namensprüfungen (Place Details Pro, 5.000/Monat frei)")
    ap.add_argument("--place-ids-suche-pro", type=int, default=30,
                    help="höchstens so viele Ersatz-Suchen wie in der App (Text Search Pro, 5.000/Monat frei)")
    ap.add_argument("--place-ids-minuten", type=float, default=20, help="Zeitlimit für die Google-Kennungen")
    ap.add_argument("--place-ids-einmalig", action="store_true",
                    help="großer Einmal-Lauf: auch wenn heute schon gesucht wurde")
    ap.add_argument("--place-ids-vergleich", type=int, default=0,
                    help="Testlauf ohne Speichern: so viele Lokale mit neuem und altem Weg suchen")
    args = ap.parse_args(argv)
    if args.place_ids or args.place_ids_vergleich:
        from . import place_ids
        key = place_ids.key_from_env()
        if not key:
            print("GOOGLE_PLACES_KEY fehlt, Google-Kennungen werden übersprungen", file=sys.stderr)
            return 0
        if args.place_ids_vergleich:
            place_ids.compare(SupabaseStore(), key, args.place_ids_vergleich)
        else:
            place_ids.run(SupabaseStore(), key, args.place_ids, args.place_ids_pro, args.place_ids_suche_pro,
                          minutes=args.place_ids_minuten, once_a_day=not args.place_ids_einmalig)
        return 0
    if args.overture:
        from .overture import import_overture
        import_overture(SupabaseStore(), args.overture, dry_run=args.overture_nur_zeigen)
        return 0
    if args.neu_einlesen:
        from .refresh import reread_by_name
        store, extractor = SupabaseStore(), build_extractor()
        if args.neu_einlesen.strip().lower() == "nachtrag":  # alle neuen/geänderten Nachträge sofort
            n = run_nachtrag(store, PoliteFetcher(), extractor, args.max_per_restaurant)
            print(f"{n} Nachträge eingelesen", file=sys.stderr)
            return 0
        if run_nachtrag(store, PoliteFetcher(), extractor, args.max_per_restaurant,
                        entries=nachtrag_by_name(args.neu_einlesen)):
            return 0  # neuer Nachtrag eben eingelesen, nicht doppelt auswerten
        reread_by_name(store, extractor, args.neu_einlesen)
        fill_missing_hours(store, extractor, store.find_by_name(args.neu_einlesen))
        return 0
    if args.statistik:
        from .refresh import selection_stats
        from .uebersicht import run as uebersicht
        try:
            uebersicht(SupabaseStore())
        except RuntimeError as e:
            print(f"Übersicht nicht möglich: {e}", file=sys.stderr)
        try:
            print(f"Google-Kennungen: {SupabaseStore().place_id_counts()}", file=sys.stderr)
        except RuntimeError as e:
            print(f"Google-Kennungen nicht prüfbar: {e}", file=sys.stderr)
        stats = selection_stats(SupabaseStore().restaurants_for_refresh())
        print(f"Statistik: {stats}", file=sys.stderr)
        try:
            missing = SupabaseStore().texts_without_english(10_000_000)
            print(f"Ohne Englisch: {len(missing['names'])} Gerichtnamen, "
                  f"{len(missing['specials'])} Angebote", file=sys.stderr)
        except RuntimeError as e:
            print(f"Englisch nicht prüfbar: {e}", file=sys.stderr)
        return 0
    if args.suche_name:
        store = SupabaseStore()
        rows = store.find_by_name(args.suche_name)
        for r in rows:
            print(f"{r['name']} [{r['id']}] | {r['address']} | {r['lat']:.5f},{r['lng']:.5f} | {r['website']} | "
                  f"geprüft {r['checked_at']} | Seiten {list((r.get('fingerprint') or {}))}", file=sys.stderr)
            print(f"     Öffnungszeiten OSM: {r.get('hours') or 'unbekannt'} | Webseite: {r.get('web_hours')}",
                  file=sys.stderr)
            for d in sorted(store.dishes_of(r["id"]), key=lambda d: d["price"]):
                extra = {k: d.get(k) for k in ("special", "days", "from", "to",
                                               "validFrom", "validTo", "source") if d.get(k)}
                print(f"     {d['price']:6.2f} €  {d['name']} [{d['category']}] {extra or ''}", file=sys.stderr)
        print(f"{len(rows)} Lokale gefunden", file=sys.stderr)
        total, unknown, unsearched = store.count_without_hours_detail()
        print(f"Insgesamt {total} Lokale mit Gerichten, davon {unknown} ohne bekannte Öffnungszeiten "
              f"({unsearched} Webseiten noch nicht danach durchsucht)", file=sys.stderr)
        queue = store.restaurants_needing_hours(20000)
        print(f"Warteschlange Öffnungszeiten-Nachtrag: {len(queue)} Lokale", file=sys.stderr)
        for r in rows:
            if any(q["id"] == r["id"] for q in queue):
                print(f"     {r['name']} steht in der Warteschlange (Platz "
                      f"{[q['id'] for q in queue].index(r['id']) + 1})", file=sys.stderr)
        from .osm import search_osm
        hits = search_osm(args.suche_name, store.regions())
        for el in hits:
            t = el.get("tags", {})
            lat = el.get("lat") or el.get("center", {}).get("lat")
            lng = el.get("lon") or el.get("center", {}).get("lon")
            print(f"OSM osm-{el['type']}-{el['id']} | {t.get('name', '-')} | "
                  f"{t.get('amenity') or t.get('shop') or t.get('building') or '-'} | "
                  f"{t.get('addr:street', '')} {t.get('addr:housenumber', '')} | {lat},{lng} | "
                  f"{t.get('website') or t.get('contact:website') or 'keine Webseite'}", file=sys.stderr)
        print(f"{len(hits)} Treffer in OpenStreetMap", file=sys.stderr)
        return 0
    if args.zeiten_12h == "vergleichen":
        from .zeiten_vergleich import run as run_zeiten_vergleich
        run_zeiten_vergleich(SupabaseStore())
        return 0
    if args.zeiten_12h == "texte_pruefen":
        from .zeiten_text import clean_up
        clean_up(SupabaseStore())
        return 0
    if args.zeiten_12h in ("texte_probe", "texte_lesen"):
        from .extract import GeminiExtractor
        from .zeiten_text import PROBE_COUNT, run as run_zeiten_text
        run_zeiten_text(SupabaseStore(), GeminiExtractor(),
                        probe=PROBE_COUNT if args.zeiten_12h == "texte_probe" else 0)
        return 0
    if args.zeiten_12h:
        from .website_hours import looks_like_12h_misread
        store = SupabaseStore()
        rows = store.all_web_hours()
        bad = [r for r in rows if looks_like_12h_misread(r["web_hours"])]
        print(f"{len(rows)} Lokale mit Webseiten-Zeiten, {len(bad)} sehen nach AM/PM-Lesefehler aus",
              file=sys.stderr)
        for r in bad[:60]:
            print(f"  {r['id']} | {r['name']} | {r['web_hours']}", file=sys.stderr)
        if args.zeiten_12h == "zuruecksetzen" and bad:
            store.clear_web_hours([r["id"] for r in bad])
            print(f"{len(bad)} zurückgesetzt: der tägliche Öffnungszeiten-Nachtrag liest sie neu",
                  file=sys.stderr)
        return 0
    if args.pruef_ort.strip().lower() == "kandidaten":  # gefundene Webseiten Lokalen zuordnen
        from .kandidaten import run as run_kandidaten
        run_kandidaten(SupabaseStore(), PoliteFetcher())
        return 0
    if args.pruef_ort.strip().lower() in ("eiscafes", "eiscafes,entfernen"):  # zeigen bzw. löschen
        from .eiscafe import clean_up
        clean_up(SupabaseStore(), delete=args.pruef_ort.strip().lower().endswith("entfernen"))
        return 0
    if args.pruef_ort.strip().lower() in ("positionen", "positionen,berichtigen"):  # falsche Standorte
        from .positionen import fix_stored
        fix_stored(SupabaseStore(), save=args.pruef_ort.strip().lower().endswith("berichtigen"))
        return 0
    if args.pruef_ort.strip().lower() == "links,entfernen":  # Webadressen, die nicht mehr dem Lokal gehören
        from .osm import is_foreign_website
        store = SupabaseStore()
        bad = [r for r in store.restaurants_for_refresh() if is_foreign_website(r["id"], r["website"])]
        for r in bad:
            store.clear_website(r["id"])
            print(f"  Link entfernt: {r['name']} ({r['id']}), {r['website']}", file=sys.stderr)
        print(f"{len(bad)} Links entfernt", file=sys.stderr)
        return 0
    if args.pruef_ort.strip().startswith("doppelt,"):  # doppelte Lokale löschen: doppelt,weg=bleibt,…
        from .doppelt import remove_stored
        remove_stored(SupabaseStore(), args.pruef_ort.strip().split(",")[1:])
        return 0
    if args.pruef_ort.strip().lower() in ("gekuerzt", "gekuerzt,zuruecksetzen"):
        from .refresh import reset_shortened
        entries = json.loads((Path(__file__).parent / "gekuerzte_karten.json").read_text(encoding="utf-8"))
        reset_shortened(SupabaseStore(), entries, reset=args.pruef_ort.strip().lower().endswith("zuruecksetzen"))
        return 0
    if args.pruef_ort.strip().lower().startswith("fotos"):  # Foto-Karten zählen, z. B. "fotos,1500"
        from .refresh import count_photo_menus
        size = args.pruef_ort.partition(",")[2].strip()
        count_photo_menus(SupabaseStore(), int(size) if size else 1500)
        return 0
    if args.pruef_ort:
        from .pruef_ort import report
        parts = [float(x) for x in args.pruef_ort.split(",")]
        radius = min(int(parts[2]) if len(parts) > 2 else 1500, 10000)  # optional: Radius in m
        store = SupabaseStore()
        report(parts[0], parts[1], radius, store)
        from .pruef_ort import db_report
        db_report(parts[0], parts[1], radius, store)
        return 0
    if args.test_url:
        from . import fetch as _fetch
        _fetch.VERBOSE = True
        fetcher, extractor = PoliteFetcher(), build_extractor()
        for src in collect_menu_sources(args.test_url, fetcher):
            text = src.text if src.kind == "html" else (
                f"<{len(src.images)} Fotos>" if src.kind == "images" else
                f"<PDF {len(src.data)} Bytes>\n" + source_text(src))
            print(f"--- {src.kind} {src.url} ({len(text)} Zeichen)\n{text[:8000]}", file=sys.stderr)
            if src.kind == "html":
                print("Preiszeilen: " + " | ".join(price_lines(text)[:80]), file=sys.stderr)
            dishes = extractor.extract(src)
            print(f"=> {len(dishes)} Gerichte:", file=sys.stderr)
            for d in dishes[:40]:
                extra = {k: v for k, v in d.items() if k not in ("name", "price") and v}
                print(f"   {d['price']:6.2f} €  {d['name']}  {extra}", file=sys.stderr)
        print(f"=> Öffnungszeiten laut Webseite: {hours_from_website(args.test_url, fetcher, extractor, verbose=True)}",
              file=sys.stderr)
        return 0
    if args.translate:
        from .translate import run_translate
        if args.translate_max_cost_usd > 0:
            from .kategorie import GeminiChat
            ai = GeminiChat(args.translate_max_cost_usd)
            run_translate(SupabaseStore(), args.translate, ai)
            print(f"Übersetzen: Kosten ca. {ai.cost_usd:.2f} $", file=sys.stderr)
            return 0
        return run_translate(SupabaseStore(), args.translate)
    if args.classify:
        from .kategorie import GeminiChat, run_classify
        ai = GeminiChat(args.classify_max_cost_usd) if args.classify_max_cost_usd > 0 else None
        return run_classify(SupabaseStore(), args.classify, ai)
    if args.hours_backfill:
        return run_hours_backfill(args)
    if args.bulk:
        return run_bulk(args)
    if args.refresh:
        if args.recheck_empty:
            start, end = args.recheck_empty.split("/")
            n = SupabaseStore().recheck_empty_between(start.strip(), end.strip())
            print(f"{n} Lokale ohne Gerichte werden neu ausgewertet", file=sys.stderr)
        if args.recheck_all_empty:
            n = SupabaseStore().recheck_empty_between("2000-01-01T00:00:00Z", "2100-01-01T00:00:00Z",
                                                      keep_fingerprint=True)
            print(f"{n} Lokale ohne Gerichte werden bald neu abgerufen (KI nur bei neuen Preisen)",
                  file=sys.stderr)
        from .refresh import run_refresh
        keep = None
        if args.nur_neue_overture:
            from .overture import new_in_regions
            keep = new_in_regions(args.nur_neue_overture, SupabaseStore().regions())
        extractor = build_extractor()
        if args.paid_usd:
            from .extract import GeminiExtractor
            extractor = CostCapped(GeminiExtractor(), args.paid_usd)
            print(f"Bezahlte Gemini-KI, Kostendeckel {args.paid_usd:.2f} $", file=sys.stderr)
            if not args.only_rerun and not args.nur_neue_overture \
                    and not args.only_scans and not args.only_photos:
                n = run_nachtrag(SupabaseStore(), PoliteFetcher(), extractor, args.max_per_restaurant)
                print(f"Webseiten-Nachtrag: {n} Lokale neu", file=sys.stderr)
        run_refresh(SupabaseStore(), extractor, workers=args.workers,
                    max_minutes=args.refresh_minutes, max_ai_calls=args.refresh_ai_calls,
                    max_per_restaurant=args.max_per_restaurant, stop_without_ai=bool(args.paid_usd),
                    only_rerun=args.only_rerun, keep=keep, only_scans=args.only_scans,
                    only_photos=args.only_photos)
        if args.paid_usd:
            print(f"Kosten ca. {extractor.cost_usd:.2f} $", file=sys.stderr)
        return 0
    if args.supabase or args.chains:
        return run_supabase(args)

    previous = load_previous(args.out)
    cache: dict = previous.get("cache", {})  # restaurant_id -> {url: fingerprint, dishes: [...]}

    restaurants = fetch_restaurants(args.lat, args.lng, args.radius)
    print(f"{len(restaurants)} Lokale in OpenStreetMap gefunden", file=sys.stderr)

    fetcher = PoliteFetcher()
    extractor = build_extractor()
    dist2 = by_distance(args.lat, args.lng)

    # Nächste zuerst; noch nie geprüfte Lokale vor bereits bekannten,
    # damit sich das Gebiet von innen nach außen füllt.
    candidates = sorted((r for r in restaurants if r["website"]),
                        key=lambda r: (r["id"] in cache, dist2(r)))
    with_site = candidates[: args.limit]
    ai_calls = 0
    for i, r in enumerate(with_site, 1):
        print(f"[{i}/{len(with_site)}] {r['name']} – {r['website']}", file=sys.stderr)
        entry = cache.get(r["id"], {"fingerprints": {}, "dishes": []})
        try:
            prints, dishes, calls = crawl_restaurant(r, fetcher, extractor, entry["fingerprints"])
        except QuotaExhausted as e:
            print(f"KI-Kontingent aufgebraucht: {e}", file=sys.stderr)
            break
        except ExtractionFailed:
            continue
        ai_calls += calls
        if dishes is None:
            continue
        cache[r["id"]] = {"fingerprints": prints, "dishes": dishes,
                          "checked": date.today().isoformat()}

    out_restaurants, out_dishes = [], []
    for r in restaurants:
        entry = cache.get(r["id"])
        if not entry or not entry["dishes"]:
            continue
        out_restaurants.append({k: r[k] for k in
                                ("id", "name", "lat", "lng", "address", "phone", "website", "hours")})
        for d in keep_cheapest(entry["dishes"], args.max_per_restaurant):
            out_dishes.append({"restaurantId": r["id"], **d, "checked": entry.get("checked", "")})

    result = {
        "hinweis": "Automatisch aus Restaurant-Webseiten extrahiert. Preise ohne Gewähr. "
                   "Restaurantdaten © OpenStreetMap-Mitwirkende (ODbL).",
        "stand": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "restaurants": out_restaurants,
        "dishes": out_dishes,
        "cache": cache,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.app_out:
        app_data = {k: v for k, v in result.items() if k != "cache"}
        args.app_out.write_text(json.dumps(app_data, ensure_ascii=False), encoding="utf-8")
    print(f"Fertig: {len(out_restaurants)} Restaurants, {len(out_dishes)} Gerichte, "
          f"{ai_calls} KI-Aufrufe -> {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

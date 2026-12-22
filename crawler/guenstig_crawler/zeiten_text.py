"""Öffnungszeiten, die nur als Text auf der Webseite stehen, per KI lesen.

Betrifft Lokale mit OSM-Zeiten: die OSM-Zeiten sind oft veraltet, die Webseite
hat aber keine maschinenlesbaren Zeiten (22.12.2026: 2.213 Lokale). Der erste
Durchgang läuft einmalig mit bezahlter Gemini-KI und Kostendeckel (Michael,
22.12.2026). Danach fragt der tägliche Nachtrag die Gratis-KI nur noch, wenn
sich der Text geändert hat (web_hours_text = "neu", gesetzt beim Auffrischen).
"""
from __future__ import annotations

import hashlib
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .extract import QuotaExhausted
from .fetch import PoliteFetcher, _with_browser_if_needed
from .osm import EXTRA_WEBSITES
from .website_hours import read_hours, usable_schema_hours
from .zeiten_vergleich import _format, _open_minutes, compare_hours, comparable

NEW_TEXT = "neu"
MAX_USD = 7.0
PROBE_COUNT = 40

_TOKEN = re.compile(r"\b(?:mo|di|mi|do|fr|sa|so|(?:mon|diens|donners|frei|sams|sonn)tags?|mittwochs?|sonnabends?)\b|\d{1,2}(?:[:.]\d{2})?|ruhetag|geschlossen", re.I)
_CLOCK = re.compile(r"(?<!\d)(\d{1,2})(?:\s?[:.]\s?(\d{2}))?(?!\d)\s*([ap]\.?\s?m\b)?", re.I)
# Mehrere Standorte oder Saison-Zeiten: unklar, was gerade gilt
_UNCLEAR = re.compile(r"sommer|winter|saison|januar|februar|märz|april|\bmai\b|juni|juli|august|"
                      r"september|oktober|november|dezember|filiale|standorte", re.I)
# Nur Liefer- oder Mittagszeiten, keine Öffnungszeiten (Probe 22.12.2026: Sushi For
# You Berlin, Mittagsangebot 11–15 Uhr als Öffnungszeit gelesen)
_OTHER_TIMES = re.compile(r"liefer|mittag|lunch|angebot|buffet|brunch|küche|kitchen", re.I)
_OPENING = re.compile(r"öffnungszeit|oeffnungszeit|geöffnet|ruhetag|opening|\bopen\b", re.I)


def is_unclear(snippet: str) -> bool:
    return bool(_UNCLEAR.search(snippet) or (_OTHER_TIMES.search(snippet) and not _OPENING.search(snippet)))


def text_print(snippet: str) -> str:
    """Fingerabdruck nur über Wochentage und Zahlen: andere Wörter dürfen sich ändern."""
    tokens = [t.lower() for t in _TOKEN.findall(snippet)]
    return hashlib.sha256(" ".join(tokens).encode()).hexdigest()[:20] if tokens else ""


def _times_in(snippet: str) -> set[int]:
    """Alle Uhrzeiten (Minuten seit Mitternacht), die im Text stehen könnten."""
    found: set[int] = set()
    for h, m, ampm in _CLOCK.findall(snippet):
        h, m = int(h), int(m or 0)
        if h > 24 or m > 59:
            continue
        if ampm:
            h = h % 12 + (12 if ampm.lower().startswith("p") else 0)
        found.add((h % 24) * 60 + m)
    if re.search(r"mitternacht", snippet, re.I):
        found.add(0)
    return found


def check_hours(hours: dict, snippet: str) -> dict:
    """KI-Ergebnis prüfen: glaubwürdig, und jede Uhrzeit steht wirklich im Text
    (sonst erfindet die KI z. B. ein Ende zu "ab 17 Uhr")."""
    clean = usable_schema_hours(hours)
    known = _times_in(snippet)
    for ranges in clean.values():
        for value in (x for r in ranges for x in r):
            if int(value[:2]) * 60 + int(value[3:]) not in known:
                return {}
    return clean


def too_different(osm: dict, web: dict) -> bool:
    """Fehlen gegenüber OSM zwei oder mehr Tage oder über die Hälfte der Zeit, hat die
    KI meist nur einen Teil gelesen (Lauf vom 22.12.2026: milja und schäfa nur Sa/So,
    Hard Rock Cafe Köln ohne Fr/Sa). Dann lieber OSM, sonst fehlt ein offenes Lokal."""
    lost = compare_hours(osm, web).get("zuviel", [])
    ours, theirs = (sum(len(_open_minutes(r)) for r in h.values()) for h in (osm, web))
    return len(lost) >= 2 or theirs < ours / 2


def clean_up(store) -> int:
    """Schon gespeicherte Text-Zeiten nachträglich prüfen (ohne KI, ohne Webseiten):
    unglaubwürdige löschen, dann gelten wieder die OSM-Zeiten."""
    count = 0
    for r in store.restaurants_with_osm_hours():
        text, web = r.get("web_hours_text"), r.get("web_hours")
        if not text or not web or not too_different(r["hours"], web):
            continue
        store.save_text_hours(r["id"], None, text)
        count += 1
        print(f"ZURÜCK | {r['id']} | {r['name']} | OSM: {_format(r['hours'])} | Webseite: {_format(web)}",
              file=sys.stderr)
    print(f"Text-Zeiten geprüft: {count} Lokale zurück auf OSM", file=sys.stderr)
    return count


def read_page(website: str, fetcher) -> tuple[dict | None, str]:
    website = website.strip().split()[0]
    if not website.startswith("http"):
        website = "https://" + website
    home = fetcher.get(website)
    if home is None:
        return None, ""
    if "html" not in home.headers.get("Content-Type", "text/html"):
        return {}, ""
    # wie beim Auffrischen, damit der Fingerabdruck des Textes derselbe ist
    return read_hours(_with_browser_if_needed(home.url, home.text)[0], home.url, fetcher)


def run(store, extractor, *, probe: int = 0, only_changed: bool = False, limit: int = 0,
        max_usd: float = MAX_USD, max_minutes: float = 150, workers: int = 8,
        fetcher_factory=PoliteFetcher) -> dict:
    """probe: so viele Lokale lesen und nur zeigen, nichts speichern.
    only_changed: nur Lokale mit geändertem Text (täglicher Nachtrag, Gratis-KI)."""
    stats = {"gelesen": 0, "unklar": 0, "schema": 0, "kein_text": 0, "offline": 0, "fehler": 0,
             "gleich": 0, "anderer_tag": 0, "nur_uhrzeit": 0}
    if not probe and not store.has_text_column():
        if not only_changed:
            print("Spalte web_hours_text fehlt: bitte zuerst supabase/webseiten_zeiten_text.sql "
                  "in Supabase ausführen. Nichts gelesen, keine Kosten.", file=sys.stderr)
        return stats
    rows = comparable(store.restaurants_with_osm_hours())
    if only_changed:
        rows = [r for r in rows if r.get("web_hours_text") == NEW_TEXT]
    else:  # schon gelesene auslassen: ein abgebrochener Lauf lässt sich fortsetzen
        rows = [r for r in rows if not r.get("web_hours_text") and not r.get("web_hours")]
    rows = [r for r in rows if not (EXTRA_WEBSITES.get(r["id"]) or {}).get("opening_hours")]
    if probe:
        random.Random(22).shuffle(rows)
        rows = rows[: probe * 2]  # nicht jede Webseite hat Zeiten im Text
    if limit:
        rows = rows[:limit]
    print(f"Zeiten aus Text: {len(rows)} Lokale" + (" (Probe, speichert nichts)" if probe else ""), file=sys.stderr)
    deadline = time.monotonic() + max_minutes * 60
    local, stop, lock, asked = threading.local(), threading.Event(), threading.Lock(), [0]

    def halt(reason: str) -> None:
        if not stop.is_set():
            stop.set()
            print(f"Zeiten aus Text: {reason}, Rest später", file=sys.stderr)

    def work(r: dict):
        if stop.is_set():
            return None
        if time.monotonic() > deadline:
            return halt("Zeitlimit erreicht")
        if not hasattr(local, "fetcher"):
            local.fetcher = fetcher_factory()
        try:
            schema, snippet = read_page(r["website"], local.fetcher)
            if schema is None:
                return r, "offline", {}, ""
            if schema:
                return r, "schema", {}, ""  # übernimmt das Auffrischen
            if not snippet:
                if only_changed:
                    store.save_text_hours(r["id"], None, None)
                return r, "kein_text", {}, ""
            if is_unclear(snippet):  # spart auch den KI-Aufruf
                if not probe:
                    store.save_text_hours(r["id"], None, text_print(snippet))
                return r, "unklar", {}, snippet
            with lock:
                if getattr(extractor, "cost_usd", 0) >= max_usd:
                    return halt(f"Kostendeckel {max_usd:.2f} $ erreicht")
                if probe and asked[0] >= probe:
                    return None
                asked[0] += 1
            hours = check_hours(extractor.extract_hours(snippet), snippet)
            if hours and too_different(r["hours"], hours):
                hours = {}
            if not probe:
                store.save_text_hours(r["id"], hours, text_print(snippet))
            return r, "gelesen" if hours else "unklar", hours, snippet
        except QuotaExhausted as e:
            return halt(f"KI-Guthaben/Kontingent leer ({e})")
        except Exception as e:  # noqa: BLE001 – ein Lokal darf den Lauf nicht stoppen
            print(f"  {r['name']}: Fehler {e}", file=sys.stderr)
            return r, "fehler", {}, ""

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in as_completed([pool.submit(work, r) for r in rows]):
            if not fut.result():
                continue
            r, status, hours, snippet = fut.result()
            stats[status] += 1
            diff = compare_hours(r["hours"], hours) if hours else {}
            if hours:
                stats["gleich" if not diff else "anderer_tag" if "fehlt" in diff or "zuviel" in diff
                      else "nur_uhrzeit"] += 1
            if probe and snippet or diff:
                print(f"TEXT | {r['id']} | {r['name']} | {r['address']} | {r['website']} | {diff or status} | "
                      f"OSM: {_format(r['hours'])} | Webseite: {_format(hours)}"
                      + (f" | Auszug: {' / '.join(snippet.splitlines())[:900]}" if probe else ""), file=sys.stderr)
    print(f"Zeiten aus Text fertig: {stats}, Kosten ca. {getattr(extractor, 'cost_usd', 0):.3f} $", file=sys.stderr)
    return stats

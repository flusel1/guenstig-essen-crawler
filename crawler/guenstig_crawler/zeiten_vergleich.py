"""Öffnungszeiten aus OpenStreetMap mit denen auf der Webseite vergleichen.

Die App zeigt die OSM-Zeiten, sobald es welche gibt. Sind sie falsch, fällt das
sonst nie auf (Maya Coffee & More, Gröbenzell, 22.12.2026: OSM sagte Montag
offen und Dienstag zu, die Webseite umgekehrt).

Speichert nichts und fragt keine KI: verglichen wird nur, was die Webseite
maschinenlesbar angibt (schema.org). Stehen die Zeiten nur im Text, wird das
Lokal bloß gezählt.
"""
from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .fetch import PoliteFetcher, site_key
from .osm import CHAINS
from .website_hours import find_hours_link, hours_from_jsonld, hours_snippet

DAY_NAMES = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
TOLERANCE_MIN = 30  # so viele Minuten Unterschied am Tag gelten noch als gleich


def _open_minutes(ranges: list[list[str]]) -> set[int]:
    """Alle geöffneten Minuten seit Tagesbeginn, nach Mitternacht ab 1440."""
    result: set[int] = set()
    for f, t in ranges:
        a, b = (int(x[:2]) * 60 + int(x[3:]) for x in (f, t))
        if a == b:
            continue  # "00:00–00:00" steht bei schema.org meist für geschlossen
        result.update(range(a, b if b > a else b + 1440))
    return result


def compare_hours(osm: dict, web: dict) -> dict[str, list[int]]:
    """Wochentage mit Unterschied: "fehlt" = laut Webseite offen, bei uns zu;
    "zuviel" = bei uns offen, laut Webseite zu; "uhrzeit" = andere Zeiten."""
    diff: dict[str, list[int]] = {"fehlt": [], "zuviel": [], "uhrzeit": []}
    for day in range(1, 8):
        ours, theirs = (_open_minutes(h.get(str(day)) or []) for h in (osm, web))
        if theirs and not ours:
            diff["fehlt"].append(day)
        elif ours and not theirs:
            diff["zuviel"].append(day)
        elif len(ours ^ theirs) > TOLERANCE_MIN:
            diff["uhrzeit"].append(day)
    return {k: v for k, v in diff.items() if v}


def read_website(website: str, fetcher) -> tuple[str, dict]:
    """(Ergebnis, Zeiten): "gelesen", "nur_text", "keine" oder "offline"."""
    website = website.strip().split()[0]
    if not website.startswith("http"):
        website = "https://" + website
    home = fetcher.get(website)
    if home is None:
        return "offline", {}
    pages, only_text = [home], False
    link = None
    if "html" in home.headers.get("Content-Type", "text/html"):
        link = find_hours_link(home.text, home.url)
    while pages:
        page = pages.pop()
        if page is not None and "html" in page.headers.get("Content-Type", "text/html"):
            hours = hours_from_jsonld(page.text)
            if any(_open_minutes(r) for r in hours.values()):
                return "gelesen", hours
            only_text = only_text or bool(hours_snippet(page.text))
        if link:
            pages, link = [fetcher.get(link)], None
    return ("nur_text" if only_text else "keine"), {}


def _format(hours: dict) -> str:
    return "; ".join(f"{DAY_NAMES[int(d) - 1]} " + ",".join(f"{f}-{t}" for f, t in hours[d])
                     for d in sorted(hours))


def comparable(rows: list[dict]) -> list[dict]:
    """Ohne Ketten und Filialen mit gemeinsamer Webseite: deren Zeiten lassen
    sich keinem einzelnen Lokal zuordnen."""
    count: dict[str, int] = {}
    for r in rows:
        count[site_key(r["website"])] = count.get(site_key(r["website"]), 0) + 1
    chains = tuple(site_key(c["website"]) for c in CHAINS.values())
    return [r for r in rows if count[site_key(r["website"])] == 1
            and not site_key(r["website"]).startswith(chains)]


def run(store, *, workers: int = 32, max_minutes: float = 120, fetcher_factory=PoliteFetcher) -> dict:
    rows = store.restaurants_with_osm_hours()
    todo = comparable(rows)
    print(f"Zeiten-Vergleich: {len(rows)} Lokale mit Gerichten, OSM-Zeiten und Webseite, "
          f"davon {len(rows) - len(todo)} Filialen mit gemeinsamer Webseite (nicht vergleichbar)",
          file=sys.stderr)
    stats = {"gelesen": 0, "nur_text": 0, "keine": 0, "offline": 0, "fehler": 0, "zeitlimit": 0,
             "gleich": 0, "anderer_tag": 0, "nur_uhrzeit": 0}
    deadline = time.monotonic() + max_minutes * 60
    local = threading.local()
    found: list[tuple[bool, str, str]] = []

    def work(r: dict) -> tuple[dict, str, dict]:
        if time.monotonic() > deadline:
            return r, "zeitlimit", {}
        if not hasattr(local, "fetcher"):
            local.fetcher = fetcher_factory()
        try:
            return (r, *read_website(r["website"], local.fetcher))
        except Exception as e:  # noqa: BLE001 – eine Webseite darf den Lauf nicht stoppen
            print(f"  {r['name']}: Fehler {e}", file=sys.stderr)
            return r, "fehler", {}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, fut in enumerate(as_completed([pool.submit(work, r) for r in todo]), 1):
            r, status, web = fut.result()
            stats[status] += 1
            if i % 500 == 0:
                print(f"  {i}/{len(todo)} geprüft", file=sys.stderr, flush=True)
            if status != "gelesen":
                continue
            diff = compare_hours(r["hours"], web)
            if not diff:
                stats["gleich"] += 1
                continue
            wrong_day = "fehlt" in diff or "zuviel" in diff
            stats["anderer_tag" if wrong_day else "nur_uhrzeit"] += 1
            what = ", ".join(f"{k} {'/'.join(DAY_NAMES[d - 1] for d in v)}" for k, v in diff.items())
            found.append((not wrong_day, r["name"],
                          f"ABWEICHUNG | {r['id']} | {r['name']} | {r['address']} | {r['website']} | {what} | "
                          f"OSM: {_format(r['hours'])} | Webseite: {_format(web)}"))
    for _, _, line in sorted(found):
        print(line, file=sys.stderr)
    print(f"Zeiten-Vergleich fertig: {stats}", file=sys.stderr)
    return stats

"""Öffnungszeiten von der Webseite eines Lokals holen.

OpenStreetMap kennt bei vielen Lokalen keine Öffnungszeiten. Viele Webseiten
haben sie aber, entweder maschinenlesbar (schema.org/JSON-LD, kostet keine KI)
oder als Text, meist im Fußbereich oder auf einer Kontaktseite. Für den Text
schneiden wir nur einen kurzen Auszug rund um die Zeiten aus, den die KI dann
mit auswertet (wenige hundert Tokens).

Format wie bei OSM: {"1": [["11:00","22:00"]], ...} mit 1 = Montag.
"""
from __future__ import annotations

import json
import re

from bs4 import BeautifulSoup

from .opening_hours import parse_opening_hours

HOURS_LINK_WORDS = ("öffnungszeit", "oeffnungszeit", "kontakt", "contact", "anfahrt", "about", "über uns")
_KEYWORDS = re.compile(r"öffnungszeit|oeffnungszeit|geöffnet|opening|ruhetag|küchenzeit|"
                       r"montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|"
                       r"\b(mo|di|mi|do|fr|sa|so)\b", re.I)
_TIME = re.compile(r"\b([01]?\d|2[0-4])[:.]([0-5]\d)\b|\b([01]?\d|2[0-4])\s*(uhr|h)\b", re.I)
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_SNIPPET = 1500

_SCHEMA_DAYS = {"monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4,
                "friday": 5, "saturday": 6, "sunday": 7}


def _hhmm(value: str) -> str | None:
    m = re.match(r"^(\d{1,2}):(\d{2})", str(value or "").strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 24 or mi > 59:
        return None
    return f"{h % 24:02d}:{mi:02d}"


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def hours_from_jsonld(html: str) -> dict[str, list[list[str]]]:
    """Öffnungszeiten aus schema.org-Daten (JSON-LD) lesen, ganz ohne KI."""
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for node in _walk(data):
            spec = node.get("openingHoursSpecification")
            if spec:
                hours: dict[str, list[list[str]]] = {}
                for s in spec if isinstance(spec, list) else [spec]:
                    if not isinstance(s, dict):
                        continue
                    opens, closes = _hhmm(s.get("opens")), _hhmm(s.get("closes"))
                    days = s.get("dayOfWeek") or []
                    if not opens or not closes:
                        continue
                    for d in days if isinstance(days, list) else [days]:
                        key = str(d).rstrip("/").split("/")[-1].lower()
                        if key in _SCHEMA_DAYS:
                            hours.setdefault(str(_SCHEMA_DAYS[key]), []).append([opens, closes])
                if hours:
                    return hours
            oh = node.get("openingHours")
            if oh:
                text = "; ".join(oh) if isinstance(oh, list) else str(oh)
                hours = parse_opening_hours(text.replace(" ,", ","))
                if hours:
                    return hours
    return {}


def all_text(html: str) -> str:
    """Sichtbarer Text inkl. Kopf- und Fußbereich (dort stehen die Zeiten oft)."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    lines = (line.strip() for line in soup.get_text("\n").splitlines())
    return "\n".join(line for line in lines if line)


def hours_snippet(html: str) -> str:
    """Kurzen Textauszug rund um die Öffnungszeiten ausschneiden ("" = nichts gefunden)."""
    lines = all_text(html).splitlines()
    hits = [i for i, line in enumerate(lines)
            if _KEYWORDS.search(line) and (_TIME.search(line)
                                           or any(_TIME.search(x) for x in lines[i + 1:i + 3]))]
    if not hits:
        return ""
    keep: set[int] = set()
    for i in hits:
        keep.update(range(max(0, i - 2), min(len(lines), i + 4)))
    snippet = "\n".join(lines[i] for i in sorted(keep))
    return snippet[:MAX_SNIPPET]


def find_hours_link(html: str, base_url: str) -> str | None:
    """Link zu einer Seite wie "Öffnungszeiten" oder "Kontakt" auf derselben Webseite."""
    from urllib.parse import urljoin, urlparse

    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base_url).netloc
    best, best_score = None, 0
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"]).split("#")[0]
        if urlparse(url).netloc != host or url.lower().endswith(".pdf"):
            continue
        label = (a.get_text(" ") + " " + url).lower()
        score = sum(3 if w.startswith(("öffnung", "oeffnung")) else 1
                    for w in HOURS_LINK_WORDS if w in label)
        if score > best_score:
            best, best_score = url, score
    return best


def clean_hours(raw) -> dict[str, list[list[str]]]:
    """KI-Ausgabe [{"day": 1, "from": "11:00", "to": "22:00"}, ...] prüfen und umformen."""
    hours: dict[str, list[list[str]]] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            day = int(item.get("day"))
        except (TypeError, ValueError):
            continue
        f = _hhmm(item.get("from"))
        t = _hhmm(item.get("to"))
        if not (1 <= day <= 7) or not f or not t or not _HHMM.match(f) or f == t:
            continue
        ranges = hours.setdefault(str(day), [])
        if [f, t] not in ranges:
            ranges.append([f, t])
    for ranges in hours.values():
        ranges.sort()
    return hours

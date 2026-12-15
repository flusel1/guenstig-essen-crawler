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


_AMPM = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?(?::\d{2})?\s*([ap])\.?\s*m\.?$", re.I)


def _hhmm(value: str) -> str | None:
    """"17:00", "17:00:00", aber auch englisch "5:00 PM", "5 pm", "12:30 AM"
    in "HH:MM" (24 Stunden). Früher wurde "05:00 PM" als 05:00 gelesen
    (Michael, 2026-12-15: Ristorante Chalet Schifferstadt "05:00–09:00")."""
    text = str(value or "").strip()
    m = _AMPM.match(text)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if not 1 <= h <= 12 or mi > 59:
            return None
        h = h % 12 + (12 if m.group(3).lower() == "p" else 0)
        return f"{h:02d}:{mi:02d}"
    m = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", text)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 24 or mi > 59:
        return None
    return f"{h % 24:02d}:{mi:02d}"


def looks_like_12h_misread(hours: dict) -> bool:
    """Gespeicherte Webseiten-Zeiten, die nach dem alten AM/PM-Fehler aussehen
    ("5:00 PM" wurde 05:00). Bewusst vorsichtig, Bars bis 2 Uhr bleiben:
    - Beginn zwischen 01:00 und 05:59 (5 PM–9 PM wurde 05:00–09:00),
    - gleicher Beginn und Ende außer 00:00 (11 AM–11 PM wurde 11:00–11:00),
    - über Mitternacht bis 06 Uhr oder später, oder bis 04 Uhr oder später
      bei Beginn vor 12 Uhr (Café 8 AM–6 PM wurde 08:00–06:00)."""
    for ranges in (hours or {}).values():
        for f, t in ranges:
            fh, th = int(f[:2]), int(t[:2])
            if 1 <= fh <= 5 or (f == t and f != "00:00"):
                return True
            if t < f and (th >= 6 or (th >= 4 and fh < 12)):
                return True
    return False

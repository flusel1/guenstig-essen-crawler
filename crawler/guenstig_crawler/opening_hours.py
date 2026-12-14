"""Einfacher Parser für OpenStreetMap-Öffnungszeiten.

Unterstützt die häufigsten Formen, z. B.
  "Mo-Fr 11:00-22:00; Sa 12:00-23:00"
  "Mo-Sa 11:30-14:30,17:30-22:30; Su off"
  "24/7"
Alles, was nicht verstanden wird, ergibt ein leeres Ergebnis (= unbekannt).
Rückgabe im App-Format: {"1": [["11:00","22:00"]], ...} mit 1 = Montag.
"""
from __future__ import annotations

import re

DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
_TIME = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})\+?$")


def _expand_days(spec: str) -> list[int] | None:
    result: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            if a not in DAYS or b not in DAYS:
                return None
            i, j = DAYS.index(a), DAYS.index(b)
            idx = list(range(i, j + 1)) if i <= j else list(range(i, 7)) + list(range(0, j + 1))
            result.extend(d + 1 for d in idx)
        elif part in DAYS:
            result.append(DAYS.index(part) + 1)
        else:
            return None
    return result


def _parse_times(spec: str) -> list[list[str]] | None:
    ranges = []
    for part in spec.split(","):
        m = _TIME.match(part.strip())
        if not m:
            return None
        h1, m1, h2, m2 = (int(x) for x in m.groups())
        ranges.append([f"{h1:02d}:{m1:02d}", f"{h2 % 24:02d}:{m2:02d}"])
    return ranges


def parse_opening_hours(raw: str) -> dict[str, list[list[str]]]:
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw == "24/7":
        return {str(d): [["00:00", "23:59"]] for d in range(1, 8)}
    hours: dict[str, list[list[str]]] = {}
    for rule in raw.split(";"):
        rule = rule.strip()
        if not rule:
            continue
        if rule.startswith("PH"):
            continue  # Feiertage ignorieren wir im ersten Schritt
        parts = rule.split(None, 1)
        if len(parts) == 1:
            # Nur Zeiten ohne Tage = jeden Tag
            days, times = list(range(1, 8)), parts[0]
        else:
            days = _expand_days(parts[0])
            times = parts[1].strip()
            if days is None:
                return {}
        if times in ("off", "closed"):
            for d in days:
                hours.pop(str(d), None)
            continue
        ranges = _parse_times(times)
        if ranges is None:
            return {}
        for d in days:
            hours[str(d)] = ranges
    return hours

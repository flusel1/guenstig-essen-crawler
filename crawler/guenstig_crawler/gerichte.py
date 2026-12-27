"""Stehen die gespeicherten Gerichte noch auf der Webseite? (ohne KI)

Der Fingerabdruck (fetch.price_lines) sieht nur Zeilen mit Preis. Steht der Preis
in einer eigenen Zeile und wechselt nur das Gericht ("Gulasch" zu "Schnitzel",
wieder 9,90 €), bleibt er gleich. So blieben am 25.12.2026 geschätzt 100
Webseiten auf einem alten Mittagsmenü stehen, auch abgelaufene Wochenkarten.
Deshalb zusätzlich: Fehlt ein gespeichertes Gericht im Text, liest die KI neu.

Manche Namen stehen nie wörtlich da, weil die KI sie übersetzt oder umformuliert.
Damit solche Seiten nicht täglich neu gelesen werden, merkt sich der Fingerabdruck
nach dem Lesen, welche Namen schon da fehlten ("p:<Hash>|weg:<Kürzel>,<Kürzel>").
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

from .fetch import MARK, MenuSource, has_prices


def _plain(text: str) -> str:
    """Klein geschrieben, ohne Akzente ("Ćevapčići" = "cevapcici") und ohne Silbentrennung."""
    text = re.sub(r"-[ \t]*\n\s*", "", text.replace("\u00ad", ""))
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def missing_dishes(names: list[str], text: str) -> set[str]:
    """Kürzel der Gerichte, von deren Namen mindestens die Hälfte der Wörter
    (ab 4 Buchstaben, ohne Zusätze in Klammern) nicht im Text steht."""
    page = _plain(text)
    missing = set()
    for name in names:
        key = _plain(re.sub(r"\([^)]*\)", " ", name))
        words = set(re.findall(r"[^\W\d_]{4,}", key))
        if words and 2 * sum(w not in page for w in words) >= len(words):
            missing.add(hashlib.sha256(" ".join(key.split()).encode()).hexdigest()[:8])
    return missing


def checkable(source: MenuSource) -> bool:
    """PDFs und Fotos werden als ganze Datei verglichen, dort gibt es die Lücke nicht."""
    return source.kind == "html" and has_prices(source.text)


def menu_switched(source: MenuSource, names: list[str], old_print: str | None) -> bool:
    """Fehlt ein Gericht, das beim letzten Lesen noch auf der Seite stand?"""
    if not checkable(source):
        return False
    known = set((old_print or "").partition(MARK)[2].split(","))
    return bool(missing_dishes(names, source.text) - known)


def read_too_little(source: MenuSource, names: list[str], found: list[str]) -> bool:
    """Fand die KI nicht einmal halb so viele Gerichte, wie von den alten noch auf der
    Seite stehen? Bei gleichen Preisen hat sie dann etwas übersehen (Fall Shirley's
    Submarine Sandwiches, 26.12.2026: 0 statt 30, beim nächsten Lesen wieder 35)."""
    still_there = sum(not missing_dishes([n], source.text) for n in names)
    return 2 * len(found) < still_there


def print_with_mark(source: MenuSource, names: list[str]) -> str:
    """Fingerabdruck nach dem Lesen, samt den Namen, die nicht wörtlich dastehen."""
    missing = missing_dishes(names, source.text) if checkable(source) else set()
    return source.price_fingerprint + (MARK + ",".join(sorted(missing)) if missing else "")


def kept_print(source: MenuSource, old: str | None) -> str:
    """Unveränderte Seite: gespeicherten Fingerabdruck samt Merkern behalten."""
    return old if old and old.startswith("p:") and source.same_as(old) else source.price_fingerprint

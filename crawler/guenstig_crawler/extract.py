"""Gerichte und Preise mit Google Gemini (Free Tier) aus Speisekarten extrahieren."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date

import requests

from .fetch import MenuSource, trim_to_prices
from .website_hours import clean_hours

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
FREE_GEMINI_MODELS = [DEFAULT_MODEL, "gemini-3.1-flash-lite"]
MAX_TEXT_CHARS = 30_000

PROMPT = """Du bekommst den Inhalt einer Restaurant-Webseite oder Speisekarte.
Heute ist {today} ({weekday}).
Extrahiere alle SPEISEN mit Preis in Euro. Keine Getränke, keine Beilagen ohne
eigenen Preis, keine Gutscheine. Erfinde nichts: Gerichte ohne erkennbaren
Preis weglassen. Wenn es keine Speisekarte ist, gib eine leere Liste zurück.
Gib ALLE Hauptgerichte (inkl. Mittagstisch) von 6 bis einschließlich 16 Euro zurück,
dazu ALLE Angebote mit Wochentag, Uhrzeit oder Aktionszeitraum in diesem Preisbereich.
Teurere oder billigere Gerichte weglassen. Keine Beilagen, Vorspeisen, Desserts oder Getränke.
Bei Metzgereien und Bäckereien zählen nur fertige warme Gerichte (heiße Theke,
Mittagstisch, Wochenkarte, z. B. Gulasch, Schweinebraten, Eintopf mit Beilage)
als "Mittagstisch". Ware nach Gewicht oder Stück (Fleisch, Wurst, Brot, Gebäck,
Kuchen, belegte Semmeln) ist KEINE Speise: weglassen.

Für jedes Gericht:
- name: kurzer Name auf Deutsch, wie auf der Karte. Steht das Gericht unter einer
  Überschrift wie "Kleine Portionen", "Kinderteller", "Für unsere kleinen Gäste" oder
  "Seniorenteller", gehört das in Klammern zum Namen, z. B. "Cevapcici (kleine Portion)",
  "Schnitzel (Kinderteller)", "Schweinebraten (Seniorenteller)".
- price: Preis in Euro als Zahl (bei mehreren Größen den kleinsten; stehen zwei Preise
  für dieselbe Größe da, z. B. Normalpreis und reduzierter Online-Rabatt-Preis,
  nimm den normalen, höheren Preis)
- category: Hauptgericht, Mittagstisch, Vorspeise, Suppe, Salat, Snack, Beilage, Dessert, Brotzeit oder Sonstiges.
  Beilagen (Knödel, Pommes, Brotkorb, Brezn, Saucen) und Menüs für mehrere Personen sind KEIN Hauptgericht.
- vegetarian: true nur wenn klar vegetarisch oder vegan
- days: Wochentage als Zahlen 1=Montag bis 7=Sonntag, NUR wenn das Gericht nur an bestimmten Tagen gilt (z. B. "Dienstag Schnitzeltag", Tagesgericht Mittwoch). Sonst leere Liste.
- from / to: Uhrzeit "HH:MM", NUR wenn zeitlich begrenzt (z. B. Mittagstisch 11:30-14:30). Sonst leerer String.
- validFrom / validTo: Datum "YYYY-MM-DD", NUR bei Wochenkarten oder befristeten Aktionen (Kalenderwoche in Daten umrechnen). Sonst leerer String.
- special: kurze Bezeichnung des Angebots (z. B. "Dienstag Schnitzeltag", "Mittagstisch"), sonst leerer String.

Zusätzlich "hours": die regulären ÖFFNUNGSZEITEN des Lokals, falls sie im Inhalt
oder im Auszug der Startseite stehen. Ein Eintrag je Wochentag und Zeitraum:
day (1=Montag bis 7=Sonntag), from und to als "HH:MM" im 24-Stunden-Format
(englisch "5:00 PM" = "17:00"). Ruhetage weglassen,
Mittagspause = zwei Einträge. Keine Küchenzeiten, keine Feiertage. Erfinde
nichts: stehen keine Öffnungszeiten da, leere Liste.
"""

HOURS_PROMPT = """Du bekommst einen Textauszug von der Webseite eines Restaurants.
Gib die regulären ÖFFNUNGSZEITEN zurück. Ein Eintrag je Wochentag und Zeitraum:
day (1=Montag bis 7=Sonntag), from und to als "HH:MM" im 24-Stunden-Format
(englisch "5:00 PM" = "17:00"). Ruhetage weglassen,
Mittagspause = zwei Einträge. Keine Küchenzeiten, keine Feiertage. Erfinde
nichts: stehen keine Öffnungszeiten da, gib eine leere Liste zurück.
"""

HOURS_ITEM = {
    "type": "OBJECT",
    "properties": {"day": {"type": "INTEGER"}, "from": {"type": "STRING"}, "to": {"type": "STRING"}},
    "required": ["day", "from", "to"],
}
HOURS_SCHEMA = {"type": "OBJECT", "properties": {"hours": {"type": "ARRAY", "items": HOURS_ITEM}},
                "required": ["hours"]}

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "dishes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "price": {"type": "NUMBER"},
                    "category": {"type": "STRING"},
                    "vegetarian": {"type": "BOOLEAN"},
                    "days": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    "from": {"type": "STRING"},
                    "to": {"type": "STRING"},
                    "validFrom": {"type": "STRING"},
                    "validTo": {"type": "STRING"},
                    "special": {"type": "STRING"},
                },
                "required": ["name", "price"],
            },
        },
        "hours": {"type": "ARRAY", "items": HOURS_ITEM},
    },
    "required": ["dishes"],
}

WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# Überschriften von Abschnitten mit kleineren oder besonderen Portionen. Die KI
# übersieht sie leicht und gibt z. B. "Cevapcici 10,90 €" aus, obwohl es die
# kleine Portion ist (Ratsstuben Dalmacija-Grill, 11.12.2026).
_PORTION_HEADINGS = [
    (re.compile(r"^(kleine|kleinere|halbe) (portion(en)?|gerichte|karte)$"), "kleine Portion"),
    (re.compile(r"^(für (unsere |die )?kleine(n)?( gäste)?|kinder(teller|gerichte|karte|menü|menüs)?|"
                r"für kinder|kids?( menü| menu)?)$"), "Kinderteller"),
    (re.compile(r"^(senioren(teller|gerichte|karte|portion(en)?)?|für senioren)$"), "Seniorenteller"),
]


def mark_portion_sections(text: str) -> str:
    """Solche Überschriften für die KI deutlich hervorheben."""
    out = []
    for line in text.splitlines():
        label = _portion_label(line)
        if label:
            line = (f"### ABSCHNITT \"{line.strip()}\": an JEDEN Gerichtnamen dieses Abschnitts "
                    f"\"({label})\" anhängen ###")
        out.append(line)
    return "\n".join(out)


def _norm(line: str) -> str:
    return " ".join(re.sub(r"[^\wäöüß ]", " ", line.lower()).split())


def _portion_label(line: str) -> str | None:
    key = _norm(line)
    for rx, label in _PORTION_HEADINGS:
        if rx.match(key):
            return label
    return None


PORTION_SECTION_LINES = 15  # so weit nach der Überschrift gilt ein Gericht als Teil des Abschnitts
_PRICE_IN_LINE = re.compile(r"(\d{1,3})(?:[,.](\d{1,2}))?\s*(?:€|eur|,-)", re.I)


def label_portions(dishes: list[dict], text: str) -> list[dict]:
    """Die KI übersieht Abschnitte wie "Kleine Portionen" oft (auch mit Hinweis im
    Prompt). Deshalb hier ohne KI nachtragen: Steht ein Gericht mit genau seinem
    Preis kurz nach so einer Überschrift, bekommt es "(kleine Portion)",
    "(Kinderteller)" bzw. "(Seniorenteller)" an den Namen."""
    if not text or not dishes:
        return dishes
    lines = text.splitlines()
    heads = [(i, lab) for i, line in enumerate(lines) if (lab := _portion_label(line))]
    if not heads:
        return dishes
    for d in dishes:
        name = _norm(d.get("name", ""))
        if not name or "(" in d.get("name", ""):
            continue  # schon gekennzeichnet
        for h, label in heads:
            end = min(len(lines), h + 1 + PORTION_SECTION_LINES)
            hit = False
            for i in range(h + 1, end):
                if _portion_label(lines[i]):
                    break  # nächster solcher Abschnitt
                if not _norm(lines[i]).startswith(name):
                    continue
                for near in lines[i:i + 3]:
                    for m in _PRICE_IN_LINE.finditer(near):
                        if abs(float(f"{m.group(1)}.{m.group(2) or 0}") - float(d["price"])) < 0.005:
                            hit = True
                if hit:
                    break
            if hit:
                d["name"] = f"{d['name']} ({label})"
                break
    return dishes


def source_text(source: MenuSource) -> str:
    if source.kind == "pdf":
        return pdf_to_text(source.data or b"")
    return source.text or ""


def with_snippet(text: str, snippet: str) -> str:
    if not snippet:
        return text
    return text + "\n--- AUSZUG STARTSEITE (Öffnungszeiten) ---\n" + snippet


class QuotaExhausted(RuntimeError):
    """Das kostenlose Tageskontingent der KI ist aufgebraucht."""


class GeminiExtractor:
    def __init__(self, api_key: str | None = None, model: str | None = None,
                 session: requests.Session | None = None, today: date | None = None,
                 price_in: float | None = None, price_out: float | None = None):
        self.api_key = api_key or os.environ["GEMINI_API_KEY"]
        # Preise in US-Dollar je 1 Mio. Tokens (für den Kostendeckel bei bezahlter Nutzung)
        self.price_in = price_in if price_in is not None else float(os.environ.get("GEMINI_PRICE_IN", "0.30"))
        self.price_out = price_out if price_out is not None else float(os.environ.get("GEMINI_PRICE_OUT", "2.50"))
        self.cost_usd = 0.0
        self._lock = threading.Lock()
        self.model = model or os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
        self.session = session or requests.Session()
        self.today = today or date.today()

    def _request(self, source: MenuSource | None, snippet: str = "") -> dict:
        if source is None:  # nur Öffnungszeiten aus einem Auszug
            parts = [{"text": HOURS_PROMPT + "\n--- AUSZUG ---\n" + snippet}]
            schema = HOURS_SCHEMA
        else:
            prompt = PROMPT.format(today=self.today.isoformat(),
                                   weekday=WEEKDAYS[self.today.weekday()])
            schema = SCHEMA
            if source.kind == "pdf":
                parts = [{"text": with_snippet(prompt, snippet)},
                         {"inline_data": {"mime_type": "application/pdf",
                                          "data": base64.b64encode(source.data).decode()}}]
            elif source.kind == "images":
                parts = [{"text": with_snippet(prompt + PHOTO_PROMPT, snippet)}] + [
                    {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}}
                    for mime, data in source.images]
            else:
                parts = [{"text": with_snippet(prompt + "\n--- INHALT ---\n"
                                               + mark_portion_sections(trim_to_prices(source.text))[:MAX_TEXT_CHARS], snippet)}]
        body = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        if source is not None and (source.kind == "images" or is_scanned_pdf(source)):
            # Fotos oder eingescannte Karte (nur Bild, kein Text): in hoher Auflösung ansehen, sonst
            # übersieht die KI Zeilen in kleiner Schrift (Fall Pfälzer Residenz Weinstube,
            # A3-Scan mit zwei Spalten: Saumagen 15,90 € fehlte, 16.12.2026)
            body["generationConfig"]["mediaResolution"] = "MEDIA_RESOLUTION_HIGH"
        for attempt in range(4):
            r = self.session.post(API_URL.format(model=self.model),
                                  headers={"x-goog-api-key": self.api_key},
                                  json=body, timeout=120)
            if r.status_code == 402:
                raise QuotaExhausted(f"Gemini: {r.status_code} {r.text[:200]}")
            if r.status_code == 429 and "PerDay" in r.text:  # Gratis-Tageslimit: Warten hilft nicht
                raise QuotaExhausted(f"Gemini: 429 Tageslimit {r.text[:200]}")
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(20 * (attempt + 1))  # Free-Tier-Limit: warten und erneut
                continue
            r.raise_for_status()
            return r.json()
        if r.status_code == 429:
            raise QuotaExhausted(f"Gemini: 429 {r.text[:200]}")
        r.raise_for_status()
        return {}

    def extract(self, source: MenuSource) -> list[dict]:
        return self.extract_with_hours(source)[0]

    def extract_hours(self, snippet: str) -> dict:
        """Nur Öffnungszeiten aus einem kurzen Auszug lesen."""
        return self._parse(self._request(None, snippet)).get("hours_clean", {})

    def extract_with_hours(self, source: MenuSource, snippet: str = "") -> tuple[list[dict], dict]:
        parts = [source] if source.kind != "images" else [
            replace(source, images=group) for group in source.image_groups()]
        raw: list[dict] = []
        hours: dict = {}
        for part in parts:
            data = self._parse(self._request(part, snippet))
            if not data:
                # Sonst würde eine halbe oder leere Karte gespeichert und gälte danach als unverändert
                raise ValueError("KI-Antwort nicht lesbar")
            found = data.get("dishes") or []
            if len(parts) > 1:
                print(f"    {len(part.images)} Fotos: {len(found)} Gerichte", file=sys.stderr)
            raw.extend(found)
            hours = hours or data.get("hours_clean", {})
            snippet = ""  # Auszug nur einmal mitschicken
        if source.kind == "images":
            raw = drop_repeated(raw)
        return after_ai(raw, source), hours

    def _parse(self, response: dict) -> dict:
        usage = response.get("usageMetadata", {}) if isinstance(response, dict) else {}
        with self._lock:
            self.cost_usd += (usage.get("promptTokenCount", 0) * self.price_in
                              + (usage.get("candidatesTokenCount", 0)
                                 + usage.get("thoughtsTokenCount", 0)) * self.price_out) / 1e6
        try:
            text = response["candidates"][0]["content"]["parts"][0]["text"]
            data = json.loads(text)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        data["hours_clean"] = clean_hours(data.get("hours"))
        return data


SCANNED_PDF_MAX_CHARS = 100  # weniger lesbarer Text in einer PDF: eingescannt (Bild)


MIN_MISSED = 5  # so viele Zeilen mit Preis ohne Gericht: gezielt nachfragen ...
MISSED_SHARE = 0.25  # ... wenn sie mindestens diesen Anteil der Karte ausmachen
_DISH_LINE = re.compile(r"^([^\W\d_][^\d+]{2,}?)\s+(\d{1,2})[.,](\d{2})\b")
MISSED_NOTE = """
--- HINWEIS ---
Diese Zeilen der Karte wurden beim ersten Lesen übersehen. Gib zu jeder das Gericht
mit seinem Preis zurück, wenn es ein Hauptgericht ist, auch wenn es teurer als die anderen ist:
"""


def dish_lines(text: str) -> list[tuple[str, float]]:
    """Zeilen wie "Chili Cheese  12,90" mit einem Preis von 6 bis 16 € (ohne KI gelesen)."""
    hits = (_DISH_LINE.match(line.strip()) for line in text.splitlines())
    lines = [(m[1].strip(), float(f"{m[2]}.{m[3]}")) for m in hits if m]
    # "Alle Burger bis 8,90" ist Werbung, kein Gericht
    return [(name, price) for name, price in lines
            if 6 <= price <= 16 and name.split()[-1].lower() not in ("bis", "ab", "nur", "für")]


def _is_line(dish: dict, line: tuple[str, float]) -> bool:
    return abs(dish["price"] - line[1]) < 0.005 and bool(_words(dish["name"]) & _words(line[0]))


def missed_lines(text: str, dishes: list[dict]) -> list[tuple[str, float]]:
    """Zeilen mit Preis, zu denen die KI kein Gericht genannt hat. Leer, wenn es nur
    wenige sind: Getränke und Beilagen lässt sie zu Recht weg."""
    lines = dish_lines(text)
    missed = [line for line in lines if not any(_is_line(d, line) for d in dishes)]
    return missed if len(missed) >= max(MIN_MISSED, MISSED_SHARE * len(lines)) else []


def is_scanned_pdf(source: MenuSource) -> bool:
    return source.kind == "pdf" and len(source_text(source).strip()) < SCANNED_PDF_MAX_CHARS


PHOTO_PROMPT = """
Die Speisekarte besteht aus mehreren Fotos. Lies jedes Foto vollständig, Zeile für Zeile."""


def drop_repeated(raw: list[dict]) -> list[dict]:
    """Dieselbe Seite steht manchmal auf zwei Fotos (z. B. Kinderkarte). Gleiches
    Gericht zum gleichen Preis nur einmal, auch wenn der Zusatz in Klammern
    anders lautet ("Obelix (Kinderteller)" und "Obelix (kleine Portion)")."""
    kept, seen = [], set()
    for d in raw:
        name = re.sub(r"\([^)]*\)", " ", str(d.get("name") or "")).lower()
        key = (" ".join(name.split()), str(d.get("price")), str(d.get("days") or ""), d.get("from") or "")
        if key not in seen:
            seen.add(key)
            kept.append(d)
    return kept


def after_ai(raw: list[dict], source: MenuSource) -> list[dict]:
    """KI-Ergebnis prüfen und ohne KI ergänzen (Portionen, Gültigkeit, Erfundenes)."""
    text = source_text(source)
    dishes = drop_sold_out(drop_invented(clean_dishes(raw), text), text)
    return label_portions(add_week_range(dishes, text), text)


def drop_sold_out(dishes: list[dict], text: str) -> list[dict]:
    """Ausverkaufte Artikel aus Onlineshops weglassen: Name, Preis und "Ausverkauft"
    stehen dort in Zeilen untereinander (Fall Waldheim Gräfelfing, 25.12.2026)."""
    def plain(name: str) -> str:  # ohne Zusatz: die KI kürzt "Kürbissuppe (vegan)" zu "Kürbissuppe"
        return " ".join(re.sub(r"\([^)]*\)", " ", name.lower()).split())

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    sold_out = {plain(lines[i - 2]) for i, line in enumerate(lines) if i >= 2 and line.lower() == "ausverkauft"}
    return [d for d in dishes if plain(d["name"]) not in sold_out]


MIN_TEXT_FOR_NAME_CHECK = 300  # kürzer (z. B. eingescannte PDF): nicht prüfen, die KI sah mehr


def _words(text: str) -> set[str]:
    text = re.sub(r"-\s*\n\s*", "", text.lower())  # Silbentrennung am Zeilenende
    return set(re.findall(r"[a-zäöüß]{3,}", text))


def drop_invented(dishes: list[dict], text: str) -> list[dict]:
    """Gerichte, von deren Namen kein einziges Wort im Text der Seite steht, hat
    die KI erfunden. Fall Stadl Kart-Palast (14.12.2026): aus einer Getränkekarte
    mit Cocktails zu 7,90 € wurde "Classic-Pizzen 7,90 €"."""
    if len(text) < MIN_TEXT_FOR_NAME_CHECK:
        return dishes
    words = _words(text)
    if not words & {"mit", "und", "oder", "dazu", "euro", "preise", "with", "and"}:
        return dishes  # Text kaum lesbar (z. B. PDF mit seltsamer Schrift): der KI glauben
    kept = []
    for d in dishes:
        name = re.sub(r"\([^)]*\)", " ", d["name"])  # angehängte Hinweise wie "(Kinderteller)"
        own = {w for w in _words(name) if len(w) >= 4}  # nicht "mit", "und"
        if own and not own & words:
            print(f"    erfunden? verworfen: {d['name']} {d['price']} €", file=sys.stderr)
            continue
        kept.append(d)
    return kept


_DE_DATE = r"(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})"
_RANGE = re.compile(_DE_DATE + r"\s*(?:-|–|bis)\s*" + _DE_DATE)
WEEK_CARD_MAX_CHARS = 3000  # kurze Wochen-/Mittagskarte, keine ganze Speisekarte


def _iso(d: str, m: str, y: str) -> str | None:
    year = int(y) + (2000 if len(y) == 2 else 0)
    try:
        return date(year, int(m), int(d)).isoformat()
    except ValueError:
        return None


def add_week_range(dishes: list[dict], text: str) -> list[dict]:
    """Steht oben auf einer kurzen Wochenkarte genau ein Zeitraum wie
    "07.12.26 - 11.12.26", gilt er für alle Gerichte ohne eigene Gültigkeit.
    Die KI lässt ihn manchmal weg, dann stünde das Angebot ewig in der App."""
    if not text or len(text) > WEEK_CARD_MAX_CHARS:
        return dishes
    head = "\n".join([line for line in text.splitlines() if line.strip()][:6])
    ranges = _RANGE.findall(text)
    if len(ranges) != 1 or not _RANGE.search(head):
        return dishes
    r = ranges[0]
    start, end = _iso(*r[:3]), _iso(*r[3:])
    if not start or not end or end < start or (date.fromisoformat(end) - date.fromisoformat(start)).days > 31:
        return dishes
    for d in dishes:
        if not d.get("validFrom") and not d.get("validTo"):
            d["validFrom"], d["validTo"] = start, end
    return dishes


# Beilagen, die die KI trotz Anweisung als Hauptgericht nennt (Ruff's, 27.12.2026)
_SIDE = re.compile(r"((belgische|süßkartoffel)[- ]?)?(pommes|pommes frites)|onion rings", re.I)


def clean_dishes(raw: list[dict]) -> list[dict]:
    """KI-Ausgabe prüfen und ins App-Format bringen. Unplausibles fliegt raus."""
    result = []
    seen = set()
    for d in raw:
        name = str(d.get("name", "")).strip()
        try:
            price = round(float(d.get("price")), 2)
        except (TypeError, ValueError):
            continue
        if not name or not (0.5 <= price <= 150):
            continue
        key = (name.lower(), price)
        if key in seen:
            continue
        seen.add(key)
        category = str(d.get("category") or "Sonstiges")
        dish = {"name": name, "price": price,
                "category": "Beilage" if _SIDE.fullmatch(name) else category,
                "vegetarian": bool(d.get("vegetarian", False))}
        days = sorted({int(x) for x in d.get("days") or [] if str(x).isdigit() and 1 <= int(x) <= 7})
        if days and len(days) < 7:
            dish["days"] = days
        f, t = str(d.get("from") or ""), str(d.get("to") or "")
        if _HHMM.match(f) and _HHMM.match(t):
            dish["from"], dish["to"] = f, t
        for k in ("validFrom", "validTo"):
            v = str(d.get(k) or "")
            if _DATE.match(v):
                dish[k] = v
        if d.get("special"):
            dish["special"] = str(d["special"]).strip()
        result.append(dish)
    return result


MAIN_CATEGORIES = {"Hauptgericht", "Mittagstisch"}
MIN_PRICE = 6.0  # darunter meist Beilagen/Snacks (Wunsch Michael, 10.12.2026)
MAX_PRICE = 16.0  # teurere zeigt die App nicht (Preisfenster 6 bis 16 €)
# Bis 13.12.2026 wurden nur die 10 günstigsten Hauptgerichte gespeichert. Seit
# 14.12.2026 alle von 6 bis 16 € (Wunsch Michael). Lokale, deren Gerichte vor
# diesem Tag gespeichert wurden und die damals die vollen 10 hatten, werden
# beim Auffrischen einmal neu ausgewertet (refresh.needs_rerun).
ALL_DISHES_SINCE = "2026-12-14"
OLD_LIMIT = 10


def is_offer(d: dict) -> bool:
    """Angebotstag, Mittagstisch oder befristete Aktion."""
    return bool(d.get("days") or d.get("from") or d.get("validFrom")
                or d.get("validTo") or d.get("special"))


def dish_key(name: str) -> str:
    """Gerichtname zum Vergleichen: Kleinschreibung, Leerraum vereinheitlicht."""
    return " ".join(name.lower().split())


def keep_cheapest(dishes: list[dict], limit: int | None = None) -> list[dict]:
    """Pro Restaurant alle Hauptgerichte von 6 bis 16 € behalten.

    limit (z. B. 10) begrenzt die normalen Gerichte auf die günstigsten;
    0/None = alle. Angebote (Angebotstage, Mittagstisch, Aktionen) im
    Preisfenster bleiben immer erhalten, damit z. B. der Schnitzeltag nicht
    verloren geht. Beilagen, Snacks, Desserts usw. fallen weg.
    """
    mains, seen = [], set()
    for d in dishes:
        if d.get("category") not in MAIN_CATEGORIES or not MIN_PRICE <= d.get("price", 0) <= MAX_PRICE:
            continue
        # Dasselbe Gericht von zwei gleichen Seiten (z. B. "/" und "/index.html") nur einmal
        key = (dish_key(d.get("name", "")), round(float(d["price"]), 2),
               tuple(d.get("days") or []), d.get("from") or "", d.get("validFrom") or "")
        if key in seen:
            continue
        seen.add(key)
        mains.append(d)
    offers = [d for d in mains if is_offer(d)]
    regular = sorted((d for d in mains if not is_offer(d)), key=lambda d: d["price"])
    if limit:
        regular = regular[:limit]
    return sorted(offers + regular, key=lambda d: d["price"])


# --- Groq (zweite kostenlose KI) -------------------------------------------

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# Jedes Modell hat ein eigenes Tageskontingent; ist eins aufgebraucht, kommt das nächste.
GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
GROQ_MAX_CHARS = 10_000  # Free-Plan: 8.000 Tokens pro Minute, deshalb kürzer


PDF_TEXT_TIMEOUT_S = 60  # manche kaputte PDFs lassen pypdf endlos rechnen (Lauf hing 14.12.2026)
_PDF_SCRIPT = """
import io, sys
from pypdf import PdfReader
reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
text = "\\n".join((p.extract_text() or "") for p in reader.pages[:10])
sys.stdout.buffer.write(text.encode("utf-8", "replace"))
"""


def pdf_to_text(data: bytes, timeout: float = PDF_TEXT_TIMEOUT_S) -> str:
    """Text aus einer PDF-Speisekarte holen (für KIs ohne PDF-Unterstützung).

    Läuft in einem eigenen Prozess mit Zeitgrenze: eine kaputte PDF darf den
    ganzen Lauf nicht anhalten. Kaputte oder zu langsame PDFs ergeben "".
    """
    if not data:
        return ""
    try:
        r = subprocess.run([sys.executable, "-c", _PDF_SCRIPT], input=data,
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"    PDF nach {timeout:.0f} s abgebrochen (zu langsam/kaputt)", file=sys.stderr)
        return ""
    if r.returncode != 0:
        return ""
    return r.stdout.decode("utf-8", "replace")


_NUR_PREIS = re.compile(r"^(?:(?:kl|gr)\.|je)?\s*\+?\d{1,3}[.,]\d{2}\s*€?$", re.I)
PREISBLOCK_AB = 6  # so viele reine Preiszeilen hintereinander sind kein Gericht mit Größen mehr


def prices_detached(text: str) -> bool:
    """Stehen die Preise als eigener Block ohne Gerichtnamen da? Manche PDFs liefern
    als Text erst alle Namen und dann alle Preise. Welcher Preis zu welchem Gericht
    gehört, ist dann nur im Bild zu sehen, und eine KI ohne PDF-Ansicht rät
    (Fall THE CLUB Gräfelfing: Wiener Schnitzel 9,50 € statt 31,50 €, 25.12.2026)."""
    run = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        run = run + 1 if _NUR_PREIS.match(line) else 0
        if run >= PREISBLOCK_AB:
            return True
    return False


class GroqExtractor:
    name = "Groq"

    def __init__(self, api_key: str | None = None, models: list[str] | None = None,
                 session: requests.Session | None = None, today: date | None = None,
                 sleep=time.sleep, only_full: bool = False):
        # only_full: Karten, die nicht ganz in eine Anfrage passen, ablehnen statt gekürzt lesen
        self.only_full = only_full
        self.api_key = api_key or os.environ["GROQ_API_KEY"]
        env_models = os.environ.get("GROQ_MODELS", "")
        self.models = list(models or (env_models.split(",") if env_models else GROQ_MODELS))
        self.session = session or requests.Session()
        self.today = today or date.today()
        self.sleep = sleep

    def _text(self, source: MenuSource) -> str:
        text = pdf_to_text(source.data) if source.kind == "pdf" else source.text
        text = mark_portion_sections(trim_to_prices(text))
        if self.only_full and len(text) > GROQ_MAX_CHARS:
            raise ValueError(f"Karte zu lang für Groq ({len(text)} Zeichen), wartet auf Gemini")
        return text[:GROQ_MAX_CHARS]

    def extract(self, source: MenuSource) -> list[dict]:
        return self.extract_with_hours(source)[0]

    def extract_hours(self, snippet: str) -> dict:
        """Nur Öffnungszeiten aus einem kurzen Auszug lesen."""
        prompt = HOURS_PROMPT + ('\nAntworte NUR mit JSON in der Form '
                                 '{"hours": [ {"day": 1, "from": "11:00", "to": "22:00"} ]}.')
        data = self._chat(prompt, snippet[:GROQ_MAX_CHARS], max_tokens=800)
        return clean_hours(data.get("hours"))

    def extract_with_hours(self, source: MenuSource, snippet: str = "") -> tuple[list[dict], dict]:
        text = self._text(source)
        if not text.strip():
            raise ValueError("kein lesbarer Text (z. B. eingescannte PDF oder Fotos)")
        if source.kind == "pdf" and prices_detached(source_text(source)):
            print("    Groq: Preise in der PDF ohne Gerichtnamen, nicht ausgewertet", file=sys.stderr)
            return [], {}  # lieber keine Gerichte als falsche Preise
        prompt = PROMPT.format(today=self.today.isoformat(),
                               weekday=WEEKDAYS[self.today.weekday()])
        prompt += ('\nAntworte NUR mit JSON in der Form {"dishes": [ {"name": ..., "price": ..., '
                   '"category": ..., "vegetarian": ..., "days": [...], "from": "", "to": "", '
                   '"validFrom": "", "validTo": "", "special": ""} ], '
                   '"hours": [ {"day": 1, "from": "11:00", "to": "22:00"} ]}.')
        data = self._chat(prompt, with_snippet(text, snippet))
        raw = data.get("dishes", [])
        if not raw:
            print(f"    Groq: keine Gerichte, Antwort={str(data)[:150]!r}", file=sys.stderr)
        return after_ai(raw, source), clean_hours(data.get("hours"))

    def _chat(self, prompt: str, text: str, max_tokens: int = 4000) -> dict:
        while self.models:
            model = self.models[0]
            body = {
                "model": model,
                **({"reasoning_effort": "low"} if "gpt-oss" in model else {}),
                "temperature": 0,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": text}],
            }
            for _ in range(4):
                r = self.session.post(GROQ_URL, json=body, timeout=120,
                                      headers={"Authorization": f"Bearer {self.api_key}"})
                if r.status_code != 429:
                    break
                wait = float(r.headers.get("retry-after", "60") or 60)
                if wait > 90:  # Tageslimit dieses Modells erreicht
                    break
                self.sleep(wait + 1)  # Minutenlimit: kurz warten
            if r.status_code == 429:
                print(f"    Groq {model}: Tageslimit erreicht, nächstes Modell", file=sys.stderr)
                self.models.pop(0)
                continue
            if r.status_code == 400:
                print(f"    Groq {model}: 400 {r.text[:300]}", file=sys.stderr)
                return {}
            r.raise_for_status()
            try:
                choice = r.json()["choices"][0]
                content = choice["message"].get("content") or ""
                data = json.loads(content)
            except (KeyError, IndexError, json.JSONDecodeError, AttributeError) as e:
                print(f"    Groq {model}: Antwort nicht lesbar ({e}): "
                      f"{str(r.json())[:300]}", file=sys.stderr)
                return {}
            return data if isinstance(data, dict) else {}
        raise QuotaExhausted("Groq: alle Modelle für heute aufgebraucht")


class MultiExtractor:
    """Nimmt die erste KI, bis ihr Kontingent leer ist, dann die nächste."""

    def __init__(self, extractors: list):
        self.extractors = extractors
        # Groq ist nur Ersatz: Hat es deutlich weniger gefunden als gespeichert ist,
        # behält das Auffrischen die alten Gerichte, bis Gemini wieder frei ist.
        self.backup = any(isinstance(e, GeminiExtractor) for e in extractors)

    @property
    def on_backup(self) -> bool:
        """Liest gerade Groq, obwohl Gemini eingerichtet ist (Tageslimit leer)?"""
        return self.backup and bool(self.extractors) and isinstance(self.extractors[0], GroqExtractor)

    def extract(self, source: MenuSource) -> list[dict]:
        return self._ask_missed(source, self._first("extract", source))

    def extract_with_hours(self, source: MenuSource, snippet: str = "") -> tuple[list[dict], dict]:
        dishes, hours = self._first("extract_with_hours", source, snippet)
        return self._ask_missed(source, dishes), hours

    def _ask_missed(self, source: MenuSource, dishes: list[dict]) -> list[dict]:
        """In gestalteten PDFs übersieht die KI manchmal einen großen Teil der Karte
        (Ruff's Imbisskarte, 27.12.2026: alle Burger über 8,90 € fehlten). Dann mit
        dem Text der PDF gezielt nach den übersehenen Zeilen fragen. Übernommen wird
        nur, was mit Name und Preis zu einer dieser Zeilen passt."""
        if source.kind != "pdf" or not dishes:
            return dishes
        text = source_text(source)
        missed = missed_lines(text, dishes)
        if not missed or prices_detached(text):
            return dishes
        note = MISSED_NOTE + "\n".join(f"{name} {price:.2f} €" for name, price in missed)
        try:
            again = self._first("extract", replace(source, kind="html", text=text + note, data=b""))
        except Exception as e:  # noqa: BLE001 – das erste Ergebnis ist da und bleibt gültig
            print(f"    PDF: Nachfrage fehlgeschlagen: {e}", file=sys.stderr)
            return dishes
        found = [d for d in again if any(_is_line(d, line) for line in missed)]
        print(f"    PDF: {len(dishes)} Gerichte, {len(missed)} Zeilen übersehen, {len(found)} nachgetragen",
              file=sys.stderr)
        return dishes + add_week_range(found, text)

    def extract_hours(self, snippet: str) -> dict:
        return self._first("extract_hours", snippet)

    def _first(self, method: str, *args):
        while self.extractors:
            try:
                return getattr(self.extractors[0], method)(*args)
            except QuotaExhausted as e:
                print(f"    {type(self.extractors[0]).__name__} aufgebraucht ({e}), wechsle", file=sys.stderr)
                self.extractors.pop(0)
        raise QuotaExhausted("alle KIs für heute aufgebraucht")


def build_extractor(gemini: bool = True):
    """Kostenlose KIs: Gemini zuerst (kann PDFs und Fotos lesen), danach Groq.

    Nimmt für Gemini NUR den Gratis-Schlüssel GEMINI_FREE_API_KEY (Google-Projekt ohne
    Abrechnung). Der bezahlte GEMINI_API_KEY bleibt den Läufen mit Kostendeckel
    vorbehalten, die GeminiExtractor() selbst anlegen (Wunsch Michael, 25.12.2026:
    Guthaben nur auf ausdrückliche Freigabe).

    gemini=False: nur Groq (z. B. fürs Nachtragen der Öffnungszeiten, damit das
    knappe Gemini-Gratiskontingent für Speisekarten bleibt).
    """
    extractors = []
    if gemini and os.environ.get("GEMINI_FREE_API_KEY"):
        # Das Gratis-Tageslimit gilt je Modell: ist das erste leer, kommt das zweite
        extractors += [GeminiExtractor(api_key=os.environ["GEMINI_FREE_API_KEY"], model=m)
                       for m in FREE_GEMINI_MODELS]
    if os.environ.get("GROQ_API_KEY"):
        # Mit Gemini im Rücken liest Groq nur Karten, die ganz hineinpassen. Als einzige
        # KI kürzte es lange Karten: seit 23.12.2026 fehlten so rund 2.000 Gerichte.
        extractors.append(GroqExtractor(only_full=bool(extractors)))
    if not extractors:
        raise SystemExit("Weder GEMINI_FREE_API_KEY noch GROQ_API_KEY gesetzt")
    return MultiExtractor(extractors)

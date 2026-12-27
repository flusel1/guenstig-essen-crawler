"""Google-Kennungen (place_id) für Lokale mit Gerichten suchen und speichern.

Damit die App die Google-Karte mit Foto zeigen kann, ohne dass jedes Handy
selbst bei Google sucht (das kostet und teilt sich ein kleines Kontingent).
Google erlaubt, die place_id unbegrenzt zu speichern (EWR-Bedingungen,
Places API 15.4). Fotos, Namen usw. von Google werden NICHT gespeichert.

Ablauf pro Lokal (Preise Stand 12/2026):
1. Text Search nur mit ``places.id`` -> "Essentials (IDs Only)", kostenlos.
2. Bester Treffer: Place Details mit Typ, Lage, Adresse -> "Essentials",
   10.000 im Monat frei. Angenommen, wenn Lokal-Typ, nah am OSM-Punkt und
   gleiche Hausnummer.
3. Nur im Zweifel: Place Details mit Namen -> "Pro", 5.000 im Monat frei.
   Gleiche Namensregeln wie in der App (app/lib/places.dart).
4. place_id ('' = kein Treffer) und Prüfdatum in restaurants speichern.

Gespeicherte Kennungen werden nach 12 Monaten kostenlos erneuert
(Place Details nur mit ``id``), Lokale ohne Treffer nach 90 Tagen neu gesucht.
"""
from __future__ import annotations

import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

API = "https://places.googleapis.com/v1"

# Abstände in Metern zwischen OSM-Punkt und Google-Punkt
SURE_DIST_M = 80      # mit gleicher Hausnummer: sicher
NO_NUMBER_DIST_M = 40  # ohne Hausnummer bei uns: nur so nah ist sicher
MAX_DIST_M = 150      # weiter weg: nie

RETRY_EMPTY_DAYS = 90
REFRESH_ID_DAYS = 365

# Dezember 2026: Die 10.000 freien Essentials-Abfragen sind verbraucht (8.681 allein
# durch den Lauf über alle Lokale am 15.12.). Pause auf Wunsch von Michael (27.12.2026),
# bis Googles neuer Monat beginnt (Mitternacht in Kalifornien = 8 Uhr UTC).
PAUSED_UNTIL = datetime(2027, 1, 1, 8, tzinfo=timezone.utc)


class QuotaExceeded(RuntimeError):
    """Google meldet: Tagesgrenze erreicht oder Schlüssel gesperrt."""


# ---------------------------------------------------------------- Namen
# Gleiche Regeln wie app/lib/places.dart (nameTokens, namesMatch, isFoodType).

GENERIC_WORDS = {
    "restaurant", "ristorante", "pizzeria", "gasthaus", "gasthof", "wirtshaus",
    "metzgerei", "baeckerei", "konditorei", "cafe", "bistro", "imbiss", "bar",
    "grill", "kebab", "kebap", "doener", "sushi", "asia", "trattoria",
    "gaststaette", "stube", "und", "the", "der", "die", "das", "zum", "zur",
    "bei", "beim", "gmbh", "filiale",
}
NOT_A_RESTAURANT = ("festival", "verein", "kultur", "theater", "kirche")


def _plain(text: str) -> str:
    t = text.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return re.sub("[éèê]", "e", t)


def name_tokens(name: str) -> set[str]:
    return {w for w in re.split("[^a-z0-9]+", _plain(name))
            if len(w) >= 3 and w not in GENERIC_WORDS}


def names_match(mine: set[str], theirs: set[str]) -> bool:
    if any(bad in w for w in theirs for bad in NOT_A_RESTAURANT):
        return False
    if not mine or not theirs:
        return True
    shared = len(mine & theirs)
    if shared == 0:
        return False
    return shared >= 2 or shared * 2 >= len(theirs)


def is_food_type(t: str) -> bool:
    return (t in ("food", "bar", "pub") or "restaurant" in t or "cafe" in t
            or "bakery" in t or "meal_" in t or "butcher" in t or "food" in t
            or "deli" in t or "diner" in t or t.endswith("_bar")
            or (t.endswith("_shop") and "ice_cream" in t))


# ---------------------------------------------------------------- Adresse

def _street_part(address: str) -> str:
    return _plain(address.split(",")[0])


def house_number(address: str) -> str:
    """Hausnummer aus 'Hauptstraße 31a, 82194 Gröbenzell' -> '31a'."""
    m = re.search(r"\b(\d{1,4})\s*([a-z])?\b", _street_part(address))
    return (m.group(1) + (m.group(2) or "")) if m else ""


def _street_words(address: str) -> set[str]:
    s = _street_part(address).replace("strasse", " str").replace("str.", " str")
    return {w for w in re.split("[^a-z]+", s) if len(w) >= 3 and w != "str"}


def same_address(ours: str, google: str) -> bool:
    """Gleiche Hausnummer (Zahl) und mindestens ein gemeinsames Straßenwort."""
    mine, theirs = house_number(ours), house_number(google)
    if not mine or not theirs:
        return False
    if re.sub("[a-z]", "", mine) != re.sub("[a-z]", "", theirs):
        return False
    a, b = _street_words(ours), _street_words(google)
    return not a or not b or bool(a & b)


def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6_371_000 * math.asin(math.sqrt(h))


def judge(r: dict, details: dict) -> str:
    """'ja', 'nein' oder 'zweifel' für einen Google-Treffer (Essentials-Felder)."""
    types = details.get("types") or []
    if not any(is_food_type(t) for t in types):
        return "nein"
    loc = details.get("location") or {}
    if "latitude" not in loc:
        return "zweifel"
    d = distance_m(r["lat"], r["lng"], loc["latitude"], loc["longitude"])
    if d > MAX_DIST_M:
        return "nein"
    google_addr = details.get("formattedAddress") or ""
    if house_number(r.get("address") or ""):
        if d <= SURE_DIST_M and same_address(r["address"], google_addr):
            return "ja"
        return "zweifel"
    return "ja" if d <= NO_NUMBER_DIST_M else "zweifel"


def search_body(r: dict) -> dict:
    """Wie placeSearchBody in der App: Name + Adresse, Treffer nahe am Lokal zuerst."""
    address = r.get("address") or ""
    return {
        "textQuery": f"{r['name']}, {address}" if address else r["name"],
        "pageSize": 5,
        "languageCode": "de",
        "locationBias": {"circle": {
            "center": {"latitude": r["lat"], "longitude": r["lng"]}, "radius": 150.0}},
    }


# ---------------------------------------------------------------- Google

class PlacesClient:
    """Zählt die Aufrufe, die etwas kosten könnten (Essentials, Pro)."""

    def __init__(self, key: str, session: requests.Session | None = None,
                 max_essentials: int = 160, max_pro: int = 40, max_search_pro: int = 0):
        self.key = key
        self.max_search_pro = max_search_pro
        self.session = session or requests.Session()
        self.max_essentials, self.max_pro = max_essentials, max_pro
        self.calls = {"suche": 0, "essentials": 0, "pro": 0, "id_pruefung": 0, "suche_pro": 0}

    def _check(self, r: requests.Response) -> dict | None:
        if r.status_code == 404:
            return None
        if r.status_code in (403, 429):
            raise QuotaExceeded(f"Google {r.status_code}: {r.text[:200]}")
        if r.status_code >= 300:
            raise RuntimeError(f"Google {r.status_code}: {r.text[:200]}")
        return r.json()

    def _post(self, mask: str, body: dict) -> dict:
        r = self.session.post(f"{API}/places:searchText", json=body, timeout=30, headers={
            "Content-Type": "application/json", "X-Goog-Api-Key": self.key,
            "X-Goog-FieldMask": mask})
        return self._check(r) or {}

    def _get(self, place_id: str, mask: str) -> dict | None:
        r = self.session.get(f"{API}/places/{place_id}", timeout=30, params={"languageCode": "de"},
                             headers={"X-Goog-Api-Key": self.key, "X-Goog-FieldMask": mask})
        return self._check(r)

    def search_ids(self, r: dict) -> list[str]:
        """Kostenlos (Essentials IDs Only)."""
        self.calls["suche"] += 1
        data = self._post("places.id", search_body(r))
        return [p["id"] for p in data.get("places", []) if p.get("id")]

    def essentials(self, place_id: str) -> dict | None:
        self.calls["essentials"] += 1
        return self._get(place_id, "id,types,location,formattedAddress")

    def display_name(self, place_id: str) -> str:
        self.calls["pro"] += 1
        d = self._get(place_id, "id,displayName") or {}
        return (d.get("displayName") or {}).get("text") or ""

    def current_id(self, place_id: str) -> str | None:
        """Kostenlos (IDs Only): aktuelle Kennung, None wenn es sie nicht mehr gibt."""
        self.calls["id_pruefung"] += 1
        d = self._get(place_id, "id")
        return d.get("id") if d else None

    def search_pro(self, r: dict) -> dict:
        """Nur für den Vergleichstest: der heutige Weg der App (Text Search Pro)."""
        self.calls["suche_pro"] += 1
        return self._post("places.id,places.displayName,places.types", search_body(r))

    def budget_left(self, need_pro: bool = False) -> bool:
        # Auch die kostenlose Erneuerung zählt: Sie verbraucht das Tageslimit
        # „GetPlace“ (300), das sich der Crawler mit der App teilt.
        if self.calls["essentials"] + self.calls["id_pruefung"] + 2 > self.max_essentials:
            return False
        return not need_pro or self.calls["pro"] < self.max_pro


def pick_place_id(name: str, data: dict) -> str | None:
    """Wie pickPlaceId in der App (Antwort von Text Search Pro)."""
    mine = name_tokens(name)
    for p in data.get("places", []):
        if not any(is_food_type(t) for t in p.get("types") or []):
            continue
        theirs = name_tokens((p.get("displayName") or {}).get("text") or "")
        if names_match(mine, theirs) and p.get("id"):
            return p["id"]
    return None


class NeedsMoreBudget(Exception):
    """Lokal heute nicht fertig prüfbar (Tagesgrenze), morgen weiter."""


def find_place_id(r: dict, g: PlacesClient) -> str:
    """place_id des Lokals oder '' (kein passender Treffer)."""
    ids = g.search_ids(r)
    doubtful: list[str] = []
    for pid in ids[:2]:  # die beiden besten Treffer der Namenssuche
        if not g.budget_left():
            raise NeedsMoreBudget()
        details = g.essentials(pid)
        if not details:
            continue
        verdict = judge(r, details)
        if verdict == "ja":
            return pid
        if verdict == "zweifel":
            doubtful.append(pid)
    for pid in doubtful:
        if not g.budget_left(need_pro=True):
            raise NeedsMoreBudget()
        if names_match(name_tokens(r["name"]), name_tokens(g.display_name(pid))):
            return pid
    # Nichts sicher gefunden: zum Schluss der bisherige Weg der App
    # (Text Search Pro mit Namen und Typen, 5.000 im Monat frei). Im Test
    # (15.12., 50 Lokale) fand er 4 Lokale, die der neue Weg nicht fand.
    if g.calls["suche_pro"] < g.max_search_pro:
        return pick_place_id(r["name"], g.search_pro(r)) or ""
    return ""


# ---------------------------------------------------------------- Lauf

def due(row: dict, now: datetime) -> bool:
    checked = row.get("google_checked_at")
    if not checked:
        return True
    when = datetime.fromisoformat(str(checked).replace("Z", "+00:00"))
    if not row.get("google_place_id"):
        return now - when > timedelta(days=RETRY_EMPTY_DAYS)
    return now - when > timedelta(days=REFRESH_ID_DAYS)


def run(store, key: str, max_essentials: int = 160, max_pro: int = 40, max_search_pro: int = 30,
        minutes: float = 20, session: requests.Session | None = None,
        once_a_day: bool = True) -> dict:
    now = datetime.now(timezone.utc)
    if now < PAUSED_UNTIL:
        print(f"place_ids: Pause bis {PAUSED_UNTIL:%d.%m.%Y}, Freimenge für diesen Monat verbraucht",
              file=sys.stderr)
        return {"pausiert": True}
    all_rows = store.restaurants_for_place_ids()
    # Höchstens ein Lauf am Tag (es gibt einen Ersatz-Lauf am Nachmittag),
    # sonst wäre die Tagesgrenze doppelt verbraucht.
    recent = [r for r in all_rows if r.get("google_checked_at") and now - datetime.fromisoformat(
        str(r["google_checked_at"]).replace("Z", "+00:00")) < timedelta(hours=12)]
    if recent and once_a_day:
        print(f"place_ids: heute schon gelaufen ({len(recent)} Lokale), übersprungen", file=sys.stderr)
        return {"uebersprungen": True}
    rows = [r for r in all_rows if due(r, now)]
    # Noch nie gesucht zuerst, dann die ältesten
    rows.sort(key=lambda r: (r.get("google_checked_at") is not None, str(r.get("google_checked_at") or "")))
    g = PlacesClient(key, session=session, max_essentials=max_essentials, max_pro=max_pro,
                     max_search_pro=max_search_pro)
    stats = {"faellig": len(rows), "gefunden": 0, "kein_treffer": 0, "erneuert": 0, "offen": 0}
    deadline = time.monotonic() + minutes * 60
    for i, r in enumerate(rows):
        if time.monotonic() > deadline or not g.budget_left():
            stats["offen"] = len(rows) - i
            break
        try:
            old = r.get("google_place_id") or ""
            if old:
                new = g.current_id(old)
                if new:
                    store.save_place_id(r["id"], new)
                    stats["erneuert"] += 1
                    continue
            pid = find_place_id(r, g)
        except NeedsMoreBudget:
            stats["offen"] = len(rows) - i
            break
        except QuotaExceeded as e:
            print(f"Google-Grenze erreicht, Schluss für heute: {e}", file=sys.stderr)
            stats["offen"] = len(rows) - i
            break
        except (requests.RequestException, RuntimeError) as e:
            print(f"  Fehler bei {r['name']}: {e}", file=sys.stderr)
            continue
        store.save_place_id(r["id"], pid)
        stats["gefunden" if pid else "kein_treffer"] += 1
    stats["aufrufe"] = g.calls
    print(f"place_ids: {stats}", file=sys.stderr)
    return stats


def compare(store, key: str, n: int = 50, session: requests.Session | None = None) -> list[dict]:
    """Testlauf ohne Speichern: neuer Weg gegen den heutigen App-Weg (Text Search Pro)."""
    rows = [r for r in store.restaurants_for_place_ids() if not r.get("google_place_id")]
    step = max(1, len(rows) // n)  # über alle Regionen verteilt
    sample = rows[::step][:n]
    g = PlacesClient(key, session=session, max_essentials=10 * n, max_pro=10 * n)
    result = []
    same = 0
    for r in sample:
        try:
            new = find_place_id(r, g)
            old = pick_place_id(r["name"], g.search_pro(r)) or ""
        except (requests.RequestException, RuntimeError, NeedsMoreBudget) as e:
            print(f"  Fehler bei {r['name']}: {e}", file=sys.stderr)
            continue
        same += new == old
        mark = "gleich" if new == old else "ANDERS"
        links = "" if new == old else "".join(
            f" | {label}: https://www.google.com/maps/place/?q=place_id:{pid}"
            for label, pid in (("neu", new), ("app", old)) if pid)
        print(f"  {mark}: {r['name']} | {r.get('address', '')} | neu={new or '-'} app={old or '-'}{links}",
              file=sys.stderr)
        result.append({"id": r["id"], "neu": new, "app": old})
    print(f"Vergleich: {same} von {len(result)} gleich, Aufrufe {g.calls}", file=sys.stderr)
    return result


def key_from_env() -> str:
    return os.environ.get("GOOGLE_PLACES_KEY", "").strip()

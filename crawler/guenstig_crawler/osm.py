"""Restaurants im Umkreis aus OpenStreetMap (Overpass API) holen.

OpenStreetMap ist kostenlos. Die App muss "© OpenStreetMap-Mitwirkende" anzeigen.
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path

import requests

from .eiscafe import is_ice_cafe
from .opening_hours import parse_opening_hours

OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
USER_AGENT = "guenstig-essen-crawler/0.1 (Speisekarten-Preisvergleich; respektiert robots.txt)"
AMENITIES = "restaurant|fast_food|cafe|food_court|biergarten|pub"
# Metzgereien und Bäckereien mit warmem Mittagstisch. Sie erscheinen in der App
# nur, wenn die KI echte Hauptgerichte/Mittagstisch ab MIN_PRICE findet.
SHOPS = "butcher|bakery"

# Ketten mit einer zentralen Mittagstisch-/Wochenkarte für alle Filialen.
# Schlüssel: Name/Marke klein und ohne Leerzeichen. Die Karte wird einmal
# geholt und allen Filialen zugeordnet (siehe --chains).
CHAINS = {
    "vinzenzmurr": {
        "name": "Vinzenzmurr",
        "website": "https://vinzenzmurr.de/",
        "menu_url": "https://vinzenzmurr.de/wochenkarte/",
        "pattern": "vinzenz ?murr",
    },
}


# Lokale, deren Webseite in OpenStreetMap fehlt oder falsch/tot ist, mit der
# richtigen Webseite (der Eintrag hier gewinnt immer).
# Eintrag: {"id": "osm-node-123", "name": ..., "lat": ..., "lng": ..., "website": ...}
# Die id steht bei "Ort prüfen" in eckigen Klammern. Fehlt das Lokal in OSM ganz,
# eine eigene id "osm-manuell-<name>" wählen (Koordinaten über die Namenssuche
# mit Adresse, z. B. "Augsburger Str. 31, 82194"). Der tägliche Lauf wertet
# neue Einträge einmal aus, danach frischt sie das normale Auffrischen auf.
# Besser zusätzlich die Webseite direkt in OpenStreetMap eintragen.
# Filialen einer Kette aus CHAINS (z. B. Vinzenzmurr) mit "kette": "vinzenzmurr"
# eintragen: sie bekommen dann die zentrale Wochenkarte der Kette.
NACHTRAG_PATH = Path(__file__).with_name("webseiten_nachtrag.json")


def load_nachtrag(path: Path = NACHTRAG_PATH) -> dict[str, dict]:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"Webseiten-Nachtrag nicht lesbar: {e}", file=sys.stderr)
        return {}
    return {e["id"]: e for e in entries if e.get("id") and e.get("website")}


EXTRA_WEBSITES = load_nachtrag()

# Lokale, die länger geschlossen sind: bis zu diesem Tag nicht einlesen, sonst zeigt
# die App sie als geöffnet. Ab dem Tag liest sie das tägliche Auffrischen von selbst.
PAUSED_UNTIL = {
    "osm-node-7516038993": "2027-01-31",  # Gasthof Groß, Bergkirchen: Umbau bis 30.1.2027
}


# Webadressen, die nicht mehr dem Lokal gehören: weder einlesen noch in der App verlinken,
# auch wenn sie in OpenStreetMap noch stehen. Gilt nur für genau diese Adresse.
FOREIGN_WEBSITES = {
    "osm-node-4306025975": "ehli-kebap.de",  # Et Dünyasi, Berlin: leitet auf eine fremde Registrierung um (28.12.2026)
}


def is_foreign_website(restaurant_id: str, website: str) -> bool:
    host = re.sub(r"^(https?://)?(www\.)?", "", (website or "").strip().lower()).split("/")[0]
    return bool(host) and host == FOREIGN_WEBSITES.get(restaurant_id)


def is_paused(restaurant_id: str, today: str | None = None) -> bool:
    from datetime import date
    return (today or date.today().isoformat()) < PAUSED_UNTIL.get(restaurant_id, "")


def chain_key(tags: dict) -> str:
    """Kettenschlüssel aus Marke oder Name, sonst leer."""
    for field in ("brand", "name", "operator"):
        value = (tags.get(field) or "").lower().replace(" ", "").replace("-", "")
        for key in CHAINS:
            if key in value:
                return key
    return ""


def build_query(lat: float, lng: float, radius_m: int) -> str:
    return (
        "[out:json][timeout:180];"
        f'(nwr["amenity"~"^({AMENITIES})$"]["name"](around:{radius_m},{lat},{lng});'
        f'nwr["shop"~"^({SHOPS})$"]["name"](around:{radius_m},{lat},{lng}););'
        "out center tags;"
    )


def element_to_restaurant(el: dict) -> dict | None:
    tags = el.get("tags", {})
    name = tags.get("name")
    lat = el.get("lat") or el.get("center", {}).get("lat")
    lng = el.get("lon") or el.get("center", {}).get("lon")
    if not name or lat is None or lng is None:
        return None
    street = " ".join(filter(None, [tags.get("addr:street"), tags.get("addr:housenumber")]))
    city = " ".join(filter(None, [tags.get("addr:postcode"), tags.get("addr:city")]))
    raw_hours = tags.get("opening_hours", "")
    website = tags.get("website") or tags.get("contact:website") or tags.get("brand:website") or ""
    if is_ice_cafe(name, tags.get("cuisine", ""), website):
        return None
    rid = f"osm-{el['type']}-{el['id']}"
    if rid in EXTRA_WEBSITES:  # von Hand geprüft: gewinnt auch gegen eine tote OSM-Webseite
        website = EXTRA_WEBSITES[rid]["website"]
        # Von Hand geprüfte Zeiten gewinnen auch gegen falsche OSM-Zeiten (Maya Gröbenzell)
        raw_hours = EXTRA_WEBSITES[rid].get("opening_hours") or raw_hours
    if is_foreign_website(rid, website):
        website = ""
    chain = chain_key(tags)
    if chain and not website:
        website = CHAINS[chain]["website"]
    return {
        "id": rid,
        "name": name,
        "lat": lat,
        "lng": lng,
        "address": ", ".join(filter(None, [street, city])),
        "phone": tags.get("phone") or tags.get("contact:phone") or "",
        "website": website,
        "amenity": tags.get("amenity") or tags.get("shop", ""),
        "chain": chain,
        "opening_hours_raw": raw_hours,
        "hours": parse_opening_hours(raw_hours),
    }


def build_chain_query(pattern: str, lat: float, lng: float, radius_m: int) -> str:
    return (
        "[out:json][timeout:180];("
        + "".join(f'nwr["{field}"~"{pattern}",i](around:{radius_m},{lat},{lng});'
                  for field in ("name", "brand"))
        + ");out center tags;"
    )


def fetch_chain_branches(chain: str, lat: float, lng: float, radius_m: int) -> list[dict]:
    """Alle Filialen einer Kette im Umkreis (nur Treffer, die wirklich zur Kette gehören)."""
    query = build_chain_query(CHAINS[chain]["pattern"], lat, lng, radius_m)
    for attempt in range(3):
        found = _try_servers(query)
        if found:
            return [r for r in found if r["chain"] == chain]
        if attempt < 2:
            time.sleep(30)
    return []


# Größere Kreise (z. B. Berlin mit 22 km) schaffen die Overpass-Server nicht in
# einer Abfrage. Sie werden in Teilkreise mit TILE_RADIUS_M zerlegt.
MAX_QUERY_RADIUS_M = 17_000
TILE_RADIUS_M = 8_000


def tile_centers(lat: float, lng: float, radius_m: int, tile_m: int = TILE_RADIUS_M) -> list[tuple[float, float]]:
    """Mittelpunkte von Teilkreisen, die den großen Kreis lückenlos abdecken
    (quadratisches Raster, Abstand tile_m * Wurzel 2)."""
    step = tile_m * math.sqrt(2)
    n = math.ceil(radius_m / step)
    m_per_deg_lng = 111_320 * math.cos(math.radians(lat))
    centers = []
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            dx, dy = i * step, j * step
            if math.hypot(dx, dy) <= radius_m + tile_m:
                centers.append((lat + dy / 111_320, lng + dx / m_per_deg_lng))
    return centers


def _within(lat: float, lng: float, radius_m: int, r: dict) -> bool:
    dy = (r["lat"] - lat) * 111_320
    dx = (r["lng"] - lng) * 111_320 * math.cos(math.radians(lat))
    return math.hypot(dx, dy) <= radius_m


def fetch_restaurants(lat: float, lng: float, radius_m: int, rounds: int = 3,
                      pause_s: float = 30) -> list[dict]:
    """Fragt mehrere Overpass-Server, bis einer Ergebnisse liefert.

    Die kostenlosen Server sind oft überlastet, deshalb mehrere Runden mit Pause.
    Große Kreise werden in Teilkreise zerlegt.
    """
    if radius_m > MAX_QUERY_RADIUS_M:
        found: dict[str, dict] = {}
        centers = tile_centers(lat, lng, radius_m)
        failed = 0
        for k, (tlat, tlng) in enumerate(centers, 1):
            try:
                part = fetch_restaurants(tlat, tlng, TILE_RADIUS_M, rounds, pause_s)
            except RuntimeError as e:
                failed += 1
                print(f"Teilgebiet {k}/{len(centers)} übersprungen: {e}", file=sys.stderr)
                continue
            for r in part:
                if _within(lat, lng, radius_m, r):
                    found[r["id"]] = r
        if failed == len(centers):
            raise RuntimeError("Kein Overpass-Server hat Lokale geliefert")
        print(f"{len(centers)} Teilgebiete abgefragt ({failed} fehlgeschlagen), "
              f"{len(found)} Lokale", file=sys.stderr)
        return list(found.values())
    for attempt in range(rounds):
        result = _try_servers(build_query(lat, lng, radius_m))
        if result:
            return result
        if attempt < rounds - 1:
            print(f"Overpass: Runde {attempt + 1} ohne Ergebnis, warte {pause_s:.0f} s", file=sys.stderr)
            time.sleep(pause_s)
    raise RuntimeError("Kein Overpass-Server hat Lokale geliefert")


def _try_servers(query: str) -> list[dict]:
    for url in OVERPASS_URLS:
        try:
            resp = requests.post(url, data={"data": query},
                                 headers={"User-Agent": USER_AGENT}, timeout=200)
        except requests.RequestException as e:
            print(f"Overpass {url}: {e}", file=sys.stderr)
            continue
        if resp.status_code != 200:
            print(f"Overpass {url}: HTTP {resp.status_code} {resp.text[:300]!r}", file=sys.stderr)
            continue
        try:
            payload = resp.json()
        except ValueError:
            print(f"Overpass {url}: keine JSON-Antwort {resp.text[:300]!r}", file=sys.stderr)
            continue
        if payload.get("remark"):
            print(f"Overpass {url}: Hinweis {payload['remark']}", file=sys.stderr)
        restaurants = [r for r in map(element_to_restaurant, payload.get("elements", [])) if r]
        if restaurants:
            print(f"Overpass {url}: {len(restaurants)} Lokale", file=sys.stderr)
            return restaurants
        print(f"Overpass {url}: 0 Lokale", file=sys.stderr)
    return []


def fetch_ice_cuisine_ids(regions: list[dict]) -> set[str]:
    """Lokale in den Regionen, die laut OSM-Küche Eiscafés sind (für das Aufräumen)."""
    ids: set[str] = set()
    for g in regions:
        query = (f'[out:json][timeout:120];nwr["amenity"~"^({AMENITIES})$"]["cuisine"~"ice_cream"]["name"]'
                 f'(around:{int(g["radius_km"] * 1000)},{g["lat"]},{g["lng"]});out tags;')
        for url in OVERPASS_URLS:
            try:
                resp = requests.post(url, data={"data": query}, headers={"User-Agent": USER_AGENT}, timeout=150)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
            except (requests.RequestException, ValueError) as e:
                print(f"Overpass {url}: {e}", file=sys.stderr)
                continue
            if payload.get("remark"):  # Abfrage abgebrochen, Antwort unvollständig
                continue
            ids.update(f"osm-{el['type']}-{el['id']}" for el in payload.get("elements", [])
                       if is_ice_cafe(el["tags"]["name"], el["tags"].get("cuisine", ""),
                                      el["tags"].get("website") or el["tags"].get("contact:website") or ""))
            break
        else:
            print(f"Küchen-Angaben für {g['name']} nicht abrufbar, dort zählt nur der Name", file=sys.stderr)
    return ids


def build_search_query(text: str, regions: list[dict]) -> str:
    """OSM-Suche (alle Objekte, nicht nur Lokale): Name in den Regionen, und
    wenn der Text wie eine Adresse aussieht ("Straße 31, 82194"), die Adresse."""
    import re

    safe = re.sub(r'["\\]', "", text).strip()
    parts = []
    m = re.match(r"^(.+?)\s+(\d+\w?)\s*,\s*(\d{5})", safe)
    m2 = re.match(r"^(.+?)\s*,\s*(\d{5})$", safe)
    if m:
        street = m.group(1).replace("Str.", "Stra").replace("str.", "stra")
        parts.append(f'nwr["addr:postcode"="{m.group(3)}"]["addr:housenumber"="{m.group(2)}"]'
                     f'["addr:street"~"^{street}",i];')
    elif m2:  # ganze Straße ("Kirchenstraße, 82194"): alle Hausnummern mit Koordinaten
        street = m2.group(1).replace("Str.", "Stra").replace("str.", "stra")
        parts.append(f'nwr["addr:postcode"="{m2.group(2)}"]["addr:street"~"^{street}",i];')
    else:
        for g in regions:
            parts.append(f'nwr["name"~"{safe}",i](around:{int(g["radius_km"] * 1000)},{g["lat"]},{g["lng"]});')
    return "[out:json][timeout:120];(" + "".join(parts) + ");out center tags;"


def search_osm(text: str, regions: list[dict]) -> list[dict]:
    """Rohe OSM-Treffer: id, Koordinaten, Tags."""
    query = build_search_query(text, regions)
    for url in OVERPASS_URLS:
        try:
            resp = requests.post(url, data={"data": query}, headers={"User-Agent": USER_AGENT}, timeout=150)
            if resp.status_code == 200:
                els = resp.json().get("elements", [])
                if els or url == OVERPASS_URLS[-1]:
                    return els
        except (requests.RequestException, ValueError) as e:
            print(f"Overpass {url}: {e}", file=sys.stderr)
    return []

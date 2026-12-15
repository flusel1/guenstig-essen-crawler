"""Gefundene Restaurant-Webseiten (z. B. von metro.rest oder eatbu.com, das sind
Seiten, die den Lokalen selbst gehören) automatisch dem richtigen Lokal zuordnen.

Eingabe: webseiten_kandidaten.txt, eine Adresse pro Zeile. Jede Seite wird
einmal geladen; Name, Adresse und Koordinaten stehen dort maschinenlesbar
(JSON-LD) oder in der eingebetteten Karte. Dann wird in der Datenbank und in
OpenStreetMap im Umkreis von 150 m ein Lokal mit ähnlichem Namen gesucht.

Ausgabe: Vorschläge für webseiten_nachtrag.json (nichts wird gespeichert).
Kostenlos, ohne KI. Aufruf: Ort prüfen = "kandidaten"."""
from __future__ import annotations

import html as html_lib
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from .overture import distance_m, site, tokens

KANDIDATEN_PATH = Path(__file__).with_name("webseiten_kandidaten.txt")
NEAR_M = 150      # so nah muss das Lokal in der Karte liegen
OSM_TILE_M = 1500  # OpenStreetMap in Kreisen dieser Größe abfragen und wiederverwenden
# Platzhalter- und Testseiten des Baukastens, die kein echtes Lokal sind
JUNK_NAME = re.compile(r"\btest\b|\*hd\*|muster|demo", re.I)


def load_kandidaten(path: Path = KANDIDATEN_PATH) -> list[str]:
    urls, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        u = urlparse(line if "://" in line else "https://" + line)
        url = f"https://{u.netloc.lower()}/"
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _float(x) -> float | None:
    try:
        return float(str(x).replace(",", "."))
    except (TypeError, ValueError):
        return None


def parse_page(page: str) -> dict:
    """Name, Adresse, Telefon, lat/lng aus einer Lokal-Webseite."""
    info: dict = {}
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(html_lib.unescape(block.strip()))
        except ValueError:
            continue
        for d in _walk(data):
            geo = d.get("geo")
            if isinstance(geo, dict) and "lat" not in info:
                lat, lng = _float(geo.get("latitude")), _float(geo.get("longitude"))
                if lat and lng:
                    info["lat"], info["lng"] = lat, lng
            addr = d.get("address")
            if isinstance(addr, dict) and "address" not in info:
                street = (addr.get("streetAddress") or "").strip()
                city = " ".join(filter(None, [(addr.get("postalCode") or "").strip(),
                                              (addr.get("addressLocality") or "").strip()]))
                if street or city:
                    info["address"] = ", ".join(filter(None, [street, city]))
            if d.get("telephone") and "phone" not in info:
                info["phone"] = str(d["telephone"]).strip()
            if d.get("name") and "name" not in info and (d.get("address") or d.get("geo")):
                info["name"] = html_lib.unescape(str(d["name"])).strip()
    if "lat" not in info:  # Kartenbild: center=48.17,11.22 oder markers=...
        m = re.search(r'(?:center|markers|q|ll)=(?:[^&"\']*?%7C)?(-?\d{1,2}\.\d{3,})(?:,|%2C)(-?\d{1,3}\.\d{3,})',
                      page)
        if not m:
            m = re.search(r'"lat(?:itude)?"\s*:\s*"?(-?\d{1,2}\.\d{3,})"?\s*,\s*"(?:lng|lon|longitude)"\s*:\s*"?(-?\d{1,3}\.\d{3,})',
                          page)
        if m:
            info["lat"], info["lng"] = float(m.group(1)), float(m.group(2))
    if "name" not in info:
        m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', page, re.I) \
            or re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
        if m:
            info["name"] = html_lib.unescape(m.group(1)).split(" - ")[0].strip()
    return info


# Allerweltswörter, die allein kein Beweis für dasselbe Lokal sind
GENERIC = {"kebab", "kebap", "asia", "asian", "china", "sushi", "burger", "wirtshaus", "bistro",
           "grillhaus", "backerei", "konditorei", "taverna", "coffee", "more", "kitchen", "food",
           "munchen", "pizzahaus", "dner", "indisches", "griechisches", "italienisches"}


def similar(a: str, b: str) -> bool:
    ta, tb = tokens(a) - GENERIC, tokens(b) - GENERIC
    if ta & tb:
        return True
    # z. B. "Bei-Ling" ~ "Beiling": gleiche Buchstaben ohne Trennzeichen
    return bool(ta and tb and "".join(sorted(ta)) == "".join(sorted(tb)))


def in_region(lat: float, lng: float, regions: list[dict]) -> str:
    for g in regions:
        if distance_m(lat, lng, g["lat"], g["lng"]) <= g["radius_km"] * 1000:
            return g["name"]
    return ""


def match(cand: dict, places: list[dict]) -> tuple[dict | None, str]:
    """Bestes Lokal für die Webseite: ähnlicher Name in NEAR_M, sonst nichts.
    Lokale aus der Datenbank (auch Overture-Zwillinge) vor reinen OSM-Lokalen."""
    best, best_key = None, None
    for p in places:
        d = distance_m(cand["lat"], cand["lng"], p["lat"], p["lng"])
        if d > NEAR_M or not similar(cand["name"], p["name"]):
            continue
        key = (0 if p.get("in_db") else 1, d)
        if best_key is None or key < best_key:
            best, best_key = p, key
    if best:
        return best, f"{int(best_key[1])} m, Name passt"
    return None, ""


def decide(cand: dict, place: dict | None, prices: dict, checked: bool = True,
           replace_own: bool = False) -> tuple[str, dict | None]:
    """(Ergebnis-Text, Nachtrag-Eintrag oder None)."""
    url = cand["url"]
    if place is None:
        return "kein passendes Lokal in Karte/Datenbank (geschlossen oder fehlt in OSM?)", None
    own = place.get("website") or ""
    if own and site(own) == site(url):
        return f"schon bekannt ({place['id']})", None
    has_dishes = any(p >= 6 for p in prices.get(place["id"], []))
    if own and has_dishes:
        return f"hat schon eine Webseite mit Gerichten ({own}), bleibt", None
    if own and not checked:  # eigene Webseite erst einmal selbst lesen lassen
        return f"eigene Webseite noch nicht gelesen ({own}), bleibt vorerst", None
    if own and not replace_own:
        # Test 15.12.2026: 25 eatbu/metro-Seiten statt eigener Webseite brachten 24x keine
        # Speisekarte (meist nur Adresse/Kontakt). Eigene Webseite deshalb behalten.
        return f"hat eigene Webseite ({own}), bleibt", None
    entry = {"id": place["id"], "name": place["name"], "lat": round(place["lat"], 6),
             "lng": round(place["lng"], 6)}
    addr = place.get("address") or cand.get("address")
    if addr:
        entry["address"] = addr
    if cand.get("phone") and not place.get("phone"):
        entry["phone"] = cand["phone"]
    entry["website"] = url
    note = "Webseiten-Suche FFB/München 15.12.2026"
    if own:
        note += f": alte Webseite ohne Gerichte ({own})"
    entry["hinweis"] = note
    return ("ersetzt Webseite ohne Gerichte" if own else "neu zugeordnet"), entry


def run(store, fetcher, urls: list[str] | None = None, osm_fetch=None, out=sys.stderr) -> list[dict]:
    from .osm import EXTRA_WEBSITES
    if osm_fetch is None:
        from .osm import fetch_restaurants

        def osm_fetch(lat, lng, r):
            return fetch_restaurants(lat, lng, r, rounds=2, pause_s=15)
    urls = urls if urls is not None else load_kandidaten()
    regions = store.regions()
    tiles: list[tuple[float, float, list[dict]]] = []

    def osm_near(lat: float, lng: float) -> list[dict] | None:
        """OSM-Lokale um den Punkt, aus einem schon geladenen Kreis wenn möglich (None = gestört)."""
        for tlat, tlng, found in tiles:
            if distance_m(lat, lng, tlat, tlng) <= OSM_TILE_M - NEAR_M:
                return found
        try:
            found = osm_fetch(lat, lng, OSM_TILE_M)
        except RuntimeError as e:
            print(f"   OSM gestört: {e}", file=out)
            return None
        tiles.append((lat, lng, found))
        return found

    proposals: list[dict] = []
    taken: set[str] = set()
    counts: dict[str, int] = {}
    for url in urls:
        r = fetcher.get(url)
        if r is None:
            res = "Seite nicht erreichbar"
        else:
            cand = parse_page(r.text) | {"url": url}
            if "lat" not in cand or not cand.get("name"):
                res = "keine Koordinaten/Name auf der Seite"
                print(f"   (Seitenanfang: {r.text[:300]!r})", file=out)
            elif JUNK_NAME.search(cand["name"]):
                res = f"Testseite ({cand['name']})"
            elif not (reg := in_region(cand["lat"], cand["lng"], regions)):
                res = f"außerhalb der Regionen ({cand.get('address', '')})"
            elif url.rstrip("/") in {e["website"].rstrip("/") for e in EXTRA_WEBSITES.values()}:
                res = "steht schon im Nachtrag"
            else:
                places = [p | {"in_db": True} for p in store.restaurants_near(cand["lat"], cand["lng"], NEAR_M)]
                osm = osm_near(cand["lat"], cand["lng"])
                places += osm or []
                place, why = match(cand, places)
                prices = store.dish_prices([place["id"]]) if place else {}
                checked = True
                if place and place.get("in_db"):
                    row = store.known_restaurants([place["id"]]).get(place["id"], {})
                    checked = bool(row.get("checked_at"))
                if place is None and osm is None:
                    res, entry = "OpenStreetMap gestört, nicht entschieden", None
                elif place and place["id"] in taken:
                    res, entry = f"Lokal {place['id']} schon von anderer Seite belegt", None
                else:
                    res, entry = decide(cand, place, prices, checked)
                if entry:
                    taken.add(entry["id"])
                    proposals.append(entry)
                    res += f" -> {entry['name']} [{entry['id']}] ({why}, {reg})"
                res = f"{cand['name']} | {cand.get('address', '')} | {res}"
        key = res.split(" -> ")[0].split(" | ")[-1].split(" (")[0]
        counts[key] = counts.get(key, 0) + 1
        print(f"{url}  {res}", file=out)
    print("\nZusammenfassung:", file=out)
    for k, n in sorted(counts.items(), key=lambda x: -x[1]):
        print(f"  {n:4d}  {k}", file=out)
    print(f"\n{len(proposals)} Vorschläge für webseiten_nachtrag.json:", file=out)
    print("NACHTRAG-JSON-START", file=out)
    print(json.dumps(proposals, ensure_ascii=False, indent=2), file=out)
    print("NACHTRAG-JSON-ENDE", file=out)
    return proposals

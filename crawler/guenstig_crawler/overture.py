"""Zweite Quelle für Lokale: Overture Maps (freie Ortsdaten von Meta, Microsoft,
Foursquare u. a., Lizenz CDLA-Permissive 2.0, speichern erlaubt, Namensnennung
"Overture Maps Foundation"). Probe am 14.12.2026: an Schifferstadt, Eichenau und
Gröbenzell etwa doppelt so viele Lokale mit Webseite wie OpenStreetMap allein.

Eingelesen werden nur Lokale, die wir noch nicht haben (gleiche Webseite, oder
ähnlicher Name innerhalb von 150 m). Sie kommen ungeprüft (checked_at leer) in
die Datenbank; das tägliche Auffrischen liest dann ihre Speisekarte. Kostenlos."""
from __future__ import annotations

import math
import re
import sys
import unicodedata

from .eiscafe import is_ice_cafe
from .positionen import corrected

BUCKET = "overturemaps-us-west-2"
SAME_PLACE_M = 150
SAME_SITE_M = 1000  # gleiche Webseite in diesem Abstand = dasselbe Lokal
CHAIN_MIN = 3  # Webseite bei so vielen Lokalen im Gebiet = Kette/Sammelseite
CATEGORIES = {"restaurant", "casual_eatery", "fast_food_restaurant", "cafe", "coffee_shop",
              "bar", "pub", "food_court", "beer_garden", "bistro", "deli", "food_truck"}
# Keine eigene Webseite des Lokals: Verzeichnisse, Portale, Kurzlinks, Ketten-Startseiten
JUNK = ("gelbeseiten.", "branchenbuch", "placestars.", "share.google", "google.", "goo.gl",
        "facebook.", "instagram.", "tripadvisor.", "yelp.", "lieferando.", "pizza-taxi.",
        "speisekarte.", "restaurantguru.", "wolt.", "ubereats.", "tchibo.", "touri.de",
        "linktr.ee", "wikipedia.", "das-oertliche.", "dasoertliche.", "11880.", "meinestadt.",
        "golocal.", "cylex.", "opentable.", "thefork.", "quandoo.", "eathappy.")

STOP = {"restaurant", "ristorante", "pizzeria", "gaststatte", "gasthaus", "gasthof", "cafe",
        "bistro", "the", "zum", "zur", "der", "die", "das", "bar", "und", "imbiss", "grill",
        "trattoria", "taverne", "osteria", "lokal", "kuche", "haus", "pizza", "doner"}

# Von Hand bestätigte Doppelte (weg -> bleibt), die sich an Adresse und Name nicht erkennen lassen.
CONFIRMED = {
    # Fuoco Gilching ist nur in der Pollinger Str. 13, nicht in der Dornierstr. 2A (Michael, 2026-12-26)
    "osm-ovt-9bcc9bc9-d1bf-4a7e-9906-9a6d1e09be8f": "osm-node-2609959479",
}


def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(a))


def tokens(name: str) -> set[str]:
    s = unicodedata.normalize("NFKD", (name or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return {t for t in re.split(r"[^a-z0-9]+", s) if len(t) > 2 and t not in STOP}


def site(url: str) -> str:
    """Domain ohne www, z. B. 'flori-eichenau.de'."""
    s = re.sub(r"^[a-z]+://", "", (url or "").strip().lower())
    return s.split("/")[0].split("?")[0].removeprefix("www.")


def address_key(address: str) -> tuple[str, str]:
    """('hauptstr16', '82319') aus 'Hauptstrasse 16, 82319 Starnberg'; Straße leer ohne Hausnummer."""
    street, _, rest = (address or "").partition(",")
    s = unicodedata.normalize("NFKD", street.lower().replace("ß", "ss"))
    s = re.sub(r"str(asse|\.)", "str", "".join(c for c in s if not unicodedata.combining(c)))
    s = re.sub(r"[^a-z0-9]", "", s)
    plz = re.search(r"\b\d{5}\b", rest)
    return (s if re.search(r"[a-z].*\d", s) else "", plz.group() if plz else "")


def same_address(a: dict, b: dict) -> bool:
    """Gleiche Straße mit Hausnummer und gleiche Postleitzahl. Overture setzt
    manche Lokale über 1 km neben ihre Adresse (Alte Linde, Tokyo Sky)."""
    x, y = address_key(a.get("address") or ""), address_key(b.get("address") or "")
    return bool(x[0]) and bool(x[1]) and x == y


def clean_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    url = re.sub(r"^(https?://)([^/]+)", lambda m: m.group(1) + m.group(2).lower(), url)
    return re.sub(r"[?&]utm_[^#]*$", "", url)


def is_junk(url: str) -> bool:
    s = site(url)
    return not s or "." not in s or any(j in s for j in JUNK)


def usable(places: list[dict]) -> list[dict]:
    """Nur Lokale mit eigener Webseite; Ketten (gleiche Webseite ≥3x) fallen weg,
    gleiche Webseite in der Nähe nur einmal (z. B. zwei Einträge desselben China-Restaurants)."""
    out: list[dict] = []
    counts: dict[str, int] = {}
    for p in places:
        if p.get("website") and not is_junk(p["website"]):
            counts[site(p["website"])] = counts.get(site(p["website"]), 0) + 1
    for p in sorted(places, key=lambda p: -(p.get("confidence") or 0)):
        w = p.get("website")
        if not w or is_junk(w) or counts.get(site(w), 0) >= CHAIN_MIN:
            continue
        if any(site(o["website"]) == site(w)
               and (distance_m(o["lat"], o["lng"], p["lat"], p["lng"]) <= SAME_SITE_M
                    or same_address(o, p)) for o in out):
            continue
        out.append(p)
    return out


def already_known(p: dict, known: list[dict]) -> bool:
    """Haben wir das Lokal schon (aus OSM, Nachtrag oder früherem Overture-Import)?"""
    if f"osm-ovt-{p.get('id')}" in CONFIRMED:
        return True
    for k in known:
        d = distance_m(p["lat"], p["lng"], k["lat"], k["lng"])
        if (k.get("website") and site(k["website"]) == site(p["website"])
                and (d <= SAME_SITE_M or same_address(p, k))):
            return True
        if d <= SAME_PLACE_M and (tokens(p["name"]) & tokens(k["name"])):
            return True
    return False


def to_restaurant(p: dict) -> dict:
    return corrected({"id": "osm-ovt-" + p["id"], "name": p["name"], "lat": round(p["lat"], 6),
                      "lng": round(p["lng"], 6), "address": p.get("address", ""),
                      "phone": p.get("phone", ""), "website": p["website"], "hours": {}})


def latest_release(fs) -> str:
    rels = sorted(x.rsplit("/", 1)[-1] for x in fs.ls(f"{BUCKET}/release/"))
    return rels[-1]


def fetch_overture(lat: float, lng: float, radius_m: int, fs=None, release: str | None = None) -> list[dict]:
    """Lokale (Essen & Trinken, nicht geschlossen) im Kreis aus den Overture-Daten."""
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    import s3fs

    fs = fs or s3fs.S3FileSystem(anon=True, client_kwargs={"region_name": "us-west-2"})
    release = release or latest_release(fs)
    data = ds.dataset(f"{BUCKET}/release/{release}/theme=places/type=place/",
                      filesystem=fs, format="parquet")
    dlat = radius_m / 111000
    dlng = radius_m / (111000 * math.cos(math.radians(lat)))
    f = ((pc.field("bbox", "xmin") >= lng - dlng) & (pc.field("bbox", "xmax") <= lng + dlng)
         & (pc.field("bbox", "ymin") >= lat - dlat) & (pc.field("bbox", "ymax") <= lat + dlat))
    rows = data.to_table(columns=["id", "names", "basic_category", "websites", "phones",
                                  "addresses", "bbox", "confidence", "operating_status"],
                         filter=f).to_pylist()
    print(f"Overture {release}: {len(rows)} Orte im Gebiet", file=sys.stderr)
    return [p for p in map(row_to_place, rows)
            if p and distance_m(lat, lng, p["lat"], p["lng"]) <= radius_m]


def row_to_place(x: dict) -> dict | None:
    if x.get("basic_category") not in CATEGORIES:
        return None
    if x.get("operating_status") in ("permanently_closed", "temporarily_closed"):
        return None
    name = ((x.get("names") or {}).get("primary") or "").strip()
    if not name or is_ice_cafe(name, website=(x.get("websites") or [""])[0] or ""):
        return None
    b = x["bbox"]
    addr = (x.get("addresses") or [{}])[0] or {}
    street = addr.get("freeform") or ""
    city = " ".join(filter(None, [addr.get("postcode"), addr.get("locality")]))
    return {"id": str(x["id"]), "name": name,
            "lat": (b["ymin"] + b["ymax"]) / 2, "lng": (b["xmin"] + b["xmax"]) / 2,
            "website": clean_url((x.get("websites") or [""])[0]),
            "phone": (x.get("phones") or [""])[0] or "",
            "address": ", ".join(filter(None, [street, city])),
            "confidence": x.get("confidence") or 0}


def parse_target(text: str, regions: list[dict]) -> list[dict]:
    """'alle', ein Regionsname (Teil genügt) oder 'lat,lng,meter'."""
    text = text.strip()
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(\d+)\s*$", text)
    if m:
        return [{"name": text, "lat": float(m.group(1)), "lng": float(m.group(2)),
                 "radius_km": int(m.group(3)) / 1000}]
    if text.lower() == "alle":
        return regions
    return [g for g in regions if text.lower() in g["name"].lower()]


def import_overture(store, target: str, dry_run: bool = False, fetch=fetch_overture) -> int:
    targets = parse_target(target, store.regions())
    if not targets:
        print(f"Keine Region passt zu '{target}'", file=sys.stderr)
        return 0
    known = [r for r in store.restaurants_for_refresh() if r.get("lat") is not None]
    total = 0
    for g in targets:
        radius = int(g["radius_km"] * 1000)
        places = fetch(g["lat"], g["lng"], radius)
        good = usable(places)
        near = [k for k in known if distance_m(g["lat"], g["lng"], k["lat"], k["lng"]) <= radius + SAME_SITE_M]
        new = [p for p in good if not already_known(p, near)]
        print(f"== {g['name']}: Overture {len(places)} Lokale, {len(good)} mit eigener Webseite, "
              f"{len(good) - len(new)} schon bei uns, {len(new)} neu", file=sys.stderr)
        for p in new:
            print(f"   neu: {p['name']} | {p['website']} | {p.get('address', '')}", file=sys.stderr)
        if not dry_run and new:
            store.add_unchecked([to_restaurant(p) for p in new])
            known.extend(to_restaurant(p) for p in new)
        total += len(new)
    print(f"Overture: {total} neue Lokale {'gefunden (nur angezeigt)' if dry_run else 'eingetragen'}",
          file=sys.stderr)
    return total


def new_in_regions(names: str, regions: list[dict]):
    """Filter fürs Auffrischen: nur noch nie gelesene Overture-Lokale in den
    genannten Regionen (Komma-getrennt, Teil des Namens genügt)."""
    targets = [g for n in names.split(",") if n.strip() for g in parse_target(n, regions)]
    print("Nur neue Overture-Lokale in: " + ", ".join(g["name"] for g in targets), file=sys.stderr)

    def keep(r: dict) -> bool:
        return (str(r.get("id", "")).startswith("osm-ovt-") and not r.get("checked_at")
                and r.get("lat") is not None
                and any(distance_m(g["lat"], g["lng"], r["lat"], r["lng"]) <= g["radius_km"] * 1000
                        for g in targets))
    return keep

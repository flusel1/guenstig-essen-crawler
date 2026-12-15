"""Kostenlose Prüfung eines Ortes: Welche Lokale gibt es dort in OpenStreetMap
und was davon steht in Supabase? Hilft bei "In XY zeigt die App nichts an".
Fragt keine KI, kostet nichts."""
from __future__ import annotations

import json
import math
import sys

from .osm import EXTRA_WEBSITES, fetch_restaurants
from .supabase_store import SupabaseStore

MIN_PRICE = 6.0  # wie in der App


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(a))


def status(r: dict, known: dict, prices: dict) -> str:
    if not r["website"]:
        return "keine Webseite in OpenStreetMap"
    if r["id"] not in known or not known[r["id"]].get("checked_at", True):
        return "noch nicht geprüft"
    p = [x for x in prices.get(r["id"], []) if x >= MIN_PRICE]
    if not p:
        return "geprüft, keine Gerichte ab 6 € gefunden"
    return f"{len(p)} Gerichte ab {min(p):.2f} €"


def report(lat: float, lng: float, radius_m: int, store: SupabaseStore, out=sys.stdout) -> list[dict]:
    regions = store.regions()
    inside = [g["name"] for g in regions
              if distance_km(lat, lng, g["lat"], g["lng"]) <= g["radius_km"]]
    print(f"Ort {lat},{lng}: abgedeckt durch {', '.join(inside) or 'KEINE Region'}", file=out)
    try:
        found = fetch_restaurants(lat, lng, radius_m)
    except RuntimeError as e:  # Overpass gestört: dann wenigstens die Datenbank zeigen
        print(f"OpenStreetMap nicht erreichbar: {e}", file=out)
        found = []
    # Lokale, die nur in der Datenbank stehen (z. B. aus Overture), auch zeigen
    seen = {r["id"] for r in found}
    near = getattr(store, "restaurants_near", None)
    for d in (near(lat, lng, radius_m) if near else []):
        if d["id"] not in seen and distance_km(lat, lng, d["lat"], d["lng"]) * 1000 <= radius_m:
            found.append({"id": d["id"], "name": d["name"], "lat": d["lat"], "lng": d["lng"],
                          "website": d.get("website") or "", "amenity": "nur Datenbank"})
    for rid, e in EXTRA_WEBSITES.items():  # von Hand nachgetragen, fehlen in OSM
        if rid.startswith("osm-manuell") and distance_km(lat, lng, e["lat"], e["lng"]) * 1000 <= radius_m:
            found.append({"id": rid, "name": e["name"], "lat": e["lat"], "lng": e["lng"],
                          "website": e["website"], "amenity": "nachgetragen"})
    known = store.known_restaurants([r["id"] for r in found])
    prices = store.dish_prices(list(known))
    rows = []
    for r in sorted(found, key=lambda r: distance_km(lat, lng, r["lat"], r["lng"])):
        m = int(distance_km(lat, lng, r["lat"], r["lng"]) * 1000)
        s = status(r, known, prices)
        rows.append({"name": r["name"], "m": m, "status": s, "id": r["id"], "website": r["website"]})
        site = f"  {r['website']}" if r["website"] else ""
        print(f"{m:5d} m  {r['name']}  [{r['amenity']}, {r['id']}, {r['lat']:.5f},{r['lng']:.5f}]{site}  -> {s}", file=out)
    shown = sum(1 for x in rows if "Gerichte ab" in x["status"] and "keine" not in x["status"])
    print(f"{len(rows)} Lokale im Umkreis von {radius_m} m, davon {shown} mit Gerichten in der App",
          file=out)
    return rows


def db_report(lat: float, lng: float, radius_m: int, store: SupabaseStore, out=sys.stdout) -> dict:
    """Stand in der Datenbank im Umkreis: Lokale gesamt, mit Webseite, mit
    Gerichten (6–16 €). Gibt am Ende die Antwort von nearby() als eine
    JSON-Zeile aus, damit man die Filter der App damit nachspielen kann."""
    rows = [r for r in store.restaurants_in_box(lat, lng, radius_m)
            if distance_km(lat, lng, r["lat"], r["lng"]) * 1000 <= radius_m]
    prices = store.dish_prices([r["id"] for r in rows])
    with_web = [r for r in rows if r.get("website")]
    with_dishes = [r for r in rows if any(6 <= p <= 16 for p in prices.get(r["id"], []))]
    unchecked = [r for r in with_web if not r.get("checked_at")]
    print(f"Datenbank im Umkreis von {radius_m} m: {len(rows)} Lokale, {len(with_web)} mit Webseite, "
          f"{len(unchecked)} davon noch nie geprüft, {len(with_dishes)} mit Gerichten 6–16 €", file=out)
    near = [r for r in store.nearby(lat, lng, radius_m)
            if distance_km(lat, lng, r["lat"], r["lng"]) * 1000 <= radius_m]
    print("NEARBY_JSON " + json.dumps(near, ensure_ascii=False, separators=(",", ":")), file=out)
    return {"all": len(rows), "web": len(with_web), "dishes": len(with_dishes)}

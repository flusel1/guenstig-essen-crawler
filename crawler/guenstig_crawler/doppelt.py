"""Schutz vor doppelten Lokalen (Michael, 2026-12-25: beim Aufnehmen der
Landkreise Dachau und Starnberg, die an München und Fürstenfeldbruck grenzen).

Dieselbe OSM-Kennung wird ohnehin nur einmal gespeichert. Doppelt würde ein
Lokal nur, wenn es unter einer anderen Kennung schon da ist: aus Overture Maps
eingetragen und später auch in OpenStreetMap, oder in OpenStreetMap einmal als
Punkt und einmal als Gebäude."""
from __future__ import annotations

import sys
from difflib import SequenceMatcher

from .overture import CONFIRMED, SAME_PLACE_M, SAME_SITE_M, distance_m, same_address, site, tokens

# Sagen allein nichts über das Lokal: „Bäckerei Hartmann“ ist nicht „Jona-B Bäckerei“.
GENERIC = {"backerei", "konditorei", "metzgerei", "hotel", "biergarten", "asia", "sushi",
           "kebab", "burger", "bistrot", "steakhaus", "wirtshaus", "landgasthof", "sportgaststatte"}


def names(r: dict) -> set[str]:
    return tokens(r["name"]) - GENERIC


def similar_name(a: dict, b: dict) -> bool:
    """Gemeinsames Namenswort oder fast gleich geschrieben (Schloßgaststätte
    Leutstätten / Schlossgaststätte Leutstetten)."""
    x, y = (r["name"].strip().lower().replace("ß", "ss") for r in (a, b))
    return bool(names(a) & names(b)) or x == y or SequenceMatcher(None, x, y).ratio() >= 0.9


def in_overture(r: dict, k: dict) -> bool:
    """OSM-Lokal [r] ist der Overture-Eintrag [k]: gleiche Webseite in der Nähe
    oder ähnlicher Name am selben Ort (wie overture.already_known)."""
    d = distance_m(r["lat"], r["lng"], k["lat"], k["lng"])
    same_site = bool(site(r["website"])) and site(r["website"]) == site(k.get("website") or "")
    return (same_site and (d <= SAME_SITE_M or same_address(r, k))) or (d <= SAME_PLACE_M and bool(names(r) & names(k)))


def same_osm_place(a: dict, b: dict) -> bool:
    """Zwei OSM-Einträge für dasselbe Lokal: nah beieinander, gleiche Webseite
    und ähnlicher Name. Zwei Filialen oder zwei Lokale eines Hotels bleiben."""
    return (distance_m(a["lat"], a["lng"], b["lat"], b["lng"]) <= SAME_PLACE_M
            and bool(site(a.get("website") or "")) and site(a["website"]) == site(b.get("website") or "")
            and similar_name(a, b))


def without_duplicates(new: list[dict], store, lat: float, lng: float, radius_m: int) -> list[dict]:
    """Neue OSM-Lokale ohne die, die unter anderer Kennung schon gespeichert
    sind oder in der Liste selbst zweimal stehen."""
    near = getattr(store, "restaurants_near", None)
    if not new:
        return new
    stored = [k for k in (near(lat, lng, radius_m + 1000) if near else [])
              if k.get("lat") is not None and k.get("lng") is not None]
    overture = [k for k in stored if str(k["id"]).startswith("osm-ovt-")]
    osm = [k for k in stored if not str(k["id"]).startswith("osm-ovt-")]
    out: list[dict] = []
    for r in new:
        others = (k for k in [*osm, *out] if k["id"] != r["id"])
        if any(in_overture(r, k) for k in overture) or any(same_osm_place(r, k) for k in others):
            print(f"  schon unter anderer Kennung da: {r['name']} ({r['id']})", file=sys.stderr)
            continue
        out.append(r)
    return out


def remove_stored(store, wanted: list[str]) -> list[str]:
    """Gespeicherte Doppelte löschen (samt Gerichten). [wanted] sind Paare
    'weg=bleibt'. Gelöscht wird nur, wenn beide gespeichert sind und die Regeln
    oben sie weiterhin für dasselbe Lokal halten (oder von Hand bestätigt, CONFIRMED)."""
    rows = {r["id"]: r for r in store.restaurants_for_refresh() if r.get("lat") is not None}
    gone: list[str] = []
    for pair in wanted:
        drop, _, keep = (x.strip() for x in pair.partition("="))
        a, b = rows.get(drop), rows.get(keep)
        overture = [str(x).startswith("osm-ovt-") for x in (drop, keep)]
        if not a or not b or drop == keep or drop in gone or keep in gone or not (
                CONFIRMED.get(drop) == keep or (in_overture(b, a) if any(overture) else same_osm_place(a, b))):
            print(f"  übersprungen, nicht eindeutig: {pair}", file=sys.stderr)
            continue
        gone.append(drop)
        print(f"  weg: {a['name']} ({drop}), bleibt: {b['name']} ({keep}), {b.get('address') or ''}",
              file=sys.stderr)
    if gone:
        store.delete_restaurants(gone)
    print(f"{len(gone)} doppelte Lokale gelöscht", file=sys.stderr)
    return gone

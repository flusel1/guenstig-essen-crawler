"""Schutz vor doppelten Lokalen (Michael, 2026-12-25: beim Aufnehmen der
Landkreise Dachau und Starnberg, die an München und Fürstenfeldbruck grenzen).

Dieselbe OSM-Kennung wird ohnehin nur einmal gespeichert. Doppelt würde ein
Lokal nur, wenn es unter einer anderen Kennung schon da ist: aus Overture Maps
eingetragen und später auch in OpenStreetMap, oder in OpenStreetMap einmal als
Punkt und einmal als Gebäude."""
from __future__ import annotations

import sys

from .overture import SAME_PLACE_M, SAME_SITE_M, distance_m, site, tokens

# Sagen allein nichts über das Lokal: „Bäckerei Hartmann“ ist nicht „Jona-B Bäckerei“.
GENERIC = {"backerei", "konditorei", "metzgerei", "hotel", "biergarten", "asia", "sushi",
           "kebab", "burger", "bistrot", "steakhaus", "wirtshaus", "landgasthof", "sportgaststatte"}


def names(r: dict) -> set[str]:
    return tokens(r["name"]) - GENERIC


def in_overture(r: dict, k: dict) -> bool:
    """OSM-Lokal [r] ist der Overture-Eintrag [k]: gleiche Webseite in der Nähe
    oder ähnlicher Name am selben Ort (wie overture.already_known)."""
    d = distance_m(r["lat"], r["lng"], k["lat"], k["lng"])
    same_site = bool(site(r["website"])) and site(r["website"]) == site(k.get("website") or "")
    return (d <= SAME_SITE_M and same_site) or (d <= SAME_PLACE_M and bool(names(r) & names(k)))


def same_osm_place(a: dict, b: dict) -> bool:
    """Zwei OSM-Einträge für dasselbe Lokal: nah beieinander, gleiche Webseite
    und ähnlicher Name. Zwei Filialen oder zwei Lokale eines Hotels bleiben."""
    return (distance_m(a["lat"], a["lng"], b["lat"], b["lng"]) <= SAME_PLACE_M
            and bool(site(a.get("website") or "")) and site(a["website"]) == site(b.get("website") or "")
            and (bool(names(a) & names(b))
                 or a["name"].strip().lower() == b["name"].strip().lower()))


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

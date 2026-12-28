"""Berichtigte Standorte für Overture-Lokale.

Overture setzt manche Lokale bis zu 9 km neben ihre Adresse, vor allem in den
Mannheimer Quadraten („Q 4 18“). positionen.json enthält für sie den Punkt der
Hausadresse (Overture-Thema „addresses“, amtliche Adressen, Ausgabe 2026-12-16),
nur wo sie eindeutig ist und mehr als 250 m entfernt liegt. Kostenlos."""
from __future__ import annotations

import json
import sys
from pathlib import Path

POSITIONEN: dict[str, dict] = json.loads(
    (Path(__file__).parent / "positionen.json").read_text(encoding="utf-8"))


def corrected(r: dict) -> dict:
    """Lokal mit berichtigtem Standort, sonst unverändert."""
    p = POSITIONEN.get(r["id"])
    return {**r, "lat": p["lat"], "lng": p["lng"]} if p else r


def fix_stored(store, save: bool) -> list[str]:
    """Gespeicherte Lokale an ihre Adresse setzen; ohne [save] nur zeigen."""
    from .overture import distance_m

    moved: list[str] = []
    for r in store.restaurants_for_refresh():
        p = POSITIONEN.get(r["id"])
        if not p or r.get("lat") is None:
            continue
        d = distance_m(r["lat"], r["lng"], p["lat"], p["lng"])
        if d < 20:
            continue
        print(f"  {d:5.0f} m versetzt: {r['name']} ({r['id']}), {r.get('address') or ''}", file=sys.stderr)
        if save:
            store.save_position(r["id"], p["lat"], p["lng"])
        moved.append(r["id"])
    print(f"{len(moved)} Standorte {'berichtigt' if save else 'falsch (nur angezeigt)'}", file=sys.stderr)
    return moved

"""Überblick über den Datenbestand in Supabase (kostenlos, ohne KI, ändert nichts).

Zahlen gesamt und je Region: Lokale, mit Webseite, mit Gerichten, Gerichte,
Anteil mit englischem Namen und Kategorie, dazu eine grobe Schätzung des
Speicherplatzes (genau steht er im Supabase-Dashboard unter "Usage").
"""
from __future__ import annotations

import json
import math
import re
import sys

FREE_TIER_MB = 500
# Mehrere Kreise einer Gegend ("Ludwigshafen Nord", "... Süd") zusammenzählen.
_TEIL = re.compile(r"\s+(Nord|Süd|Mitte|West|Ost)$")


def region_group(name: str) -> str:
    return _TEIL.sub("", name)


def _km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, a)))


def region_of(r: dict, regions: list[dict]) -> str:
    """Erste Region, deren Kreis das Lokal enthält; sonst "außerhalb"."""
    for g in regions:
        if _km(r["lat"], r["lng"], g["lat"], g["lng"]) <= g["radius_km"]:
            return region_group(g["name"])
    return "außerhalb"


def _empty() -> dict:
    return {"lokale": 0, "mit_webseite": 0, "mit_gerichten": 0, "gerichte": 0,
            "englisch": 0, "kategorie": 0, "angebote": 0, "overture": 0}


def build_overview(restaurants: list[dict], dishes: list[dict], regions: list[dict]) -> dict:
    by_id: dict[str, str] = {}
    out: dict[str, dict] = {}
    total = _empty()
    for r in restaurants:
        reg = region_of(r, regions)
        by_id[r["id"]] = reg
        for s in (out.setdefault(reg, _empty()), total):
            s["lokale"] += 1
            s["mit_webseite"] += bool((r.get("website") or "").strip())
            s["overture"] += str(r.get("id", "")).startswith("osm-ovt-")
    with_dishes: set[str] = set()
    for d in dishes:
        reg = by_id.get(d["restaurant_id"], "außerhalb")
        for s in (out.setdefault(reg, _empty()), total):
            s["gerichte"] += 1
            s["englisch"] += d.get("name_en") is not None
            s["kategorie"] += bool(d.get("kind"))
            s["angebote"] += bool(d.get("special") or d.get("days") or d.get("valid_from")
                                  or d.get("valid_to") or d.get("time_from"))
        if d["restaurant_id"] not in with_dishes:
            with_dishes.add(d["restaurant_id"])
            for s in (out.setdefault(reg, _empty()), total):
                s["mit_gerichten"] += 1
    return {"gesamt": total, "regionen": dict(sorted(out.items(), key=lambda kv: -kv[1]["lokale"]))}


def freshness(restaurants: list[dict], dishes: list[dict], now: float | None = None) -> dict:
    """Wie alt sind die Gerichte? Zählt Lokale mit Gerichten nach dem letzten
    Abruf (checked_at): Ziel ist höchstens 2 Tage, bei Angeboten höchstens 1 Tag.
    Ketten-Wochenkarten (eigener Schritt) und Lokale ohne Webseite zählen extra."""
    from datetime import datetime
    import time

    now = time.time() if now is None else now
    offers: set[str] = set()
    has: set[str] = set()
    for d in dishes:
        has.add(d["restaurant_id"])
        if d.get("special") or d.get("days") or d.get("valid_from") or d.get("valid_to") or d.get("time_from"):
            offers.add(d["restaurant_id"])
    out = {"mit_gerichten": 0, "bis_1_tag": 0, "bis_2_tage": 0, "aelter_2_tage": 0,
           "aelter_4_tage": 0, "angebote_aelter_1_tag": 0, "nie_geprueft": 0,
           "ohne_webseite_oder_kette": 0}
    from .refresh import is_chain_site
    for r in restaurants:
        if r["id"] not in has:
            continue
        out["mit_gerichten"] += 1
        web = (r.get("website") or "").strip()
        if not web or is_chain_site(web):
            out["ohne_webseite_oder_kette"] += 1
            continue
        c = r.get("checked_at")
        if not c:
            out["nie_geprueft"] += 1
            out["aelter_2_tage"] += 1
            continue
        days = (now - datetime.fromisoformat(c).timestamp()) / 86400
        if days <= 1:
            out["bis_1_tag"] += 1
        elif days <= 2:
            out["bis_2_tage"] += 1
        else:
            out["aelter_2_tage"] += 1
        out["aelter_4_tage"] += days > 4
        out["angebote_aelter_1_tag"] += r["id"] in offers and days > 1
    return out


def estimate_mb(rows_bytes: int, row_count: int) -> float:
    """Grobe Schätzung des Platzes in Postgres: JSON-Größe der Daten plus
    etwa 40 Byte Verwaltung je Zeile, mal 1,5 für Indizes und Reserve."""
    return (rows_bytes + 40 * row_count) * 1.5 / 1_000_000


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f} %" if b else "-"


def print_overview(ov: dict, size_mb: float, extra: dict, file=None) -> None:
    file = file or sys.stderr
    head = (f"{'Region':<28}{'Lokale':>8}{'Webseite':>10}{'m.Gerichten':>13}"
            f"{'Gerichte':>10}{'Englisch':>10}{'Kategorie':>11}")

    def line(name: str, s: dict) -> str:
        return (f"{name:<28}{s['lokale']:>8}{s['mit_webseite']:>10}{s['mit_gerichten']:>13}"
                f"{s['gerichte']:>10}{_pct(s['englisch'], s['gerichte']):>10}"
                f"{_pct(s['kategorie'], s['gerichte']):>11}")

    print("UEBERSICHT", file=file)
    print(head, file=file)
    for name, s in ov["regionen"].items():
        print(line(name, s), file=file)
    print(line("GESAMT", ov["gesamt"]), file=file)
    g = ov["gesamt"]
    print(f"Davon aus Overture: {g['overture']} Lokale; Angebote/Tagesgerichte: {g['angebote']}", file=file)
    for k, v in extra.items():
        print(f"{k}: {v}", file=file)
    print(f"Speicher geschätzt: ca. {size_mb:.0f} MB von {FREE_TIER_MB} MB (Free Tier)", file=file)
    print("UEBERSICHT_JSON " + json.dumps({**ov, "speicher_mb": round(size_mb, 1), **extra},
                                          ensure_ascii=False), file=file)


def run(store) -> dict:
    restaurants = store._all("restaurants", {"select": "*", "order": "id"})
    dishes = store._all("dishes", {"select": "*", "order": "id"})
    areas = store._all("crawl_areas", {"select": "*", "order": "cell"})
    regions = store.regions()
    rows_bytes = sum(len(json.dumps(x, ensure_ascii=False).encode()) for x in restaurants + dishes + areas)
    size = estimate_mb(rows_bytes, len(restaurants) + len(dishes) + len(areas))
    ov = build_overview(restaurants, dishes, regions)
    extra = {"webseite_noch_nicht_gelesen": sum(1 for r in restaurants
                                               if (r.get("website") or "").strip() and not r.get("checked_at")),
             "app_gebiete": len(areas),
             "aktualitaet": freshness(restaurants, dishes)}
    print_overview(ov, size, extra)
    return ov

"""Eiscafés und Eisdielen gehören nicht in die Daten (Wunsch vom 22.12.2026).

Erkannt werden sie am Namen ("Eiscafé Venezia", "Gelateria ...") oder daran, dass
OpenStreetMap als Küche nur Eis und Süßes nennt. Lokale mit richtiger Küche
("Eiscafé & Pizzeria", "Bistro und Eiscafé") bleiben drin.
"""
from __future__ import annotations

import re
import sys
import unicodedata

ICE_NAME = re.compile(
    r"\beis\b"  # "Campo Eis", "Eis-Café", "Eis Paolo"
    r"|\beis(caf|kaf|diele|salon|manufaktur|laden|labor|palast|piraten|schleckerei|werkstatt|konditorei|cuisine|kult|lust|quartier)"
    r"|gelat[eio]"  # Gelato, Gelateria, Gelati, Cremagelato
    r"|\bice ?(cafe|caffe|cream)")
# Webadresse einer Eisdiele, auch wenn der Name nichts sagt ("Böer Thorsten", eiscafe-sardegna.de)
ICE_SITE = re.compile(r"^(https?://)?([^/]*[^a-z/])?(eis-?(cafe|caffe|diele|salon|manufaktur)|gelateria)", re.I)
FOOD_NAME = re.compile(
    r"restaurant|ristorante|ristau|pizz|pinsa|pinser|trattoria|osteria|taverna|bistro|gasthaus|gasthof|gaststatte"
    r"|wirtshaus|imbiss|burger|grill|pasta|kebap|kebab|doner|sushi|mittagstisch")
SWEET_CUISINES = {"ice_cream", "gelato", "frozen_yogurt", "dessert", "cake", "coffee_shop", "coffee",
                  "waffle", "bubble_tea", "juice", "pastry"}
FOOD_CUISINES = {"pizza", "pasta", "burger", "kebab", "regional", "german", "asian", "sushi", "chicken",
                 "fish", "steak_house", "schnitzel", "sandwich"}


def _plain(text: str) -> str:
    s = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def is_ice_cafe(name: str, cuisine: str = "", website: str = "") -> bool:
    """name: Name des Lokals, cuisine: OSM-Angabe wie "ice_cream;coffee_shop".
    Auch die Webadresse kann eine richtige Küche verraten (trattoria-familato.berlin)
    oder eine Eisdiele (eiscafe-sardegna.de)."""
    plain = _plain(name)
    kitchen = {c.strip() for c in (cuisine or "").lower().split(";") if c.strip()}
    if FOOD_NAME.search(plain) or FOOD_NAME.search(_plain(website)) or kitchen & FOOD_CUISINES:
        return False
    if ICE_NAME.search(plain) or ICE_SITE.search(website or ""):
        return True
    return "ice_cream" in kitchen and kitchen <= SWEET_CUISINES


def clean_up(store, delete: bool = False) -> list[dict]:
    """Gespeicherte Eiscafés auflisten, mit delete=True samt Gerichten löschen.
    Die Küche steht nicht in der Datenbank; solche Lokale kommen aus OpenStreetMap dazu."""
    from .osm import fetch_ice_cuisine_ids

    tagged = fetch_ice_cuisine_ids(store.regions())
    rows = [r for r in store.all_names()
            if is_ice_cafe(r["name"], website=r.get("website") or "") or r["id"] in tagged]
    prices = store.dish_prices([r["id"] for r in rows])
    # Nur über die Küche erkannt, aber mit Gerichten: Cafés mit richtiger Karte
    # (z. B. Fräulein Menke) behalten
    rows = [r for r in rows if is_ice_cafe(r["name"], website=r.get("website") or "") or not prices.get(r["id"])]
    for r in sorted(rows, key=lambda r: (-len(prices.get(r["id"], [])), r["name"])):
        print(f"  {r['name']} | {len(prices.get(r['id'], []))} Gerichte | {r['id']} | "
              f"{r.get('address') or ''} | {r.get('website') or ''}", file=sys.stderr)
    print(f"{len(rows)} Eiscafés gespeichert, davon {sum(1 for r in rows if prices.get(r['id']))} "
          f"mit Gerichten", file=sys.stderr)
    if delete:
        store.delete_restaurants([r["id"] for r in rows])
        print(f"{len(rows)} Eiscafés gelöscht", file=sys.stderr)
    return rows

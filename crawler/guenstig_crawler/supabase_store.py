"""Speichern in Supabase über die REST-Schnittstelle (PostgREST).

Braucht SUPABASE_URL (API URL) und SUPABASE_SERVICE_KEY (der "Secret key",
sb_secret_..., nur als GitHub-Secret, niemals in der App).
"""
from __future__ import annotations

import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

from .kategorie import rule_kind


class SupabaseStore:
    def __init__(self, url: str | None = None, key: str | None = None,
                 session: requests.Session | None = None):
        base = (url or os.environ["SUPABASE_URL"]).strip().rstrip("/")
        base = base.removesuffix("/rest/v1")  # falls die URL schon mit /rest/v1 eingetragen wurde
        self.url = base + "/rest/v1"
        key = key or os.environ["SUPABASE_SERVICE_KEY"]
        self.web_hours_column = True
        self.kind_column = True
        self.session = session or requests.Session()
        self.session.headers.update({
            # Neue Supabase-Schlüssel (sb_secret_...) gehören nur in den
            # apikey-Header, nicht in "Authorization: Bearer".
            "apikey": key,
            "Content-Type": "application/json",
        })

    def _check(self, r: requests.Response) -> requests.Response:
        if r.status_code >= 300:
            raise RuntimeError(f"Supabase {r.request.method} {r.url}: {r.status_code} {r.text[:300]}")
        return r

    def pending_areas(self, limit: int, recrawl_days: int = 7) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=recrawl_days)).isoformat()
        r = self.session.get(f"{self.url}/crawl_areas", params={
            "select": "cell,lat,lng,requests",
            "or": f"(last_crawled_at.is.null,last_crawled_at.lt.{cutoff})",
            "order": "requests.desc,last_request.desc",
            "limit": str(limit),
        }, timeout=30)
        return self._check(r).json()

    def add_area(self, lat: float, lng: float) -> None:
        cell_lat, cell_lng = round(lat, 2), round(lng, 2)
        r = self.session.post(f"{self.url}/crawl_areas",
                              headers={"Prefer": "resolution=ignore-duplicates"},
                              json={"cell": f"{cell_lat},{cell_lng}", "lat": cell_lat, "lng": cell_lng},
                              timeout=30)
        self._check(r)

    def mark_area_crawled(self, cell: str) -> None:
        r = self.session.patch(f"{self.url}/crawl_areas", params={"cell": f"eq.{cell}"},
                               json={"last_crawled_at": datetime.now(timezone.utc).isoformat()},
                               timeout=30)
        self._check(r)

    def known_restaurants(self, ids: list[str]) -> dict[str, dict]:
        """id -> {fingerprint, checked_at} für bereits gespeicherte Lokale."""
        result: dict[str, dict] = {}
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            for attempt in range(3):  # Supabase antwortet manchmal langsam
                try:
                    r = self.session.get(f"{self.url}/restaurants", params={
                        "select": "id,fingerprint,checked_at,website,hours",
                        "id": "in.(" + ",".join(chunk) + ")",
                    }, timeout=60)
                    break
                except requests.Timeout:
                    if attempt == 2:
                        raise
                    time.sleep(10)
            for row in self._check(r).json():
                result[row["id"]] = row
        return result

    def save_restaurant(self, restaurant: dict, fingerprint: dict, dishes: list[dict] | None) -> None:
        """Restaurant speichern. dishes=None heißt: Karte unverändert, Gerichte behalten."""
        row = {k: restaurant[k] for k in ("id", "name", "lat", "lng", "address", "phone", "website", "hours")}
        if not row["phone"]:
            row.pop("phone")  # eine von der Webseite gelesene Nummer nicht mit leer überschreiben
        row["fingerprint"] = fingerprint
        row["checked_at"] = datetime.now(timezone.utc).isoformat()
        if "web_hours" in restaurant and self.web_hours_column:
            row["web_hours"] = restaurant["web_hours"]
        r = self.session.post(f"{self.url}/restaurants",
                              headers={"Prefer": "resolution=merge-duplicates"},
                              json=row, timeout=30)
        if r.status_code >= 300 and "web_hours" in row and "web_hours" in r.text:
            # Spalte noch nicht angelegt (SQL aus supabase/oeffnungszeiten_webseite.sql fehlt)
            print("    Hinweis: Spalte web_hours fehlt in Supabase, Öffnungszeiten werden "
                  "nicht gespeichert", file=sys.stderr)
            self.web_hours_column = False
            row.pop("web_hours")
            r = self.session.post(f"{self.url}/restaurants",
                                  headers={"Prefer": "resolution=merge-duplicates"},
                                  json=row, timeout=30)
        self._check(r)
        if dishes is None:
            return
        self._check(self.session.delete(f"{self.url}/dishes",
                                        params={"restaurant_id": f"eq.{restaurant['id']}"}, timeout=30))
        # Gleiches Gericht (Name und Preis) nur einmal speichern.
        unique: dict[tuple, dict] = {}
        for d in dishes:
            unique.setdefault((str(d["name"]).strip().lower(), d["price"]), d)
        dishes = list(unique.values())
        if not dishes:
            return
        rows = [{
            "restaurant_id": restaurant["id"],
            "name": d["name"],
            "price": d["price"],
            "category": d.get("category", "Sonstiges"),
            "vegetarian": d.get("vegetarian", False),
            "days": d.get("days", []),
            "time_from": d.get("from"),
            "time_to": d.get("to"),
            "valid_from": d.get("validFrom"),
            "valid_to": d.get("validTo"),
            "special": d.get("special"),
            "source": d.get("source"),
            "checked": datetime.now(timezone.utc).date().isoformat(),
            # Englische Namen von unveränderten Gerichten behalten (spart Groq).
            # Immer beide Felder setzen: Supabase verlangt in einer Sammel-
            # Einfügung bei allen Zeilen dieselben Felder (sonst Fehler 400).
            "name_en": d.get("name_en") or None,
            "special_en": d.get("special_en") or None,
            # Kategorie (Pizza, Pasta, ...): behalten oder per Stichwort; den
            # Rest ordnet der Schritt --classify kostenlos über Groq ein.
            "kind": d.get("kind") or rule_kind(d["name"]),
        } for d in dishes]
        if not self.kind_column:
            for row in rows:
                row.pop("kind")
        r = self.session.post(f"{self.url}/dishes", json=rows, timeout=30)
        if r.status_code >= 300 and self.kind_column and "kind" in r.text:
            # Spalte noch nicht angelegt (supabase/kategorien.sql fehlt)
            print("    Hinweis: Spalte kind fehlt in Supabase, Kategorien werden "
                  "nicht gespeichert", file=sys.stderr)
            self.kind_column = False
            for row in rows:
                row.pop("kind")
            r = self.session.post(f"{self.url}/dishes", json=rows, timeout=30)
        self._check(r)

    def add_unchecked(self, restaurants: list[dict]) -> None:
        """Neue Lokale ungeprüft eintragen (checked_at leer): das Auffrischen liest
        dann ihre Speisekarte. Vorhandene Lokale bleiben unverändert."""
        rows = [{**{k: r[k] for k in ("id", "name", "lat", "lng", "address", "phone", "website", "hours")},
                 "fingerprint": {}, "checked_at": None} for r in restaurants]
        for i in range(0, len(rows), 200):
            r = self.session.post(f"{self.url}/restaurants",
                                  headers={"Prefer": "resolution=ignore-duplicates"},
                                  json=rows[i:i + 200], timeout=60)
            self._check(r)

    def _all(self, table: str, params: dict, page: int = 1000) -> list[dict]:
        rows: list[dict] = []
        while True:
            r = self.session.get(f"{self.url}/{table}", params={
                **params, "limit": str(page), "offset": str(len(rows))}, timeout=60)
            chunk = self._check(r).json()
            rows.extend(chunk)
            if len(chunk) < page:
                return rows

    def _dishes_of_ids(self, ids: list[str], select: str) -> list[dict]:
        """Gerichte zu vielen Lokalen, vollständig. Supabase liefert je Anfrage
        höchstens 1000 Zeilen: 100 Lokale mit allen Gerichten 6–16 € sind oft
        mehr, ohne Weiterblättern fehlten dann Lokale (sie galten als "ohne
        Gerichte", z. B. beim Öffnungszeiten-Nachtrag, Dezember 2026)."""
        rows: list[dict] = []
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            rows.extend(self._all("dishes", {"select": select, "order": "id",
                                             "restaurant_id": "in.(" + ",".join(chunk) + ")"}))
        return rows

    def _ids_with_dishes(self, ids: list[str]) -> set[str]:
        return {row["restaurant_id"] for row in self._dishes_of_ids(ids, "restaurant_id")}

    def restaurants_for_refresh(self) -> list[dict]:
        """Alle Lokale mit Webseite, dazu ob sie Gerichte/Angebote haben und
        wann das früheste Angebot abläuft (für die Reihenfolge beim Auffrischen)."""
        extra = ",web_hours_text" if self.has_text_column() else ""
        rows = self._all("restaurants", {
            "select": "id,name,lat,lng,address,phone,website,hours,web_hours,fingerprint,checked_at" + extra,
            "website": "neq.", "order": "id"})
        info: dict[str, dict] = {}
        for d in self._all("dishes", {"select": "restaurant_id,name,price,days,time_from,valid_from,valid_to,special,checked,source",
                                      "order": "id"}):
            i = info.setdefault(d["restaurant_id"], {"dishes": 0, "offers": 0, "valid_to": None,
                                                     "regular_prices": []})
            i["dishes"] += 1
            if d.get("name") and d.get("source"):  # für gerichte.menu_switched
                i.setdefault("names", {}).setdefault(d["source"], []).append(d["name"])
            key = (" ".join(str(d.get("name") or "").lower().split()), float(d.get("price") or 0),
                   str(d.get("days") or ""), d.get("time_from") or "", d.get("valid_from") or "")
            seen = i.setdefault("_seen", set())
            if key in seen:
                i["duplicates"] = True
            seen.add(key)
            if d.get("days") or d.get("time_from") or d.get("valid_from") or d.get("valid_to") or d.get("special"):
                i["offers"] += 1
            else:
                i["regular_prices"].append(float(d.get("price") or 0))
            c = d.get("checked")
            if c and (i.get("oldest_checked") is None or c < i["oldest_checked"]):
                i["oldest_checked"] = c
            if d.get("valid_to") and (i["valid_to"] is None or d["valid_to"] < i["valid_to"]):
                i["valid_to"] = d["valid_to"]
        for i in info.values():
            i.pop("_seen", None)
        for row in rows:
            row.update(info.get(row["id"], {"dishes": 0, "offers": 0, "valid_to": None,
                                            "regular_prices": []}))
        return rows

    def all_names(self) -> list[dict]:
        """Alle Lokale mit Name, Adresse und Webseite."""
        return self._all("restaurants", {"select": "id,name,address,website", "order": "id"})

    def delete_restaurants(self, ids: list[str]) -> None:
        """Lokale löschen, ihre Gerichte löscht die Datenbank mit (on delete cascade)."""
        for i in range(0, len(ids), 100):
            self._check(self.session.delete(f"{self.url}/restaurants", params={
                "id": "in.(" + ",".join(ids[i:i + 100]) + ")"}, timeout=60))

    def restaurants_near(self, lat: float, lng: float, radius_m: int) -> list[dict]:
        """Alle gespeicherten Lokale im Rechteck um den Kreis (grob, Feinschnitt macht der Aufrufer)."""
        dlat = radius_m / 111_000
        dlng = radius_m / (111_000 * max(0.2, math.cos(math.radians(lat))))
        return self._all("restaurants", {
            "select": "id,name,lat,lng,address,website",
            "and": f"(lat.gte.{lat - dlat},lat.lte.{lat + dlat},lng.gte.{lng - dlng},lng.lte.{lng + dlng})",
            "order": "id"})

    def find_by_name(self, text: str, limit: int = 20) -> list[dict]:
        """Lokale, deren Name den Text enthält (Groß-/Kleinschreibung egal)."""
        r = self.session.get(f"{self.url}/restaurants", params={
            "select": "id,name,lat,lng,address,website,fingerprint,checked_at,hours,web_hours",
            "name": f"ilike.*{text}*", "order": "name", "limit": str(limit)}, timeout=30)
        return self._check(r).json()

    def count_without_hours(self) -> tuple[int, int]:
        """(Lokale mit Gerichten, davon ohne bekannte Öffnungszeiten)."""
        total, unknown, _ = self.count_without_hours_detail()
        return total, unknown

    def count_without_hours_detail(self) -> tuple[int, int, int]:
        """(Lokale mit Gerichten, davon ohne Zeiten, davon Webseite noch nicht durchsucht)."""
        with_dishes: set[str] = set()
        offset = 0
        while True:
            r = self.session.get(f"{self.url}/dishes", params={
                "select": "restaurant_id", "order": "id", "limit": "1000", "offset": str(offset)}, timeout=60)
            rows = self._check(r).json()
            if not rows:
                break
            offset += len(rows)
            with_dishes.update(row["restaurant_id"] for row in rows)
        unknown: set[str] = set()
        unsearched: set[str] = set()
        offset = 0
        while True:
            r = self.session.get(f"{self.url}/restaurants", params={
                "select": "id,web_hours", "hours": "eq.{}", "or": "(web_hours.is.null,web_hours.eq.{})",
                "order": "id", "limit": "1000", "offset": str(offset)}, timeout=60)
            rows = self._check(r).json()
            if not rows:
                break
            offset += len(rows)
            unknown.update(row["id"] for row in rows)
            unsearched.update(row["id"] for row in rows if row.get("web_hours") is None)
        return len(with_dishes), len(with_dishes & unknown), len(with_dishes & unsearched)

    def dishes_of(self, restaurant_id: str) -> list[dict]:
        """Gespeicherte Gerichte eines Lokals im Format des Crawlers."""
        r = self.session.get(f"{self.url}/dishes", params={
            # "*" statt Spaltenliste: klappt auch, solange die Spalte kind fehlt
            "select": "*",
            "restaurant_id": f"eq.{restaurant_id}"}, timeout=30)
        result = []
        for row in self._check(r).json():
            d = {"name": row["name"], "price": row["price"], "category": row.get("category") or "Sonstiges",
                 "vegetarian": bool(row.get("vegetarian")), "source": row.get("source")}
            for src, dst in (("days", "days"), ("time_from", "from"), ("time_to", "to"),
                             ("valid_from", "validFrom"), ("valid_to", "validTo"), ("special", "special"),
                             ("name_en", "name_en"), ("special_en", "special_en"),
                             ("kind", "kind")):
                if row.get(src):
                    d[dst] = row[src]
            result.append(d)
        return result

    def recheck_empty_between(self, start_iso: str, end_iso: str, keep_fingerprint: bool = False) -> int:
        """Lokale ohne Gerichte, die in diesem Zeitraum geprüft wurden, als
        "nie geprüft" markieren: Das Auffrischen wertet sie beim nächsten Lauf
        komplett neu aus. (Reparatur nach dem Speicherfehler vom 11.12.2026.)
        keep_fingerprint=True: nur "geprüft am" löschen. Dann werden sie bald
        neu abgerufen, die KI aber nur gefragt, wenn sich die Preiszeilen
        geändert haben (z. B. Bestellshops, die jetzt per Browser lesbar sind)."""
        rows = self._all("restaurants", {"select": "id", "order": "id",
                                         "and": f"(checked_at.gte.{start_iso},checked_at.lte.{end_iso})"})
        ids = [row["id"] for row in rows]
        with_dishes = self._ids_with_dishes(ids)
        empty = [x for x in ids if x not in with_dishes]
        for i in range(0, len(empty), 100):
            chunk = empty[i:i + 100]
            self._check(self.session.patch(f"{self.url}/restaurants",
                                           params={"id": "in.(" + ",".join(chunk) + ")"},
                                           json=({"checked_at": None} if keep_fingerprint
                                                 else {"fingerprint": {}, "checked_at": None}),
                                           timeout=30))
        return len(empty)

    def forget_empty_since(self, since_iso: str) -> int:
        """Lokale ohne Gerichte, die seit since_iso geprüft wurden, löschen,
        damit der Crawler sie erneut versucht (z. B. nach einem KI-Fehler)."""
        r = self.session.get(f"{self.url}/restaurants", params={
            "select": "id", "checked_at": f"gte.{since_iso}"}, timeout=30)
        ids = [row["id"] for row in self._check(r).json()]
        if not ids:
            return 0
        with_dishes = self._ids_with_dishes(ids)
        empty = [x for x in ids if x not in with_dishes]
        for i in range(0, len(empty), 100):
            chunk = empty[i:i + 100]
            self._check(self.session.delete(f"{self.url}/restaurants",
                                            params={"id": "in.(" + ",".join(chunk) + ")"}, timeout=30))
        return len(empty)

    def dish_prices(self, ids: list[str]) -> dict[str, list[float]]:
        """restaurant_id -> Preise der gespeicherten Gerichte."""
        result: dict[str, list[float]] = {}
        for row in self._dishes_of_ids(ids, "restaurant_id,price"):
            result.setdefault(row["restaurant_id"], []).append(row["price"])
        return result

    def restaurants_in_box(self, lat: float, lng: float, radius_m: int) -> list[dict]:
        """Alle gespeicherten Lokale im Quadrat um den Punkt (mit oder ohne Gerichte)."""
        d = radius_m / 111320.0
        e = d / math.cos(math.radians(lat))
        return self._all("restaurants", {
            "select": "id,name,lat,lng,website,hours,checked_at",
            "and": f"(lat.gte.{lat - d},lat.lte.{lat + d},lng.gte.{lng - e},lng.lte.{lng + e})"})

    def nearby(self, lat: float, lng: float, radius_m: int) -> list[dict]:
        """Genau das, was die App von der Datenbank bekommt."""
        r = self.session.post(f"{self.url}/rpc/nearby",
                              json={"p_lat": lat, "p_lng": lng, "p_radius_m": radius_m}, timeout=60)
        return self._check(r).json()

    def regions(self) -> list[dict]:
        r = self.session.get(f"{self.url}/regions", params={"select": "name,lat,lng,radius_km"}, timeout=30)
        return self._check(r).json()

    def restaurants_needing_hours(self, limit: int) -> list[dict]:
        """Lokale mit Gerichten, aber ohne Öffnungszeiten aus OSM, deren Webseite
        noch nicht nach Öffnungszeiten durchsucht wurde (web_hours ist leer/null)."""
        result: list[dict] = []
        offset = 0
        while len(result) < limit:
            r = self.session.get(f"{self.url}/restaurants", params={
                "select": "id,name,website",
                "hours": "eq.{}", "web_hours": "is.null", "website": "neq.",
                "order": "id", "limit": "500", "offset": str(offset),
            }, timeout=30)
            rows = self._check(r).json()
            if not rows:
                break
            offset += len(rows)
            ids = [row["id"] for row in rows]
            with_dishes = self._ids_with_dishes(ids)
            result.extend(row for row in rows if row["id"] in with_dishes)
        return result[:limit]

    def restaurants_with_osm_hours(self) -> list[dict]:
        """Lokale mit Gerichten, Webseite und Öffnungszeiten aus OSM (nur lesen)."""
        extra = ",web_hours_text" if self.has_text_column() else ""
        rows = self._all("restaurants", {"select": "id,name,address,website,hours,web_hours" + extra,
                                         "hours": "neq.{}", "website": "neq.", "order": "id"})
        rows = [r for r in rows if r.get("hours") and (r.get("website") or "").strip()]
        with_dishes = self._ids_with_dishes([r["id"] for r in rows])
        return [r for r in rows if r["id"] in with_dishes]

    def reset_empty_web_hours(self) -> int:
        """Lokale ohne OSM-Zeiten, auf deren Webseite nichts gefunden wurde
        (web_hours = {}), wieder als "noch nicht gesucht" markieren."""
        r = self.session.patch(f"{self.url}/restaurants",
                               params={"hours": "eq.{}", "web_hours": "eq.{}", "select": "id"},
                               headers={"Prefer": "return=representation"},
                               json={"web_hours": None}, timeout=60)
        return len(self._check(r).json())

    def all_web_hours(self) -> list[dict]:
        """Alle Lokale mit gespeicherten Webseiten-Öffnungszeiten."""
        return self._all("restaurants", {"select": "id,name,web_hours",
                                         "web_hours": "not.is.null", "order": "id"})

    def forget_fingerprints(self, ids: list[str]) -> None:
        """Karten gelten als geändert und fällig: Das Auffrischen liest sie als Nächstes
        komplett neu. Die gespeicherten Gerichte bleiben bis dahin stehen."""
        for i in range(0, len(ids), 100):
            self._check(self.session.patch(f"{self.url}/restaurants",
                                           params={"id": "in.(" + ",".join(ids[i:i + 100]) + ")"},
                                           json={"fingerprint": {}, "checked_at": None}, timeout=60))

    def clear_web_hours(self, ids: list[str]) -> None:
        """Webseiten-Zeiten löschen: der Nachtrag liest sie dann neu."""
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            r = self.session.patch(f"{self.url}/restaurants",
                                   params={"id": "in.(" + ",".join(chunk) + ")"},
                                   json={"web_hours": None}, timeout=60)
            self._check(r)

    def save_hours(self, restaurant_id: str, hours: dict) -> None:
        """Haupt-Öffnungszeiten setzen (sonst aus OSM), z. B. von Hand geprüfte."""
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"hours": hours}, timeout=30)
        self._check(r)

    def has_text_column(self) -> bool:
        """Gibt es die Spalte web_hours_text schon (supabase/webseiten_zeiten_text.sql)?"""
        r = self.session.get(f"{self.url}/restaurants",
                             params={"select": "web_hours_text", "limit": "1"}, timeout=30)
        return r.status_code < 300

    def save_text_hours(self, restaurant_id: str, hours: dict | None, text: str | None) -> None:
        """Aus dem Webseiten-Text gelesene Zeiten mit dem Fingerabdruck des Textes."""
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"web_hours": hours or None, "web_hours_text": text}, timeout=30)
        self._check(r)

    def mark_text_hours_changed(self, restaurant_id: str) -> None:
        """Text geändert: Zeiten behalten, der tägliche Nachtrag liest sie neu."""
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"web_hours_text": "neu"}, timeout=30)
        self._check(r)

    def save_web_hours(self, restaurant_id: str, hours: dict | None) -> None:
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"web_hours": hours}, timeout=30)
        self._check(r)

    def texts_without_english(self, limit: int,
                              restaurant_ids: list[str] | None = None) -> dict[str, set[str]]:
        """Verschiedene Gerichtnamen und Angebote, denen die englische Fassung fehlt
        (höchstens `limit` Texte zusammen). Mit restaurant_ids nur deren Gerichte."""
        names: set[str] = set()
        specials: set[str] = set()

        def add(rows: list[dict]) -> None:
            for row in rows:
                if len(names) + len(specials) >= limit:
                    return
                if row.get("name_en") is None and row.get("name"):
                    names.add(row["name"])
                if row.get("special") and row.get("special_en") is None:
                    specials.add(row["special"])

        params = {"select": "name,special,name_en,special_en",
                  "or": "(name_en.is.null,and(special.not.is.null,special_en.is.null))"}
        if restaurant_ids is not None:
            for i in range(0, len(restaurant_ids), 100):
                if len(names) + len(specials) >= limit:
                    break
                chunk = restaurant_ids[i:i + 100]
                r = self.session.get(f"{self.url}/dishes", params={
                    **params, "restaurant_id": "in.(" + ",".join(chunk) + ")"}, timeout=30)
                add(self._check(r).json())
            return {"names": names, "specials": specials}
        offset = 0
        while len(names) + len(specials) < limit:
            r = self.session.get(f"{self.url}/dishes", params={
                **params, "order": "id", "limit": "1000", "offset": str(offset)}, timeout=30)
            rows = self._check(r).json()
            if not rows:
                break
            offset += len(rows)
            add(rows)
        return {"names": names, "specials": specials}

    def recently_used_restaurant_ids(self, areas: int = 30, km: float = 2.0) -> list[str]:
        """Lokale rund um die Gebiete, in denen die App zuletzt benutzt wurde
        (neueste zuerst). Dort wird zuerst übersetzt."""
        r = self.session.get(f"{self.url}/crawl_areas", params={
            "select": "lat,lng", "order": "last_request.desc", "limit": str(areas)}, timeout=30)
        ids: list[str] = []
        seen: set[str] = set()
        for a in self._check(r).json():
            dlat = km / 111.32
            dlng = dlat / max(0.2, math.cos(math.radians(a["lat"])))
            rr = self.session.get(f"{self.url}/restaurants", params={
                "select": "id",
                "and": f"(lat.gte.{a['lat'] - dlat},lat.lte.{a['lat'] + dlat},"
                       f"lng.gte.{a['lng'] - dlng},lng.lte.{a['lng'] + dlng})",
                "limit": "2000"}, timeout=30)
            for row in self._check(rr).json():
                if row["id"] not in seen:
                    seen.add(row["id"])
                    ids.append(row["id"])
        return ids

    def save_english(self, field: str, german: str, english: str) -> None:
        """name_en bzw. special_en für alle Gerichte mit diesem deutschen Text setzen."""
        r = self.session.patch(f"{self.url}/dishes",
                               params={field: f"eq.{german}", f"{field}_en": "is.null"},
                               json={f"{field}_en": english}, timeout=30)
        self._check(r)

    def names_without_kind(self, limit: int) -> set[str]:
        """Verschiedene Gerichtnamen ohne Kategorie (höchstens `limit`)."""
        names: set[str] = set()
        offset = 0
        while len(names) < limit:
            r = self.session.get(f"{self.url}/dishes", params={
                "select": "name", "kind": "is.null", "order": "id",
                "limit": "1000", "offset": str(offset)}, timeout=30)
            rows = self._check(r).json()
            if not rows:
                break
            offset += len(rows)
            for row in rows:
                if row.get("name") and len(names) < limit:
                    names.add(row["name"])
        return names

    def save_kind(self, name: str, kind: str) -> None:
        """Kategorie für alle Gerichte mit diesem Namen setzen (wo noch keine ist)."""
        r = self.session.patch(f"{self.url}/dishes",
                               params={"name": f"eq.{name}", "kind": "is.null"},
                               json={"kind": kind}, timeout=30)
        self._check(r)

    def dishes_for_context(self) -> list[dict]:
        """Alle Gerichte (id, Lokal, Name, Kategorie) für die Lokal-Kontext-Prüfung."""
        return self._all("dishes", {"select": "id,restaurant_id,name,kind", "order": "id"})

    def set_kind_for_ids(self, ids: list[int], kind: str) -> None:
        for i in range(0, len(ids), 200):
            chunk = ids[i:i + 200]
            r = self.session.patch(f"{self.url}/dishes",
                                   params={"id": "in.(" + ",".join(map(str, chunk)) + ")"},
                                   json={"kind": kind}, timeout=60)
            self._check(r)

    def restaurants_for_place_ids(self) -> list[dict]:
        """Lokale mit Gerichten (nur die zeigt die App) mit ihrer Google-Kennung."""
        try:
            return self._all("restaurants", {
                "select": "id,name,lat,lng,address,google_place_id,google_checked_at,dishes!inner(restaurant_id)",
                "dishes.limit": "1", "order": "id"})
        except RuntimeError as e:
            if "google_place_id" in str(e):
                raise RuntimeError("Spalte google_place_id fehlt: supabase/google_place_id.sql "
                                   "einmal im SQL-Editor ausführen") from e
            raise

    def save_position(self, restaurant_id: str, lat: float, lng: float) -> None:
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"lat": lat, "lng": lng}, timeout=30)
        self._check(r)

    def clear_website(self, restaurant_id: str) -> None:
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"website": ""}, timeout=30)
        self._check(r)

    def save_place_id(self, restaurant_id: str, place_id: str) -> None:
        """place_id von Google ('' = kein passender Treffer) mit Prüfzeit speichern."""
        r = self.session.patch(f"{self.url}/restaurants", params={"id": f"eq.{restaurant_id}"},
                               json={"google_place_id": place_id,
                                     "google_checked_at": datetime.now(timezone.utc).isoformat()},
                               timeout=30)
        self._check(r)

    def place_id_counts(self) -> dict:
        rows = self.restaurants_for_place_ids()
        return {"mit_gerichten": len(rows),
                "mit_kennung": sum(1 for r in rows if r.get("google_place_id")),
                "kein_treffer": sum(1 for r in rows if r.get("google_checked_at") and not r.get("google_place_id")),
                "noch_nicht_gesucht": sum(1 for r in rows if not r.get("google_checked_at"))}

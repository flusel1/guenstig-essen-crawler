"""Fehlende Webseiten per Google-Suche über Gemini finden ("Grounding with Google
Search"), für Lokale aus OpenStreetMap, die keine Webseite eingetragen haben.

Gesucht wird nur die EIGENE Webseite des Lokals, auch auf Baukästen (Jimdo, Wix,
WordPress, metro.rest, eatbu, Webnode, site123 …). Portale wie speisekarte.de,
Lieferdienste, Bewertungsseiten und soziale Netzwerke fallen weg (deren
Nutzungsbedingungen verbieten das Auslesen, siehe fremde-portale).

Jede gefundene Adresse wird geladen und geprüft: Name des Lokals UND Ort,
Postleitzahl oder Straße müssen auf der Seite stehen. So fallen erfundene oder
falsche Treffer weg. Treffer kommen ungeprüft (checked_at leer) in die
Datenbank; das Einlesen macht danach das Auffrischen (oder bezahlt mit Deckel).

Kosten: Gemini 2.5 rechnet pro Anfrage mit Suche ab ("grounded prompt"),
1.500 pro Tag kostenlos, darüber 35 $ je 1.000. Deshalb 10 Lokale pro Anfrage
und ein Deckel für Anfragen pro Lauf. Dazu kommen die Tokens (wenige Cent)."""
from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata

import requests
from bs4 import BeautifulSoup

from .overture import JUNK, distance_m, parse_target, site, tokens

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
BATCH = 10
SAME_PLACE_M = 150
CHAIN_MIN = 3  # gleiche Domain bei so vielen Lokalen = Kette oder Portal
FOOD_AMENITIES = {"restaurant", "fast_food", "cafe", "food_court", "biergarten", "pub"}
MORE_JUNK = ("speisekarte", "lieferservice.", "pizza.de", "foodpanda", "just-eat", "deliveroo",
             "yably", "foodora", "x.com", "twitter.", "tiktok.", "youtube.", "linkedin.",
             "booking.com", "holidaycheck", "kayak.", "falstaff.", "guide.michelin", "gaultmillau",
             "restaurant-guru", "restaurantguru", "foursquare", "4sq.", "maps.apple", "bing.com",
             "stadtbranchenbuch", "werkenntdenbesten", "kennstdueinen", "yelp", "mapquest",
             "wanderlog", "trip.com", "airbnb", "muenchen.de", "berlin.de", "hamburg.de", "koeln.de",
             "vertexaisearch", "wikipedia", "marktplatz-mittelstand", "firmenwissen", "northdata",
             "creditreform", "local.ch", "hotfrog", "infobel", "europages", "find-open", "oeffnungszeit",
             "offen.net", "goyellow", "branchen", "auskunft", "telefonbuch", "pointoo", "kaufda",
             "marktguru", "uber.com", "order.store", "lieferheld", "gastroguide", "restaurant-kritik",
             "tischreservierung", "resmio", "bookatable", "zenchef", "dinnerbooking", "eat.ch")

PROMPT = """Benutze für JEDES der folgenden Lokale die Google-Suche (Name + Ort) und finde die
EIGENE Webseite des Lokals. Antworte nicht aus dem Gedächtnis.
Erlaubt sind auch Seiten auf Homepage-Baukästen (z. B. jimdo, wix, wordpress, webnode,
site123, metro.rest, eatbu, business.site, ionos, strato, one.com, godaddy).
NICHT erlaubt sind Portale, Verzeichnisse, Lieferdienste, Bewertungs- und Reservierungsseiten
und soziale Netzwerke (z. B. speisekarte.de, speisekarte.menu, restaurantguru, tripadvisor, yelp,
lieferando, wolt, uber eats, facebook, instagram, google, gelbe seiten, das örtliche, golocal,
opentable, thefork, quandoo, stadt-Webseiten).
Die Webseite muss wirklich zu genau diesem Lokal an genau dieser Adresse gehören (nicht eine
gleichnamige Filiale in einer anderen Stadt). Wenn du keine sichere eigene Webseite findest,
schreibe null. Erfinde keine Adressen.
Antworte NUR mit einer JSON-Liste, ohne weiteren Text, z. B.:
[{"nr": 1, "website": "https://www.beispiel.de/"}, {"nr": 2, "website": null}]

Lokale:
"""


def describe(i: int, p: dict) -> str:
    where = p.get("address") or f"bei {p['lat']:.5f},{p['lng']:.5f}"
    if p.get("town") and p["town"].lower() not in where.lower():
        where += f", {p['town']}"
    kind = {"fast_food": "Imbiss", "cafe": "Café", "pub": "Kneipe", "biergarten": "Biergarten",
            "food_court": "Food Court"}.get(p.get("amenity", ""), "Restaurant")
    return f"{i}. {p['name']} ({kind}), {where}"


def is_bad_site(url: str) -> bool:
    s = site(url)
    return (not s or "." not in s or any(j in s for j in JUNK) or any(j in s for j in MORE_JUNK))


def clean(url) -> str:
    if not isinstance(url, str):
        return ""
    url = url.strip().strip(".,;)")
    if not url or url.lower() in ("null", "none", "-"):
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url


def parse_answer(text: str) -> dict[int, str]:
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    out = {}
    for d in data if isinstance(data, list) else []:
        if isinstance(d, dict) and isinstance(d.get("nr"), int):
            u = clean(d.get("website"))
            if u and not is_bad_site(u):
                out[d["nr"]] = u
    return out


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.replace("ß", "ss")


def page_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    title = soup.title.get_text(" ") if soup.title else ""
    return _norm(title + " " + soup.get_text(" "))


def address_parts(p: dict) -> list[str]:
    """Postleitzahl, Straßenname (ohne Nummer) und Ort aus der Adresse."""
    parts = []
    addr = p.get("address") or ""
    m = re.search(r"\b(\d{5})\b", addr)
    if m:
        parts.append(m.group(1))
    street = re.split(r"\d", addr.split(",")[0])[0].strip()
    if len(street) >= 5:
        st = _norm(street)
        parts.append(st)
        parts.append(re.sub(r"(strasse|str\.?)$", "str", st))
    if p.get("town"):
        parts.append(_norm(p["town"]))
    return [x for x in parts if x]


def name_on_page(p: dict, text: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", text)
    name_tokens = [t for t in tokens(p["name"]) if len(t) >= 4] or list(tokens(p["name"]))
    return bool(name_tokens) and any(t in text or t in compact for t in name_tokens)


def address_on_page(p: dict, text: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", text)
    parts = address_parts(p)
    return not parts or any(x in text or re.sub(r"[^a-z0-9]", "", x) in compact for x in parts)


def contact_links(html: str, base: str) -> list[str]:
    """Impressum/Kontakt-Unterseiten (dort steht die Adresse oft statt auf der Startseite)."""
    from urllib.parse import urljoin, urlparse
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base).netloc
    out = []
    for a in soup.find_all("a", href=True):
        label = _norm(a.get_text(" ") + " " + a["href"])
        if any(k in label for k in ("impressum", "kontakt", "contact", "anfahrt", "imprint")):
            u = urljoin(base, a["href"])
            if urlparse(u).netloc == host and u not in out:
                out.append(u)
    return out[:2]


def check_site(p: dict, url: str, fetcher) -> str:
    """'' = passt, sonst der Grund fürs Verwerfen."""
    r = fetcher.get(url)
    if r is None:
        return "nicht erreichbar"
    text = page_text(r.text)
    pages = [text]
    if not (name_on_page(p, text) and address_on_page(p, text)):
        for link in contact_links(r.text, url):
            sub = fetcher.get(link)
            if sub is not None:
                pages.append(page_text(sub.text))
    whole = " ".join(pages)
    if not name_on_page(p, whole):
        return "Name nicht auf der Seite"
    if not address_on_page(p, whole):
        return "Adresse nicht auf der Seite"
    return ""


def page_fits(p: dict, html: str) -> bool:
    """Steht der Name des Lokals UND ein Teil der Adresse (PLZ, Straße, Ort) auf der Seite?"""
    text = page_text(html)
    compact = re.sub(r"[^a-z0-9]", "", text)
    name_tokens = [t for t in tokens(p["name"]) if len(t) >= 4] or list(tokens(p["name"]))
    if not name_tokens:
        return False
    if not any(t in text or t in compact for t in name_tokens):
        return False
    parts = address_parts(p)
    return not parts or any(x in text or re.sub(r"[^a-z0-9]", "", x) in compact for x in parts)


class Searcher:
    """Eine Gemini-Anfrage mit Google-Suche pro Gruppe von Lokalen."""

    def __init__(self, api_key: str | None = None, model: str | None = None,
                 session: requests.Session | None = None):
        self.api_key = api_key or os.environ["GEMINI_API_KEY"]
        self.model = model or os.environ.get("WEBSUCHE_MODEL", DEFAULT_MODEL)
        self.session = session or requests.Session()
        self.price_in = float(os.environ.get("WEBSUCHE_PRICE_IN", "0.25"))
        self.price_out = float(os.environ.get("WEBSUCHE_PRICE_OUT", "1.50"))
        self.prompts = 0
        self.searches = 0
        self.token_usd = 0.0

    def ask(self, places: list[dict]) -> dict[int, str]:
        text = PROMPT + "\n".join(describe(i, p) for i, p in enumerate(places, 1))
        body = {"contents": [{"role": "user", "parts": [{"text": text}]}],
                "tools": [{"google_search": {}}],
                "generationConfig": {"temperature": 0}}
        r = None
        for attempt in range(4):
            r = self.session.post(API_URL.format(model=self.model),
                                  headers={"x-goog-api-key": self.api_key}, json=body, timeout=180)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(20 * (attempt + 1))
                continue
            break
        if r is not None and r.status_code == 404:  # Modell gibt es nicht (mehr): verfügbare zeigen
            try:
                lst = self.session.get("https://generativelanguage.googleapis.com/v1beta/models",
                                       headers={"x-goog-api-key": self.api_key},
                                       params={"pageSize": 200}, timeout=30).json()
                print("Verfügbare Modelle: " + ", ".join(
                    m["name"].split("/")[-1] for m in lst.get("models", [])), file=sys.stderr)
            except Exception:  # noqa: BLE001
                pass
        if r is None or r.status_code != 200:
            raise RuntimeError(f"Gemini-Suche: {r.status_code if r is not None else '-'} "
                               f"{(r.text if r is not None else '')[:300]}")
        data = r.json()
        self.prompts += 1
        usage = data.get("usageMetadata", {})
        self.token_usd += (usage.get("promptTokenCount", 0) * self.price_in
                           + (usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
                              + usage.get("toolUsePromptTokenCount", 0)) * self.price_out) / 1e6
        try:
            cand = data["candidates"][0]
            answer = "".join(part.get("text", "") for part in cand["content"]["parts"])
        except (KeyError, IndexError, TypeError):
            return {}
        self.searches += len((cand.get("groundingMetadata") or {}).get("webSearchQueries") or [])
        if self.prompts <= 3:  # zur Kontrolle die ersten Antworten zeigen
            print(f"   Antwort {self.prompts}: {answer[:600]!r} | Suchen: "
                  f"{(cand.get('groundingMetadata') or {}).get('webSearchQueries')}", file=sys.stderr)
        return parse_answer(answer)


def town_of(p: dict) -> str:
    m = re.search(r"\b\d{5}\s+(.+)$", p.get("address") or "")
    return m.group(1).strip() if m else ""


def candidates(store, targets: list[dict], osm_fetch, extra_ids: set[str], out=sys.stderr) -> list[dict]:
    """OSM-Lokale ohne Webseite in den Zielgebieten, die wir noch nicht haben."""
    seen: set[str] = set()
    todo: list[dict] = []
    for g in targets:
        radius = int(g["radius_km"] * 1000)
        found = osm_fetch(g["lat"], g["lng"], radius)
        db = [d for d in store.restaurants_near(g["lat"], g["lng"], radius + SAME_PLACE_M)
              if d.get("lat") is not None]
        n_new = 0
        for p in found:
            if (p["website"] or p.get("chain") or p["id"] in seen or p["id"] in extra_ids
                    or p.get("amenity") not in FOOD_AMENITIES
                    or distance_m(g["lat"], g["lng"], p["lat"], p["lng"]) > radius):
                continue
            seen.add(p["id"])
            twin = any(d["id"] == p["id"] or (
                distance_m(p["lat"], p["lng"], d["lat"], d["lng"]) <= SAME_PLACE_M
                and tokens(p["name"]) & tokens(d["name"])) for d in db)
            if twin:
                continue
            todo.append(p | {"town": town_of(p) or g["name"].split()[0], "region": g["name"]})
            n_new += 1
        print(f"== {g['name']}: OSM {len(found)} Lokale, {n_new} ohne Webseite und nicht bei uns",
              file=out)
    return todo


def run(store, target: str, fetcher, searcher=None, osm_fetch=None, max_prompts: int = 1400,
        dry_run: bool = False, out=sys.stderr) -> list[dict]:
    from .osm import EXTRA_WEBSITES
    if osm_fetch is None:
        from .osm import fetch_restaurants as osm_fetch
    targets = []
    for t in target.split(";") if ";" in target else target.split(","):
        targets += [g for g in parse_target(t, store.regions()) if g not in targets]
    if re.match(r"^\s*-?\d+(\.\d+)?\s*,", target):  # 'lat,lng,meter' nicht an Kommas zerlegen
        targets = parse_target(target, store.regions())
    if not targets:
        print(f"Keine Region passt zu '{target}'", file=out)
        return []
    searcher = searcher or Searcher()
    todo = candidates(store, targets, osm_fetch, set(EXTRA_WEBSITES), out)
    print(f"Zu suchen: {len(todo)} Lokale in {(len(todo) + BATCH - 1) // BATCH} Anfragen "
          f"(Deckel {max_prompts})", file=out)
    hits: list[dict] = []
    checked = rejected = 0
    done_regions: list[str] = []
    for i in range(0, len(todo), BATCH):
        if searcher.prompts >= max_prompts:
            left = sorted({p["region"] for p in todo[i:]})
            print(f"Anfragen-Deckel erreicht; noch offen: {len(todo) - i} Lokale in {', '.join(left)}",
                  file=out)
            break
        group = todo[i:i + BATCH]
        try:
            found = searcher.ask(group)
        except RuntimeError as e:
            print(f"Abbruch: {e}", file=out)
            break
        for nr, url in found.items():
            if not 1 <= nr <= len(group):
                continue
            p = group[nr - 1]
            checked += 1
            why = check_site(p, url, fetcher)
            if why:
                rejected += 1
                print(f"   verworfen ({why}): {p['name']} ({p.get('address', '')}) -> {url}", file=out)
                continue
            hits.append(p | {"website": url})
        if (i // BATCH) % 20 == 0:
            print(f"   {min(i + BATCH, len(todo))}/{len(todo)} gesucht, {len(hits)} Webseiten, "
                  f"{searcher.prompts} Anfragen", file=out)
    else:
        done_regions = [g["name"] for g in targets]
    counts: dict[str, int] = {}
    for h in hits:
        counts[site(h["website"])] = counts.get(site(h["website"]), 0) + 1
    good = [h for h in hits if counts[site(h["website"])] < CHAIN_MIN]
    for h in good:
        print(f"   gefunden: {h['name']} | {h.get('address', '')} | {h['website']}", file=out)
    if not dry_run and good:
        store.add_unchecked([{"id": h["id"], "name": h["name"], "lat": h["lat"], "lng": h["lng"],
                              "address": h.get("address", ""), "phone": h.get("phone", ""),
                              "website": h["website"], "hours": h.get("hours") or {}} for h in good])
    print(f"\nWebsuche: {len(todo)} Lokale ohne Webseite, {searcher.prompts} Anfragen "
          f"({searcher.searches} Google-Suchen), {checked} Vorschläge geprüft, {rejected} verworfen, "
          f"{len(hits) - len(good)} Ketten/Portale weg, {len(good)} Webseiten "
          f"{'gefunden (nur angezeigt)' if dry_run else 'eingetragen'}; Token-Kosten ca. "
          f"{searcher.token_usd:.2f} $", file=out)
    if done_regions:
        print(f"Fertig: {', '.join(done_regions)}", file=out)
    return good

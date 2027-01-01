"""Telefonnummer eines Lokals von seiner eigenen Webseite holen, ohne KI.

Fehlt die Nummer in OpenStreetMap und Overture, zeigt die App keinen Knopf
"Anrufen" (Amca's Kebab Gröbenzell, 31.12.2026: Die Nummer steht nur auf der
Webseite). Gesucht wird auf der Startseite, dann auf den Seiten "Kontakt" und
"Impressum", je Seite in dieser Reihenfolge: schema.org-Daten, Links zum
Anrufen (tel:), Text hinter "Telefon".

Lieber keine Nummer als eine falsche: Stehen auf einer Seite mehrere
verschiedene Nummern gleicher Art, wird keine genommen. Aus dem Impressum zählt
keine Handynummer (oft die private des Inhabers), und die Vorwahl muss in der
Nähe des Lokals vorkommen (Probe vom 31.12.2026: Pizzeria Europa hatte eine
Nummer aus Gelsenkirchen auf der Seite).
"""
from __future__ import annotations

import json
import re
from math import cos, radians
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from .adressen import join_url
from .website_hours import _walk, all_text

# "Telefon", "Tel.", "Fon", "Phone", "Mobil", aber nicht "Telefax"
_LABEL = re.compile(r"(?<![a-zäöü])(?:telefon(?:nummer)?|tel|fon|phone|mobil|handy|festnetz)(?![a-zäöü])", re.I)
_FAX = re.compile(r"fax", re.I)
_NUMBER = re.compile(r"(?:\+|\(?0)[\d\s()/.\-–]{6,24}\d")
_PLACEHOLDER = re.compile(r"(\d)\1{5,}|123456|987654")


def normalize(raw: str) -> str:
    """Deutsche Nummer als "+49…" ohne Leerzeichen, sonst ""."""
    text = unquote(str(raw or "")).replace("(0)", "")
    digits = re.sub(r"[^\d+]", "", text)
    if digits.startswith("+"):
        digits = "+" + digits[1:].replace("+", "")
    elif digits.startswith("00"):
        digits = "+" + digits[2:]
    elif digits.startswith("0"):
        digits = "+49" + digits[1:]
    elif digits.startswith("49") and len(digits) >= 11:
        digits = "+" + digits
    if not digits.startswith("+49"):
        return ""
    rest = digits[3:].lstrip("0")  # "+49 089 …" ist ein häufiger Schreibfehler
    if not 7 <= len(rest) <= 12 or _PLACEHOLDER.search(rest):
        return ""
    if rest.startswith(("900", "137", "180", "118")):  # teure Sondernummern
        return ""
    return "+49" + rest


def is_mobile(phone: str) -> bool:
    return phone.startswith(("+4915", "+4916", "+4917"))


def area(phone: str) -> str:
    """Vorwahlgebiet einer Festnetznummer (grob, drei Ziffern), "" bei Handy/unbekannt."""
    n = normalize(phone)
    if not n or is_mobile(n):
        return ""
    rest = n[3:]
    return rest[:2] if rest.startswith(("30", "40", "69", "89")) else rest[:3]


NEAR_KM = 10


class Areas:
    """Vorwahlen, die gespeicherte Lokale in der Umgebung haben."""

    def __init__(self, rows: list[dict]):
        self.known = [(r["lat"], r["lng"], a) for r in rows
                      if r.get("lat") and r.get("lng") and (a := area(r.get("phone") or ""))]

    def fits(self, phone: str, r: dict) -> bool:
        """Handynummern passen immer, Festnetz nur mit einer Vorwahl aus der Nähe."""
        code = area(phone)
        if not code:
            return True
        width = 111.32 * cos(radians(r["lat"]))
        return any(a == code and ((la - r["lat"]) * 111.32) ** 2 + ((ln - r["lng"]) * width) ** 2 <= NEAR_KM ** 2
                   for la, ln, a in self.known)


def _only(raws: list[str]) -> str | None:
    """Die eine Nummer; "" bei mehreren verschiedenen, None ohne Nummer.
    Neben einer Handynummer gilt die einzige Festnetznummer."""
    found = {n for n in map(normalize, raws) if n}
    if len(found) > 1:
        found = {n for n in found if not is_mobile(n)} or found
    if not found:
        return None
    return found.pop() if len(found) == 1 else ""


def _from_jsonld(soup) -> list[str]:
    out = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for node in _walk(data):
            tel = node.get("telephone")
            out += [str(t) for t in (tel if isinstance(tel, list) else [tel]) if t]
    return out


def _from_text(html: str) -> list[str]:
    lines = all_text(html).splitlines()
    out = []
    for i, line in enumerate(lines):
        for m in _LABEL.finditer(line):
            rest = line[m.end():]
            if not re.search(r"\d", rest):  # Nummer steht in der nächsten Zeile
                rest = lines[i + 1] if i + 1 < len(lines) and not rest.strip(" .:") else ""
            hit = _NUMBER.search(rest)
            if hit and hit.start() <= 25 and not _FAX.search(rest[:hit.start()]):
                out.append(hit.group())
    return out


def phone_in(html: str) -> str | None:
    """Nummer auf dieser Seite; "" = mehrere, nicht eindeutig; None = keine."""
    soup = BeautifulSoup(html, "html.parser")
    links = [a["href"][4:].split(";")[0].split("?")[0] for a in soup.find_all("a", href=True)
             if a["href"].lower().startswith("tel:") and not _FAX.search(a.get_text(" "))]
    for raws in (_from_jsonld(soup), links, _from_text(html)):
        phone = _only(raws)
        if phone is not None:
            return phone
    return None


def _contact_links(html: str, base_url: str) -> list[tuple[str, bool]]:
    """Seiten "Kontakt" und "Impressum" (True) auf derselben Webseite, je höchstens eine."""
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base_url).netloc
    out: list[tuple[str, bool]] = []
    for wanted in (("kontakt", "contact"), ("impressum", "imprint")):
        for a in soup.find_all("a", href=True):
            url = join_url(base_url, a["href"]).split("#")[0]
            if urlparse(url).netloc != host or url.lower().endswith(".pdf"):
                continue
            if any(w in (a.get_text(" ") + " " + url).lower() for w in wanted):
                if all(url != u for u, _ in out) and url.rstrip("/") != base_url.rstrip("/"):
                    out.append((url, "impressum" in wanted))
                break
    return out


def read_phone(home_html: str, home_url: str, fetcher) -> str:
    """Nummer von Startseite, Kontaktseite oder Impressum, "" wenn keine eindeutige da ist."""
    phone = phone_in(home_html)
    if phone is not None:
        return phone
    for link, imprint in _contact_links(home_html, home_url):
        page = fetcher.get(link)
        if page is None or "html" not in page.headers.get("Content-Type", "text/html"):
            continue
        phone = phone_in(page.text)
        if phone is not None:
            return "" if imprint and is_mobile(phone) else phone
    return ""

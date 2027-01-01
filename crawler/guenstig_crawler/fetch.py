"""Speisekarten von Restaurant-Webseiten holen.

Höflich crawlen: robots.txt beachten, offener User-Agent, Pause zwischen
Anfragen, nur wenige Seiten pro Restaurant.
"""
from __future__ import annotations

import hashlib
import re
import sys
import time
import urllib.robotparser
from dataclasses import dataclass, field
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .adressen import join_url
from .osm import USER_AGENT

MENU_KEYWORDS = (
    "speisekarte", "speisenkarte", "karte", "menu", "menü", "mittag", "lunch", "wochenkarte",
    "tageskarte", "angebot", "aktion", "essen", "food", "gerichte",
)
# Schwacher Hinweis: Seiten wie /speisen-getraenke (Gasthof Groß, Bergkirchen, 27.12.2026).
# Kommen immer nach den Treffern oben, verdrängen also keine bisher gelesene Seite.
WEAK_MENU_KEYWORDS = ("speise",)
# Karten für Feiern nur nehmen, wenn nach den normalen Karten noch Platz ist: Beim
# Gasthof Groß verdrängte Menüvorschläge.pdf sonst die Speisekarte.pdf
PARTY_WORDS = ("vorschl", "bankett", "catering")
MAX_PAGES_PER_SITE = 4
# Speisekarten-PDFs, die erst auf einer Unterseite verlinkt sind
# (z. B. /speisekarte/ ohne Preise, nur Links "Speisekarte.pdf", "Mittagsmenü.pdf")
MAX_SUBPAGE_PDFS = 3  # z. B. Speisen-, Wochen- und Tageskarte (Pfälzer Residenz Weinstube)
NO_FOOD_PDF_WORDS = ("wein", "getränk", "getraenk", "drink", "allergen", "zusatzstoff", "impressum", "agb")
MAX_BYTES = 8_000_000
# Speisekarten, die nur als Fotos auf der Seite stehen (Wirtshaus in Gröbenzell, 22.12.2026)
IMAGE_PAGE_WORDS = ("karte", "speise", "menu", "menü", "mittag", "lunch", "gericht")
IMAGE_NAME_WORDS = ("speise", "mittag", "wochenkarte", "tageskarte")
MAX_MENU_IMAGES = 15
# So viele Fotos je KI-Anfrage. Bei 14 auf einmal übersah die KI Gerichte: dieselben
# Bilder ergaben erst 30, dann 23 Gerichte (Wirtshaus in Gröbenzell, 22.12.2026)
IMAGES_PER_REQUEST = 4
MIN_IMAGE_BYTES = 40_000  # kleiner: Logo, Symbol, Vorschaubild
MAX_IMAGES_BYTES = 13_000_000  # Gemini nimmt höchstens 20 MB je Anfrage (Base64 braucht ein Drittel mehr)
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp")
MARK = "|weg:"  # trennt im Fingerabdruck die Merker von gerichte.py ab
VERBOSE = False  # test_url: gefundene Links zeigen
DELAY_SECONDS = 1.5


# 9,50 | 9,5 € | 12 € | 9.50 EUR | € 9 | 12,-
PRICE_RE = re.compile(r"\d{1,3},\d{2}|\d{1,3}(?:[.,]\d{1,2})?\s*(?:€|EUR\b|Euro\b)|€\s*\d|\d{1,3},-")


def has_prices(text: str) -> bool:
    """Steht auf der Seite überhaupt etwas, das nach Preisen aussieht?"""
    return len(PRICE_RE.findall(text)) >= 3


# Manche Baukästen (Squarespace) setzen Währungszeichen und Zahl in eigene Zeilen:
# "€" / "30" / "Wiener Schnitzel" (Gasthaus zur Alten Schule Gröbenzell, 23.12.2026)
_CURRENCY_LINE = re.compile(r"^(?:€|EUR|Euro)$", re.I)
_NUMBER_LINE = re.compile(r"^\d{1,3}(?:[.,]\d{1,2})?$")


def split_price_numbers(lines: list[str]) -> list[int]:
    """Zeilen, in denen nur die Zahl eines Preises steht, dessen "€" allein in der
    Zeile davor oder danach steht. Preise wie "12,50" erkennt schon PRICE_RE."""
    bare = [line.strip() for line in lines]
    return [i for i, line in enumerate(bare)
            if _NUMBER_LINE.match(line) and not PRICE_RE.search(line)
            and any(_CURRENCY_LINE.match(n) for n in bare[max(0, i - 1):i] + bare[i + 1:i + 2])]


def price_lines(text: str) -> list[str]:
    """Nur die Zeilen mit Preisen, Leerraum vereinheitlicht. Daran erkennt der
    Crawler, ob sich die Speisekarte geändert hat. Datum, Cookie-Hinweise,
    Besucherzähler usw. ändern sich ständig, lösen so aber keinen KI-Aufruf aus.

    Zahlen mit getrenntem "€" zählen nur mit, wenn die Karte überwiegend so
    geschrieben ist. Sonst bekämen auch bisher gut erkannte Webseiten einen neuen
    Fingerabdruck und müssten alle noch einmal durch die KI."""
    lines = text.splitlines()
    keep = {i for i, line in enumerate(lines) if PRICE_RE.search(line)}
    split = split_price_numbers(lines)
    if len(split) > len(keep):
        keep.update(split)
    return [" ".join(lines[i].split()) for i in sorted(keep)]


TRIM_FROM_CHARS = 6_000  # kürzere Seiten bleiben ganz
TRIM_CONTEXT = 4  # Zeilen vor/nach einer Preiszeile (Gerichtname, Beschreibung)
TRIM_HEAD = 20  # Seitenanfang immer behalten (z. B. "Wochenkarte KW 50")


def trim_to_prices(text: str) -> str:
    """Lange Seiten auf den Teil mit Preisen kürzen, damit weniger an die KI
    geht (spart Kontingent) und nichts Wichtiges hinten abgeschnitten wird."""
    if len(text) <= TRIM_FROM_CHARS:
        return text
    lines = text.splitlines()
    keep = set(range(min(TRIM_HEAD, len(lines))))
    split = set(split_price_numbers(lines))
    for i, line in enumerate(lines):
        if i in split or PRICE_RE.search(line):
            keep.update(range(max(0, i - TRIM_CONTEXT), min(len(lines), i + TRIM_CONTEXT + 1)))
    if len(keep) <= TRIM_HEAD:
        return text  # keine Preise erkannt: lieber alles schicken
    return "\n".join(lines[i] for i in sorted(keep))


@dataclass
class MenuSource:
    url: str
    kind: str  # "html", "pdf" oder "images" (Speisekarte als Fotos)
    text: str = ""  # bei HTML: sichtbarer Text
    data: bytes = b""  # bei PDF: Rohdaten
    html: str = ""  # bei HTML: Quelltext (nur Startseite, für Öffnungszeiten)
    final_url: str = ""  # Adresse der Startseite nach Weiterleitungen
    images: list[tuple[str, bytes]] = field(default_factory=list)  # bei Fotos: (Bildtyp, Rohdaten)

    def image_groups(self) -> list[list[tuple[str, bytes]]]:
        """Fotos in kleinen Gruppen, eine KI-Anfrage je Gruppe."""
        return [self.images[i:i + IMAGES_PER_REQUEST] for i in range(0, len(self.images), IMAGES_PER_REQUEST)]

    @property
    def ai_requests(self) -> int:
        """So viele KI-Anfragen braucht diese Quelle."""
        return len(self.image_groups()) if self.kind == "images" else 1

    @property
    def _raw(self) -> bytes:
        return b"".join(data for _, data in self.images) if self.kind == "images" else self.data

    @property
    def fingerprint(self) -> str:
        """Alter Fingerabdruck über den ganzen Text (bis Dezember 2026)."""
        payload = self.text.encode() if self.kind == "html" else self._raw
        return hashlib.sha256(payload).hexdigest()

    @property
    def price_fingerprint(self) -> str:
        """Fingerabdruck nur über die Preiszeilen, beginnt mit "p:"."""
        if self.kind != "html":
            return "p:" + hashlib.sha256(self._raw).hexdigest()
        return "p:" + hashlib.sha256("\n".join(price_lines(self.text)).encode()).hexdigest()

    def same_as(self, old: str | None) -> bool:
        """Unverändert gegenüber dem gespeicherten Fingerabdruck (alt oder neu)?
        Angehängte Merker zu fehlenden Gerichten (gerichte.py) zählen nicht mit."""
        if not old:
            return False
        old = old.split(MARK, 1)[0]
        return old == (self.price_fingerprint if old.startswith("p:") else self.fingerprint)


class PoliteFetcher:
    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._last = 0.0

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self.session.get(base + "/robots.txt", timeout=15)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except Exception:  # noqa: BLE001 – kaputte Adressen, SSL usw.
                rp.parse([])
            self._robots[base] = rp
        rp = self._robots[base]
        return rp.can_fetch(USER_AGENT, url) if rp else True

    def get(self, url: str) -> requests.Response | None:
        if not self.allowed(url):
            return None
        wait = DELAY_SECONDS - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        try:
            r = self.session.get(url, timeout=25)
        except Exception:  # noqa: BLE001 – kaputte Links dürfen den Lauf nicht stoppen
            return None
        if r.status_code != 200 or len(r.content) > MAX_BYTES:
            return None
        fix_encoding(r)
        return r


def fix_encoding(r) -> None:
    """Ohne charset im Header raten requests ISO-8859-1; viele Seiten sind aber UTF-8.
    Dann wird aus "€" ein "â¬" und keine Preiszeile erkannt (Fall Nemo Schifferstadt)."""
    ctype = (r.headers.get("Content-Type") or "").lower()
    if "charset" in ctype or "text" not in ctype:
        return
    try:
        r.content.decode("utf-8")
        r.encoding = "utf-8"
    except UnicodeDecodeError:
        pass


def site_key(website: str) -> str:
    """Webseite vereinheitlichen, damit Filialen mit gleicher Seite erkannt werden."""
    w = website.strip().split()[0].lower() if website.strip() else ""
    for prefix in ("https://", "http://", "www."):
        if w.startswith(prefix):
            w = w[len(prefix):]
    return w.rstrip("/")


def visible_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "header", "footer", "nav"]):
        tag.decompose()
    lines = (line.strip() for line in soup.get_text("\n").splitlines())
    return "\n".join(line for line in lines if line)


def find_menu_links(html: str, base_url: str) -> list[str]:
    """Links, die nach Speisekarte aussehen, die wahrscheinlichsten zuerst."""
    soup = BeautifulSoup(html, "html.parser")
    host = urlparse(base_url).netloc
    scored: dict[str, int] = {}
    for a in soup.find_all("a", href=True):
        url = join_url(base_url, a["href"]).split("#")[0]
        if urlparse(url).scheme not in ("http", "https"):
            continue
        is_pdf = url.lower().endswith(".pdf")
        if urlparse(url).netloc != host and not is_pdf:
            continue
        label = (a.get_text(" ") + " " + url).lower()
        score = sum(2 if k in ("speisekarte", "speisenkarte", "mittag", "wochenkarte", "menu") else 1
                    for k in MENU_KEYWORDS if k in label)
        if score:
            scored[url] = max(scored.get(url, 0), score + (1 if is_pdf else 0))
        elif any(k in label for k in WEAK_MENU_KEYWORDS):
            scored.setdefault(url, 0)
    return sorted(scored, key=lambda u: (scored[u] == 0, is_party_menu(u), -scored[u]))


def is_party_menu(url: str) -> bool:
    """Menüvorschläge, Bankett- oder Cateringkarte (am letzten Teil der Adresse erkannt)."""
    name = urlparse(url).path.lower().rstrip("/").rsplit("/", 1)[-1]
    return any(w in name for w in PARTY_WORDS)


FOOD_PDF_WORDS = ("speise", "essen", "food", "mittag", "lunch", "menu", "menü")


def is_drinks_pdf(url: str) -> bool:
    """Wein-/Getränkekarte, Allergenliste usw. als PDF (am Dateinamen erkannt).
    Daraus hat die KI schon Gerichte erfunden: Bei Stadl Kart-Palast wurde aus
    Cocktails für 7,90 € eine "Classic-Pizzen 7,90 €" (14.12.2026)."""
    from urllib.parse import unquote
    name = unquote(url).lower().split("#")[0].split("?")[0].rsplit("/", 1)[-1]
    if not name.endswith(".pdf"):
        return False
    return any(w in name for w in NO_FOOD_PDF_WORDS) and not any(w in name for w in FOOD_PDF_WORDS)


def collect_menu_sources(website: str, fetcher: PoliteFetcher, skip=None) -> list[MenuSource]:
    """skip(url): Links auslassen, die zu einer anderen Filiale gehören (filialen.py)."""
    website = website.strip().split()[0] if website.strip() else ""
    if not website:
        return []
    if not website.startswith("http"):
        website = "https://" + website
    home = fetcher.get(website)
    if home is None:
        return []
    sources: list[MenuSource] = []
    if "pdf" in home.headers.get("Content-Type", ""):
        return [MenuSource(website, "pdf", data=home.content)]
    home_html, home_text = _with_browser_if_needed(home.url, home.text)
    sources.append(MenuSource(website, "html", text=home_text, html=home_html, final_url=home.url))
    pages = [(home.url, home_html)]
    pdf_budget = MAX_SUBPAGE_PDFS
    links = [link for link in find_menu_links(home_html, home.url)
             if not is_drinks_pdf(link) and not (skip and skip(link))]
    for link in links[: MAX_PAGES_PER_SITE - 1]:
        r = fetcher.get(link)
        if r is None:
            continue
        if "pdf" in r.headers.get("Content-Type", "") or link.lower().endswith(".pdf"):
            sources.append(MenuSource(link, "pdf", data=r.content))
        else:
            page_html, text = _with_browser_if_needed(link, r.text)
            if any(s.kind == "html" and s.text == text for s in sources):
                continue  # dieselbe Seite unter anderer Adresse (z. B. /index.html)
            sources.append(MenuSource(link, "html", text=text))
            pages.append((getattr(r, "url", link) or link, page_html))
            if not has_prices(text) and pdf_budget > 0:
                pdf_budget -= _add_subpage_pdfs(page_html, getattr(r, "url", link) or link,
                                                sources, fetcher, pdf_budget, skip)
    # Weder Preise im Text noch eine PDF: Vielleicht ist die Karte als Foto eingestellt
    if not any(s.kind == "pdf" or has_prices(s.text) for s in sources):
        _add_menu_images(pages, sources, fetcher)
    return sources


def find_menu_images(html: str, page_url: str) -> list[str]:
    """Adressen der Bilder, die eine Speisekarte sein können, in Seitenreihenfolge.

    Auf einer Speisekarten-Seite (an der Adresse erkannt) alle Bilder im Inhalt,
    sonst nur solche mit "Speisekarte" o. ä. im Dateinamen oder Bildtext."""
    from urllib.parse import unquote
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        tag.decompose()
    menu_page = any(w in unquote(urlparse(page_url).path).lower() for w in IMAGE_PAGE_WORDS)
    found: list[str] = []
    for img in soup.find_all("img"):
        url = join_url(page_url, _largest_image(img))
        if urlparse(url).scheme not in ("http", "https"):
            continue  # z. B. eingebettete Platzhalter (data:)
        name = (unquote(urlparse(url).path).rsplit("/", 1)[-1] + " " + str(img.get("alt") or "")).lower()
        if "logo" in name or not (menu_page or any(w in name for w in IMAGE_NAME_WORDS)):
            continue
        if url not in found:
            found.append(url)
    return found


def _largest_image(img) -> str:
    """Größte bekannte Fassung eines Bildes: Verweis auf das volle Bild
    (Galerien), sonst die breiteste aus srcset, sonst das Bild selbst."""
    link = img.find_parent("a")
    for tag, attr in ((link, "data-href"), (link, "href"), (img, "data-href")):
        value = str(tag.get(attr) or "") if tag is not None else ""
        if re.search(r"\.(?:jpe?g|png|webp)$", urlparse(join_url("", value)).path, re.I):
            return value
    best, best_width = "", 0.0
    # Trennung nur an Komma mit Leerraum: Bildadressen dürfen selbst Kommas enthalten
    for part in re.split(r",\s+", str(img.get("srcset") or img.get("data-srcset") or "")):
        m = re.match(r"^\s*(\S+)\s+(\d+(?:\.\d+)?)[wx]\s*$", part)
        if m and float(m.group(2)) > best_width:
            best, best_width = m.group(1), float(m.group(2))
    return best or str(img.get("data-src") or img.get("src") or "")


def _add_menu_images(pages: list[tuple[str, str]], sources: list[MenuSource], fetcher) -> None:
    """Speisekarten-Fotos der ersten Seite, die welche hat, als eine Quelle
    anhängen (eine KI-Anfrage für alle Bilder). Unterseiten vor der Startseite."""
    for page_url, html in pages[1:] + pages[:1]:
        images: list[tuple[str, bytes]] = []
        size = 0
        for url in find_menu_images(html, page_url)[:MAX_MENU_IMAGES]:
            r = fetcher.get(url)
            mime = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower() if r is not None else ""
            if mime not in IMAGE_TYPES or len(r.content) < MIN_IMAGE_BYTES:
                continue
            if size + len(r.content) > MAX_IMAGES_BYTES:
                break
            images.append((mime, r.content))
            size += len(r.content)
        if images:
            print(f"    Speisekarte als Fotos: {page_url} ({len(images)} Bilder, {size // 1000} KB)", file=sys.stderr)
            sources.append(MenuSource(page_url.split("#")[0] + "#bilder", "images", images=images))
            return


def _add_subpage_pdfs(html: str, base_url: str, sources: list[MenuSource], fetcher, budget: int,
                      skip=None) -> int:
    """Hat eine Speisekarten-Unterseite selbst keine Preise, stehen die Gerichte
    oft in verlinkten PDFs. Die passendsten davon (keine Wein-/Getränkekarte)
    zusätzlich holen. Gibt die Zahl der geholten PDFs zurück."""
    have = {s.url for s in sources}
    added = 0
    if VERBOSE:
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            print(f"    Link: {a.get_text(' ').strip()[:40]!r} -> {a['href']}", file=sys.stderr)
        print(f"    Kandidaten: {find_menu_links(html, base_url)}", file=sys.stderr)
    for pdf in find_menu_links(html, base_url):
        if added >= budget:
            break
        name = pdf.lower().rsplit("/", 1)[-1]
        if not name.endswith(".pdf") or pdf in have or is_drinks_pdf(pdf) \
                or any(w in name for w in NO_FOOD_PDF_WORDS) or (skip and skip(pdf)):
            continue
        r = fetcher.get(pdf)
        if r is None:
            continue
        sources.append(MenuSource(pdf, "pdf", data=r.content))
        have.add(pdf)
        added += 1
    return added


def _with_browser_if_needed(url: str, html: str) -> tuple[str, str]:
    """(HTML, sichtbarer Text). Lädt eine Seite ihren Inhalt per JavaScript
    (Bestellshops), wird sie stattdessen im Browser geöffnet."""
    from .render import needs_browser, render

    text = visible_text(html)
    if not needs_browser(html, text):
        return html, text
    rendered = render(url)
    if not rendered:
        return html, text
    rendered_text = visible_text(rendered)
    if len(rendered_text) <= len(text):
        return html, text
    print(f"    per Browser geladen: {url} ({len(text)} -> {len(rendered_text)} Zeichen)", file=sys.stderr)
    return rendered, rendered_text

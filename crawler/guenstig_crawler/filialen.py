"""Ketten: für jede Filiale die eigene Speisekarte lesen, keine fremde.

Bei vielen Filialen ist nur die Startseite der Kette eingetragen. Der Crawler nahm
dann die Karten, die dort als erste verlinkt sind, auch die anderer Filialen
(Ruff's, Türkenstraße München, 27.12.2026: Karte aus der Stadt Essen, weil der
Link "essen" enthält). Diese Regeln gelten nur für Webseiten, die sich mehrere
Lokale mit verschiedenen Adressen teilen:

1. Eigene Filiale suchen: Link mit der Straße im Namen oder Link neben der Adresse
   (Startseite, Standort-Übersicht). Eine Filialseite zählt nur, wenn die Adresse
   des Lokals darauf steht.
2. Hat sie eine vollständige eigene Karte (PDF oder Preise auf der Seite), gilt nur
   diese. Mittags-, Kinder- oder Festtagskarten allein reichen nicht.
3. Ist schon die Filialseite eingetragen, bleiben deren Seiten wie bisher; nur die
   allgemeine Karte der Kette fällt weg, wenn die Filiale eine eigene hat.
4. Sonst wie bisher die allgemeine Karte, aber ohne Links, die am Namen als andere
   Filiale erkennbar sind (andere Stadt, andere Straße, andere Filialseite).
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from . import fetch
from .adressen import join_url
from .fetch import (MenuSource, collect_menu_sources, find_menu_links, is_drinks_pdf, price_lines, site_key,
                    visible_text)

# Große Städte: stehen sie im Link, gehört die Karte zu einer Filiale dort
CITIES = set("""augsburg berlin bielefeld bochum bonn braunschweig bremen chemnitz darmstadt dortmund
dresden duisburg dusseldorf erfurt erlangen frankfurt freiburg furth giessen hamburg hannover heidelberg
heilbronn ingolstadt karlsruhe kassel kiel koblenz koln cologne krefeld landshut leipzig lubeck ludwigshafen
luneburg magdeburg mainz mannheim monchengladbach munchen munich munster nurnberg nuremberg offenbach oldenburg
osnabruck paderborn passau potsdam regensburg rostock saarbrucken stuttgart trier tubingen ulm wiesbaden
wolfsburg wuppertal wurzburg konstanz mulheim forchheim aachen elmshorn solingen leverkusen neuss
bamberg bayreuth ansbach aschaffenburg wien salzburg innsbruck zurich basel""".split())
SAME_CITY = {"cologne": "koln", "munich": "munchen", "nuremberg": "nurnberg"}
# "essen" ist meist das Essen und nur neben solchen Wörtern die Stadt
ESSEN_NEXT = {"restaurant", "imbiss", "filiale", "standort", "standorte", "location", "locations", "store", "hbf",
              "hauptbahnhof", "innenstadt", "city", "ruttenscheid", "kettwiger", "delivery", "ruhr"}
# Wörter in Filialadressen, die keine bestimmte Filiale bezeichnen
GENERIC = set("""restaurant restaurants imbiss filiale filialen standort standorte location locations store stores
delivery lieferservice speisekarte speisenkarte speisen karte menu menue menukarte mittag mittagstisch mittagskarte
lunch wochenkarte tageskarte angebot angebote aktion food gerichte getranke home index start startseite kontakt
burger pizza pizzeria sushi cafe bar grill bistro kuche house haus html htm php asp aspx pdf www de en und am im
an der die das zum zur in city mitte neu neue online shop order bestellen takeaway abholung site page our unsere
essen trinken reservierung uber about strasse str platz alt altstadt innenstadt download files wp content
uploads assets media documents""".split())
OVERVIEW_WORDS = ("standort", "filiale", "location", "restaurants", "stores", "shops", "adressen", "find us", "finde uns")
MAX_OVERVIEWS = 2
MAX_OWN_PAGES = 5
MIN_PAGE_PRICES = 5  # weniger Preiszeilen auf der Filialseite sind eher Werbung als eine Karte
MAX_CITY_KM = 10
FAR_KM = 30  # Ort nur aus der Lage geschätzt: erst Städte ab dieser Entfernung gelten als fremd
MIN_CARD_PRICES = 8  # so viele Preise von 6 bis 16 € braucht eine vollständige Karte
# Karten, die allein nicht die Speisekarte ersetzen
FEAST_WORDS = ("weihnacht", "silvester", "feiertag", "natale", "datenschutz", "cookie", "agb", "impressum")
PART_WORDS = ("mittag", "lunch", "kinder", "kids", "catering", "event", "hotel", "brunch", "offer", "angebot",
              "aktion", "getraenke", "getränke", "drinks", "barkarte", "fruehstueck", "frühstück", "wochenkarte")


def plain(text: str) -> str:
    """Kleinschreibung, Umlaute und Schreibweisen (ü/ue/u, ß/ss) vereinheitlicht."""
    t = unquote(str(text)).lower()
    for a, b in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss"), ("a\u0308", "a"), ("o\u0308", "o"),
                 ("u\u0308", "u"), ("ae", "a"), ("oe", "o"), ("ue", "u")):
        t = t.replace(a, b)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())


def squash(text: str) -> str:
    return plain(text).replace(" ", "").replace("strasse", "str")


def words(text: str) -> list[str]:
    return plain(text).split()


@dataclass
class Place:
    """Adresse eines Lokals, zum Vergleichen vorbereitet."""
    street: str = ""  # "turkenstr"
    number: str = ""
    city: str = ""  # "munchen"
    city_sure: bool = True  # False: nur aus der Lage geschätzt
    far: set = field(default_factory=set)  # dann: Städte, die sicher woanders liegen
    slug: set = field(default_factory=set)  # Wörter, die nur in der Adresse dieser Filialseite stehen

    @property
    def full(self) -> str:
        return self.street + self.number if self.street and self.number else ""


def parse_address(address: str) -> Place:
    place = Place()
    m = re.search(r"\b\d{5}\s+([A-Za-zÄÖÜäöüß]{3,})", address or "")
    if m:
        city = plain(m.group(1))
        place.city = SAME_CITY.get(city, city)
    first = re.split(r",", address or "")[0].strip()
    m = re.match(r"^(.*?[A-Za-zÄÖÜäöüß.])\s*(\d+)\s*[a-zA-Z]?\b", first)
    if m and not re.match(r"^\d{5}\b", first) and len(squash(m.group(1))) >= 5:
        place.street, place.number = squash(m.group(1)), m.group(2)
    return place


def _path(url: str) -> str:
    return urlparse(url if "://" in url else "https://" + url).path


def _slug_words(url: str) -> set[str]:
    """Kennzeichnende Wörter der Seitenadresse, ohne den Namen der Kette selbst."""
    brand = squash(site_key(url).split("/")[0])
    return {w for w in words(_path(url)) if len(w) >= 4 and w not in GENERIC and not w.isdigit() and w not in brand}


class Branches:
    """Kennt alle gespeicherten Lokale und sagt, welche sich eine Webseite teilen."""

    def __init__(self, rows: list[dict]):
        self.places = {r["id"]: parse_address(r.get("address") or "") for r in rows}
        self.by_host: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            host = site_key(r.get("website") or "").split("/")[0]
            if host:
                self.by_host[host].append(r)
        self.shared = {h: rs for h, rs in self.by_host.items() if self._several(rs)}
        located = [(r["lat"], r["lng"], self.places[r["id"]].city) for r in rows
                   if r.get("lat") and r.get("lng") and self.places[r["id"]].city]
        for rs in self.shared.values():
            for r in rs:
                place = self.places[r["id"]]
                if not place.city and r.get("lat") and r.get("lng"):
                    place.city, place.city_sure = _nearest_city(r["lat"], r["lng"], located), False
                    near = {c for la, ln, c in located if _km(r["lat"], r["lng"], la, ln) < FAR_KM}
                    place.far = CITIES - near
            slugs = {r["id"]: _slug_words(r.get("website") or "") for r in rs}
            for r in rs:
                others = [slugs[o["id"]] for o in rs if o["id"] != r["id"] and slugs[o["id"]] != slugs[r["id"]]]
                self.places[r["id"]].slug = slugs[r["id"]] - (set.union(*others) if others else set())

    def _several(self, rs: list[dict]) -> bool:
        """Verschiedene Adressen (dasselbe Lokal steht in OSM manchmal doppelt)."""
        spots: list[tuple] = []
        for r in rs:
            if not (r.get("lat") and r.get("lng")):
                continue
            if all(_km(r["lat"], r["lng"], *s) > 0.15 for s in spots):
                spots.append((r["lat"], r["lng"]))
        return len(spots) > 1

    def view(self, r: dict) -> "View | None":
        """None: Webseite gehört nur einem Lokal, dort bleibt alles wie bisher."""
        rs = self.shared.get(site_key(r.get("website") or "").split("/")[0])
        if not rs:
            return None
        own = self.places.get(r["id"]) or parse_address(r.get("address") or "")
        others = [p for o in rs if o["id"] != r["id"] for p in [self.places[o["id"]]]
                  if not (p.street and p.street == own.street)]
        return View(own, others)


def _km(lat1, lng1, lat2, lng2) -> float:
    from math import cos, radians
    return (((lat1 - lat2) * 111.32) ** 2 + ((lng1 - lng2) * 111.32 * cos(radians(lat1))) ** 2) ** 0.5


def _nearest_city(lat: float, lng: float, located: list[tuple]) -> str:
    best = min(located, key=lambda x: (x[0] - lat) ** 2 + ((x[1] - lng) * 0.65) ** 2, default=None)
    return best[2] if best and _km(lat, lng, best[0], best[1]) <= MAX_CITY_KM else ""


@dataclass
class View:
    """Blick eines Lokals auf die Links der gemeinsamen Webseite."""
    own: Place
    others: list[Place]

    def is_own(self, url: str, label: str = "") -> bool:
        name = squash(_path(url)) + " " + squash(label)
        if self.own.street and len(self.own.street) >= 6 and self.own.street in name:
            return True
        return bool(self.own.slug & set(words(_path(url)) + words(label)))

    @staticmethod
    def _tokens(url: str, label: str) -> list[str]:
        return [SAME_CITY.get(w, w) for w in words(_path(url)) + words(label)]

    @staticmethod
    def _cities(url: str, tokens: list[str]) -> set[str]:
        path = words(_path(url))
        essen = any((a == "essen" and b in ESSEN_NEXT) or (b == "essen" and a in ESSEN_NEXT)
                    for a, b in zip(path, path[1:]))
        return {w for w in tokens if w in CITIES} | ({"essen"} if essen else set())

    def names_own_city(self, url: str, label: str = "") -> bool:
        """Vielleicht die eigene Filialseite (zählt erst, wenn die Adresse darauf steht)."""
        tokens = self._tokens(url, label)
        return bool(self.own.city) and (self.own.city in self._cities(url, tokens)
                                        or (self.own.city != "essen" and self.own.city in tokens))

    def is_foreign(self, url: str, label: str = "") -> bool:
        """Am Namen als Karte einer anderen Filiale erkennbar."""
        if self.is_own(url, label):
            return False
        tokens = self._tokens(url, label)
        cities = self._cities(url, tokens)
        known = {p.city for p in self.others if len(p.city) >= 4 and p.city not in GENERIC}
        cities |= known & set(tokens)
        if not self.own.city_sure:
            if cities:
                return cities <= self.own.far
        elif self.own.city and cities and self.own.city not in cities:
            return True
        if self.own.city in cities and self.own.city not in {p.city for p in self.others}:
            return False  # einzige Filiale in dieser Stadt
        name = squash(_path(url)) + " " + squash(label)
        if any(len(p.street) >= 7 and p.street in name for p in self.others):
            return True
        return any(p.slug & set(tokens) for p in self.others)

    def has_address(self, text: str) -> bool:
        return bool(self.own.full) and bool(re.search(re.escape(self.own.full) + r"(?!\d)", _numbers_kept(text)))


def _numbers_kept(text: str) -> str:
    """Wie squash, aber Zahlen verschmelzen nicht ("Türkenstr. 63, 80799" bleibt "turkenstr63 80799")."""
    return re.sub(r"(?<=\d) (?=\d)", "|", plain(text)).replace(" ", "").replace("strasse", "str")


def _links(html: str, base: str):
    for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
        url = join_url(base, a["href"]).split("#")[0]
        if urlparse(url).scheme in ("http", "https"):
            yield url, a.get_text(" ").strip()


def _same_host(url: str, base: str) -> bool:
    return urlparse(url).netloc.lower().removeprefix("www.") == urlparse(base).netloc.lower().removeprefix("www.")


def _is_pdf(url: str) -> bool:
    return urlparse(url).path.lower().endswith(".pdf")


def _changing(url: str) -> bool:
    """Signierte Adresse, die bei jedem Abruf anders lautet: gälte jedes Mal als neue Karte."""
    return any(k in urlparse(url).query.lower() for k in ("signature=", "key-pair-id=", "expires="))


def links_beside_address(html: str, base: str, view: View) -> list[str]:
    """Links aus dem Kasten, in dem die Adresse des Lokals steht (Standort-Übersicht).
    Steht darin noch eine zweite Postleitzahl, ist der Kasten schon zu groß."""
    if not view.own.full:
        return []
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    found: list[str] = []
    for node in soup.find_all(string=lambda s: bool(s) and view.own.street in squash(s)):
        box = node.parent
        for _ in range(8):
            if box is None or box.name in ("body", "html", "[document]"):
                break
            text = box.get_text(" ")
            if len(set(re.findall(r"\b\d{5}\b", text))) > 1:
                break
            if view.has_address(text):
                anchors = list(box.find_all("a", href=True))
                if box.name == "a" and box.get("href"):
                    anchors.append(box)
                urls = [join_url(base, a["href"]).split("#")[0] for a in anchors]
                urls = [u for u in urls if urlparse(u).scheme in ("http", "https")
                        and (_is_pdf(u) or (_same_host(u, base) and _path(u).strip("/")))
                        and site_key(u) != site_key(base)]
                if urls:
                    found += [u for u in urls if u not in found]
                    break
            box = box.parent
    return found


def _content(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["header", "footer", "nav"]):
        tag.decompose()
    return str(soup)


class _Cached:
    """Seiten der Kette je Gruppe nur einmal abrufen."""

    def __init__(self, fetcher):
        self.fetcher, self.pages = fetcher, {}

    def get(self, url):
        if url not in self.pages:
            self.pages[url] = self.fetcher.get(url)
        return self.pages[url]


def _page(url: str, fetcher) -> tuple[str, str, str] | None:
    """(Adresse nach Weiterleitung, HTML, sichtbarer Text); None bei Fehler oder PDF."""
    r = fetcher.get(url)
    if r is None or "pdf" in r.headers.get("Content-Type", ""):
        return None
    final = getattr(r, "url", url) or url
    html, text = fetch._with_browser_if_needed(final, r.text)
    return final, html, text


def _menus_on(final: str, html: str, text: str, view: View, fetcher) -> list[MenuSource]:
    """Karten, die auf der Filialseite selbst stehen oder in ihrem Inhalt als PDF verlinkt sind."""
    out = []
    if len(price_lines(text)) >= MIN_PAGE_PRICES:
        out.append(MenuSource(final, "html", text=text, html=html, final_url=final))
    content = _content(html)
    labels = dict(_links(content, final))
    links = [u for u in find_menu_links(content, final)
             if not is_drinks_pdf(u) and not view.is_foreign(u, labels.get(u, "")) and site_key(u) != site_key(final)]
    own_dir = unquote(_path(final)).rstrip("/") + "/"
    pages = 0
    for link in links:
        if len(out) >= fetch.MAX_PAGES_PER_SITE:
            break
        if _is_pdf(link):
            r = fetcher.get(link)
            if r is not None:
                out.append(MenuSource(link, "pdf", data=r.content))
        elif pages < 2 and len(own_dir) > 1 and (view.is_own(link) or unquote(_path(link)).startswith(own_dir)):
            pages += 1
            sub = _page(link, fetcher)
            if sub and len(price_lines(sub[2])) >= MIN_PAGE_PRICES:
                out.append(MenuSource(link, "html", text=sub[2]))
    return out


def has_own_path(website: str) -> bool:
    return len(_path(_with_scheme(website)).strip("/")) > 2


@lru_cache(maxsize=64)
def _pdf_text(data: bytes) -> str:
    from .extract import pdf_to_text
    return pdf_to_text(data)


def is_full_card(source: MenuSource) -> bool:
    """Kann diese Karte die allgemeine der Kette ersetzen? Mittags- oder Kinderkarten nicht."""
    from .extract import SCANNED_PDF_MAX_CHARS
    from .refresh import prices_in_window
    name = unquote(_path(source.url)).lower().rstrip("/").rsplit("/", 1)[-1]
    if any(w in name for w in FEAST_WORDS):
        return False
    menu_name = any(w in name for w in ("karte", "menu", "menü"))
    if any(w in name for w in PART_WORDS) and not any(w in name for w in ("speisekarte", "speisenkarte")):
        return False
    text = _pdf_text(source.data or b"") if source.kind == "pdf" else source.text or ""
    if source.kind == "pdf" and len(text.strip()) < SCANNED_PDF_MAX_CHARS:
        return menu_name
    return prices_in_window(MenuSource(source.url, "html", text=text)) >= MIN_CARD_PRICES


def _with_scheme(website: str) -> str:
    website = website.strip().split()[0]
    return website if website.startswith("http") else "https://" + website


def own_menus(website: str, view: View, fetcher) -> list[MenuSource]:
    """Karten der eigenen Filiale; leer, wenn sie sich nicht sicher erkennen lässt."""
    home = _page(_with_scheme(website), fetcher)
    if home is None:
        return []
    final, html, text = home
    if has_own_path(website):  # Filialseite ist schon eingetragen
        return _menus_on(final, html, text, view, fetcher) if view.has_address(text) or view.own.slug else []
    # Karten und Filialseiten, die Straße oder Filialnamen tragen oder neben der Adresse stehen
    pages = [(final, html)]
    overviews = [u for u, label in _links(html, final) if _same_host(u, final) and not _is_pdf(u)
                 and site_key(u) != site_key(final)
                 and (any(w in label.lower() for w in OVERVIEW_WORDS)
                      or any(w in _path(u).rstrip("/").rsplit("/", 1)[-1].lower() for w in OVERVIEW_WORDS))
                 and not view.is_foreign(u, label)]
    for u in list(dict.fromkeys(sorted(overviews, key=lambda u: len(_path(u)))))[:MAX_OVERVIEWS]:
        page = _page(u, fetcher)
        if page:
            pages.append(page[:2])
    cards: list[str] = []
    candidates: list[str] = []
    in_city: list[str] = []
    for base, page_html in pages:
        beside = links_beside_address(page_html, base, view)
        named = [u for u, label in _links(page_html, base)
                 if view.is_own(u, label) and (_is_pdf(u) or _same_host(u, base))]
        in_city += [u for u, label in _links(page_html, base) if _same_host(u, base) and not _is_pdf(u)
                    and view.names_own_city(u, label) and not view.is_foreign(u, label)]
        for u in beside + named:
            if view.is_foreign(u) or _changing(u) or (urlparse(u).query and not _is_pdf(u)):
                continue  # Seiten mit "?..." sind meist Bestellseiten
            target = cards if _is_pdf(u) else candidates
            if u not in target:
                target.append(u)
    cards = [u for u in cards if not is_drinks_pdf(u)]
    if cards:
        out = []
        for u in cards[:fetch.MAX_SUBPAGE_PDFS]:
            r = fetcher.get(u)
            if r is not None:
                out.append(MenuSource(u, "pdf", data=r.content))
        if any(is_full_card(s) for s in out):
            return out
    for u in list(dict.fromkeys(candidates + in_city))[:MAX_OWN_PAGES]:
        page = _page(u, fetcher)
        if page and view.has_address(page[2]) and len(_path(page[0]).strip("/")) > 2 \
                and len(set(re.findall(r"\b\d{5}\b", page[2]))) <= 2:
            menus = _menus_on(*page, view, fetcher)
            if any(is_full_card(s) for s in menus):
                return menus
    return []


@dataclass
class Part:
    """Lokale einer Webseite, für die dieselben Karten gelten."""
    group: list[dict]
    sources: list[MenuSource]
    own: bool = False  # Karte der eigenen Filiale gefunden
    stale: set = field(default_factory=set)  # bisherige Quellen, die nicht (mehr) zu diesen Lokalen gehören
    home: tuple[str, str] | None = None  # (HTML, Adresse) der eingetragenen Seite, für die Öffnungszeiten


def _for_branch_page(r: dict, view: View, fetcher, collect) -> tuple[list[MenuSource], set[str], bool]:
    """Eingetragen ist schon die Filialseite: (Quellen, weggelassene Adressen, eigene Karte?)."""
    base = collect(r["website"], fetcher, skip=view.is_foreign)
    own = own_menus(r["website"], view, fetcher) if base else []
    own_dir = unquote(_path(_with_scheme(r["website"]))).rstrip("/") + "/"
    linked = {s.url for s in own}

    def general(s: MenuSource) -> bool:  # allgemeine Seite der Kette, z. B. /menue/
        return (s.kind == "html" and s is not base[0] and s.url not in linked and not view.is_own(s.url)
                and not (unquote(_path(s.url)).rstrip("/") + "/").startswith(own_dir))

    named = [s for s in base + own if s.kind == "pdf" and view.is_own(s.url) and is_full_card(s)]
    drop = [s for s in base if general(s) or (named and s.kind == "pdf" and s.url not in linked
                                              and not view.is_own(s.url))]
    rest = [s for s in base if s not in drop]
    if not any(is_full_card(s) for s in rest):
        have = {s.url for s in rest}
        rest += [s for s in own if s.url not in have]
    if not drop or not any(is_full_card(s) for s in rest):
        return base, set(), False
    return rest, {s.url for s in drop}, True


def parts_of(group: list[dict], branches: Branches | None, fetcher, collect=collect_menu_sources) -> list[Part]:
    """Quellen je Filiale. Lokale mit denselben Quellen bleiben zusammen, damit
    die KI jede Karte nur einmal liest."""
    if branches is None or branches.view(group[0]) is None:
        return [Part(group, collect(group[0]["website"], fetcher))]
    cached = _Cached(fetcher)
    parts: dict[tuple, Part] = {}
    for r in group:
        view = branches.view(r)
        old = set(r.get("fingerprint") or {}) | set(r.get("names") or {})
        if has_own_path(r["website"]):
            sources, dropped, own = _for_branch_page(r, view, cached, collect)
        else:
            sources, dropped = own_menus(r["website"], view, cached), old
            own = bool(sources)
            if not own:
                sources, dropped = collect(r["website"], cached, skip=view.is_foreign), set()
        urls = tuple(s.url for s in sources)
        stale = {u for u in old if u not in urls and (u in dropped or view.is_foreign(u))} if sources else set()
        part = parts.setdefault((own, urls), Part([], sources, own))
        part.group.append(r)
        part.stale |= stale
        if own and part.home is None:
            page = _page(_with_scheme(r["website"]), cached)
            part.home = (page[1], page[0]) if page else None
    return list(parts.values())

"""Webseiten wie ein echter Browser öffnen.

Viele kleine Pizzerien und Imbisse nutzen Bestellshops, die die Speisekarte
erst im Browser per JavaScript nachladen (z. B. Ariana Pizza Haus Gröbenzell).
Ein normaler Abruf sieht dort nur den Seitentitel. Für solche Seiten öffnet der
Crawler die Seite in einem unsichtbaren Chromium (Playwright) und liest den
fertigen Inhalt, auch aus eingebetteten Rahmen (iframes).

Der Browser läuft in einem eigenen Prozess (python -m guenstig_crawler.render URL),
weil Playwright nicht von mehreren Threads gleichzeitig benutzt werden darf und
das Auffrischen mit vielen Threads arbeitet. Ist Playwright nicht installiert
(z. B. bei den Tests), wird einfach nichts gerendert.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
from pathlib import Path

BROWSER_MIN_TEXT = 400  # weniger sichtbarer Text: Seite lädt ihren Inhalt vermutlich per JavaScript
RENDER_TIMEOUT_S = 90
_parallel = threading.Semaphore(3)  # höchstens 3 Browser gleichzeitig (Speicher im Actions-Runner)
_available: bool | None = None


def needs_browser(html: str, text: str) -> bool:
    """Fast leere Seite mit Skripten: Inhalt kommt wahrscheinlich per JavaScript."""
    from .fetch import has_prices
    return len(text) < BROWSER_MIN_TEXT and not has_prices(text) and "<script" in html.lower()


def browser_available() -> bool:
    global _available
    if _available is None:
        try:
            import playwright  # noqa: F401
            _available = True
        except ImportError:
            _available = False
    return _available


def render(url: str, click_hours: bool = False) -> str | None:
    """Fertig geladene Seite als HTML (alle Rahmen hintereinander), sonst None.

    Mit click_hours werden zusätzlich Knöpfe/Reiter wie "Öffnungszeiten",
    "Info" oder "Kontakt" angeklickt und was danach erscheint (Fenster,
    aufgeklappte Bereiche, Unterseiten) mit angehängt.
    """
    if not browser_available():
        return None
    cmd = [sys.executable, "-m", "guenstig_crawler.render", url] + (["--klick"] if click_hours else [])
    with _parallel:
        try:
            p = subprocess.run(cmd,
                               capture_output=True, timeout=RENDER_TIMEOUT_S,
                               cwd=Path(__file__).resolve().parent.parent)
        except subprocess.TimeoutExpired:
            print(f"    Browser: Zeitüberschreitung bei {url}", file=sys.stderr)
            return None
    if p.returncode != 0:
        err = p.stderr.decode(errors="replace").strip().splitlines()
        print(f"    Browser: Fehler bei {url}: {err[-1] if err else p.returncode}", file=sys.stderr)
        return None
    html = p.stdout.decode(errors="replace")
    return html or None


# Beschriftungen, hinter denen Bestellshops und Baukasten-Seiten ihre Zeiten verstecken
CLICK_WORDS = re.compile(r"öffnungszeit|oeffnungszeit|opening hours|geöffnet|^info|informationen|"
                         r"über uns|ueber uns|about|kontakt|contact|impressum", re.I)
MAX_CLICKS = 5

# Sucht kurze, sichtbare Beschriftungen und gibt ihre Nummer zurück (ganz innen zuerst).
_FIND_JS = r"""
(pattern) => {
  const re = new RegExp(pattern, 'i');
  const els = Array.from(document.querySelectorAll(
      'button, a, [role=button], [role=tab], [onclick], li, span, div, p, h2, h3, h4'));
  const hits = [];
  els.forEach((el) => {
    const t = (el.innerText || '').trim();
    if (!t || t.length > 40 || !re.test(t)) return;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return;
    if (el.querySelector('button, a, [role=button]') && el.tagName !== 'A' && el.tagName !== 'BUTTON') return;
    el.setAttribute('data-gek-klick', String(hits.length));
    hits.push(t);
  });
  return hits;
}
"""


def _frames_html(page) -> str:
    parts = []
    for frame in page.frames:
        try:
            parts.append(frame.content())
        except Exception:  # noqa: BLE001 – Rahmen kann inzwischen weg sein
            continue
    return "\n".join(parts)


def _click_hours(page, url: str) -> list[str]:
    """Knöpfe wie "Öffnungszeiten" anklicken, jeweils den neuen Inhalt merken."""
    found: list[str] = []
    try:
        labels = page.evaluate(_FIND_JS, CLICK_WORDS.pattern)
    except Exception:  # noqa: BLE001
        return found
    # "Öffnungszeiten" zuerst, dann Info/Über uns, zuletzt Kontakt/Impressum
    order = sorted(range(len(labels)), key=lambda i: (
        0 if re.search(r"ffnungszeit|opening|geöffnet", labels[i], re.I) else
        1 if re.search(r"info|über|ueber|about", labels[i], re.I) else 2))
    seen: set[str] = set()
    for i in order:
        if len(found) >= MAX_CLICKS:
            break
        key = labels[i].lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            page.locator(f"[data-gek-klick='{i}']").first.click(timeout=3000)
            page.wait_for_timeout(1500)
            found.append(_frames_html(page))
            if page.url.split("#")[0] != url.split("#")[0]:  # zu einer Unterseite gewechselt
                page.go_back(wait_until="domcontentloaded", timeout=15_000)
                page.wait_for_timeout(1000)
                page.evaluate(_FIND_JS, CLICK_WORDS.pattern)  # Markierungen neu setzen
            else:
                page.keyboard.press("Escape")  # Fenster wieder schließen
        except Exception:  # noqa: BLE001 – Knopf verdeckt oder weg: nächster
            continue
    return found


def _render_in_browser(url: str, click_hours: bool = False) -> str:
    from playwright.sync_api import sync_playwright

    from .osm import USER_AGENT

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(user_agent=USER_AGENT, locale="de-DE",
                                    viewport={"width": 1280, "height": 1600})
            page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            try:
                page.wait_for_load_state("networkidle", timeout=20_000)
            except Exception:  # noqa: BLE001 – manche Seiten laden ständig nach
                pass
            # Nach unten scrollen: manche Shops laden weitere Kategorien erst beim Scrollen.
            for _ in range(6):
                page.mouse.wheel(0, 4000)
                page.wait_for_timeout(700)
            page.wait_for_timeout(1500)
            parts = [_frames_html(page)]
            if click_hours:
                parts.extend(_click_hours(page, url))
            return "\n".join(parts)
        finally:
            browser.close()


if __name__ == "__main__":
    sys.stdout.write(_render_in_browser(sys.argv[1], click_hours="--klick" in sys.argv[2:]))

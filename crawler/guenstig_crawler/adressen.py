"""Links von Webseiten zu vollständigen Adressen machen."""
from __future__ import annotations

from urllib.parse import urljoin, urlsplit


def join_url(base: str, link: str) -> str:
    """Wie urljoin, aber "" bei einer kaputten Adresse (z. B. "https://[bild]/a.jpg").
    urljoin wirft dort einen Fehler; ein einziges Bild bei Burger King Kassel hat
    so am 1.1.2027 den ganzen Lauf abgebrochen."""
    try:
        url = urljoin(base, link)
        urlsplit(url)  # ohne base prüft urljoin nichts
    except ValueError:
        return ""
    return url

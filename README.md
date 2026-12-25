# Günstig essen – Crawler

Sammelt die günstigsten Gerichte von Restaurant-Webseiten für die App „Günstig essen“
und speichert sie in Supabase. Die App selbst liegt in einem eigenen, privaten Repository.

| Ordner | Inhalt |
| --- | --- |
| `crawler/` | Python-Crawler: OpenStreetMap → Restaurant-Webseiten → KI (Gemini/Groq) → Supabase |
| `supabase/` | Datenbank-Schema und Anleitung |
| `.github/workflows/crawler.yml` | Lässt den Crawler täglich auf GitHub laufen |

## Einrichten

Repo → Settings → Secrets and variables → Actions → „New repository secret“:
`GEMINI_API_KEY`, `GROQ_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`,
optional `GEMINI_FREE_API_KEY` (Gemini-Schlüssel aus einem Google-Projekt ohne Abrechnung, für die täglichen Läufe;
der bezahlte `GEMINI_API_KEY` wird nur in Läufen mit Kostendeckel benutzt),
optional `GOOGLE_PLACES_KEY` (Google-Kennungen für die Fotos, siehe `crawler/guenstig_crawler/place_ids.py`).
Danach Actions → „Speisekarten-Crawler“ → „Run workflow“.

Lokal testen (Linux):

```
cd crawler
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q tests
```

## Regeln für den Crawler

- robots.txt wird beachtet, offener User-Agent, 1,5 Sekunden Pause zwischen Anfragen.
- Gespeichert werden nur Gericht, Preis und Zeiten, keine Texte oder Bilder der Webseiten.
- Unveränderte Speisekarten werden nicht erneut an die KI geschickt.
- Restaurantdaten © OpenStreetMap-Mitwirkende (ODbL).

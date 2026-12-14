"""Gerichtnamen und Angebote ins Englische übersetzen (kostenlos über Groq).

Läuft nach dem Crawlen: holt Gerichte ohne englischen Namen aus Supabase,
übersetzt die verschiedenen Texte in Paketen und speichert name_en/special_en.
Braucht die Spalten aus supabase/englisch.sql.
"""
from __future__ import annotations

import sys

from .extract import GroqExtractor, QuotaExhausted

PROMPT = """Übersetze die folgenden deutschen Gerichtnamen und Angebote von
Speisekarten ins Englische, kurz und natürlich, wie auf einer englischen
Speisekarte. Bekannte Eigennamen (z. B. Schnitzel, Currywurst, Leberkäse,
Döner, Pizza Margherita) dürfen bleiben, ergänze bei Bedarf kurz (z. B.
"Schweinebraten mit Knödel" -> "Roast pork with dumpling"). Ist ein Text schon
Englisch, gib ihn unverändert zurück.
Antworte NUR mit JSON in der Form {"t": {"<deutscher Text>": "<englisch>", ...}}
und übersetze JEDEN Text genau einmal."""

BATCH = 60


def translate(texts: list[str], groq: GroqExtractor) -> dict[str, str]:
    """Deutsch -> Englisch für alle Texte (in Paketen). Fehlende bleiben weg."""
    result: dict[str, str] = {}
    for i in range(0, len(texts), BATCH):
        chunk = texts[i:i + BATCH]
        data = groq._chat(PROMPT, "\n".join(chunk), max_tokens=4000)
        mapping = data.get("t", data) if isinstance(data, dict) else {}
        if not isinstance(mapping, dict):
            continue
        wanted = set(chunk)
        for de, en in mapping.items():
            if de in wanted and isinstance(en, str) and en.strip():
                result[de] = en.strip()[:200]
    return result


def run_translate(store, limit: int, groq: GroqExtractor | None = None) -> int:
    """Bis zu `limit` verschiedene Texte übersetzen und speichern.

    Zuerst die Gerichte rund um die Orte, an denen die App zuletzt benutzt
    wurde, danach die übrigen (ältere zuerst).
    """
    try:
        near = store.texts_without_english(limit, store.recently_used_restaurant_ids())
        left = limit - len(near["names"]) - len(near["specials"])
        rest = store.texts_without_english(left) if left > 0 else {"names": set(), "specials": set()}
    except RuntimeError as e:
        if "name_en" in str(e) or "special_en" in str(e):
            print("Hinweis: Spalten name_en/special_en fehlen in Supabase "
                  "(supabase/englisch.sql ausführen), nichts übersetzt", file=sys.stderr)
            return 0
        raise
    names = near["names"] | rest["names"]
    specials = near["specials"] | rest["specials"]
    first = sorted(near["names"] | near["specials"])
    texts = first + sorted((names | specials) - set(first))
    print(f"Übersetzen: {len(names)} Gerichtnamen, {len(specials)} Angebote "
          f"({len(first)} davon in der Nähe zuletzt genutzter Orte)", file=sys.stderr)
    if not texts:
        return 0
    groq = groq or GroqExtractor()
    done = 0
    for i in range(0, len(texts), BATCH):
        try:
            found = translate(texts[i:i + BATCH], groq)
        except QuotaExhausted as e:
            print(f"Groq-Kontingent aufgebraucht, Rest beim nächsten Lauf: {e}", file=sys.stderr)
            break
        for de, en in found.items():
            if de in names:
                store.save_english("name", de, en)
            if de in specials:
                store.save_english("special", de, en)
            done += 1
    print(f"Übersetzt: {done} von {len(texts)} Texten", file=sys.stderr)
    return 0

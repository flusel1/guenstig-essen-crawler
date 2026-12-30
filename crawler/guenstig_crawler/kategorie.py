"""Gerichte in Kategorien einordnen (Pizza, Pasta, Burger, ...), kostenlos.

Zuerst nach festen Stichwörtern im Namen (z. B. "Pizza", "Spaghetti",
"Döner"). Was so nicht eindeutig ist, ordnet das kostenlose Groq ein.
Gespeichert wird der Schlüssel in der Spalte dishes.kind (supabase/kategorien.sql).
Die App zeigt daraus die Kategorien-Liste in der Gerichte-Ansicht.
"""
from __future__ import annotations

import json
import re
import sys
import time

from .extract import GroqExtractor, QuotaExhausted

# Schlüssel -> deutscher Name (die App hat eigene deutsche/englische Texte).
KINDS = {
    "pizza": "Pizza & Flammkuchen",
    "pasta": "Pasta",
    "burger": "Burger",
    "doener": "Döner & Kebab",
    "schnitzel": "Schnitzel",
    "fleisch": "Fleisch & Hausmannskost",
    "fisch": "Fisch & Meeresfrüchte",
    "asiatisch": "Asiatisch & Indisch",
    "salat": "Salate",
    "suppe": "Suppen & Eintöpfe",
    "sonstiges": "Sonstiges",
}

# Reihenfolge zählt: das erste passende Stichwort gewinnt.
# ("Salat mit Hähnchen" -> Salat, "Pasta mit Lachs" -> Pasta, "Döner-Teller" -> Döner)
# Ein Leerzeichen vorn/hinten heißt: dort muss das Wort anfangen/enden
# (" ente" passt zu "Ente mit Rotkraut", aber nicht zu "Polenta").
_RULES: list[tuple[str, list[str]]] = [
    ("fleisch", ["currywurst"]),  # sonst würde "curry" sie zu Asiatisch machen
    ("doener", ["döner", "doner", "döener", "doener", "dürüm", "durum", "dürum", "yufka",
                "kebab", "kebap", "lahmacun", "iskender", "adana", "köfte", "kofte",
                "falafel", "gyros", "souvlaki", "cevapcici", "ćevapčići", "pljeskavica",
                "shawarma", "schawarma"]),
    ("burger", ["burger", "cheeseburger"]),
    ("pizza", ["pizza", "pizzen", "flammkuchen", "calzone", "pinsa", "focaccia"]),
    ("asiatisch", ["japanisch", "chinesisch", "vietnamesisch", "koreanisch", "indisch",
                   "asiatisch", "asia ", "sushi", "maguro", " sake ", "unagi", " ebi ",
                   " tamago", "hosomaki", "uramaki", "futomaki", "temaki", "inside out",
                   "california roll", "chirashi", "onigiri", "edamame", "poke", "poké",
                   " roll ", " rolls ", "hamachi", "kappa", "tekka", "ikura", " maki", "nigiri", "sashimi", "ramen", " udon", " soba ", " pho ",
                   "phở", "bun bo", "bún", "bami", " nasi ", " mie ", "glasnudel", " wok",
                   "chop suey", "chow mein", "teriyaki", "tempura", "gyoza", "dim sum",
                   "frühlingsrolle", "fruehlingsrolle", "bibimbap", "bulgogi", "kimchi",
                   "katsu", "yakitori", "tom yum", "tom kha", "pad thai", "pad kra",
                   " thai", "süß-sauer", "süss-sauer", "suess-sauer", "süßsauer",
                   "kung pao", "szechuan", " don ", "tofu", "miso", "yasai", "donburi", "sichuan", "ente kross", "knusprige ente",
                   "tikka", "masala", "biryani", "biriyani", "korma", "vindaloo",
                   "tandoori", "paneer", " dal ", " daal", " dhal", " saag", "palak",
                   "jalfrezi", "madras", " naan", "samosa", "pakora", "curry"]),
    ("pasta", ["pasta", "spaghetti", "penne", "tagliatelle", "rigatoni", "linguine",
               "fettuccine", "farfalle", "fusilli", "tortellini", "tortelloni", "ravioli",
               "lasagne", "lasagna", "gnocchi", "maccheroni", "makkaroni", "pappardelle",
               "cannelloni", "carbonara", "bolognese", "aglio e olio"]),
    ("schnitzel", ["schnitzel", "cordon bleu", "escalope", "milanese"]),
    ("suppe", ["suppe", "eintopf", "soup", "brühe", "consommé", "minestrone", "chili con carne"]),
    ("salat", ["salat", "salad", "insalata", "caesar"]),
    ("fisch", ["fisch", "lachs", "forelle", "zander", "kabeljau", "dorade", "seelachs",
               "scholle", "thunfisch", "garnele", "scampi", "shrimp", "calamari",
               "tintenfisch", "muschel", "matjes", "hering", "backfisch", " fish",
               "salmon", "pangasius", "rotbarsch", "saibling", "wolfsbarsch", "branzino"]),
    ("fleisch", ["braten", "schweinsbraten", "schäufele", "haxe", "schweinshaxe", "gulasch",
                 "goulash", "leberkäs", "fleischpflanzerl", "frikadelle", "bulette",
                 "rouladen", "roulade", "currywurst", "bratwurst", "weißwurst", "weisswurst",
                 "würstl", "wurst", "steak", "rumpsteak", "entrecôte", "filet", "geschnetzeltes",
                 "kotelett", "hähnchen", "haehnchen", "hendl", "chicken", " pute", " ente ",
                 "entenbrust", "entenkeule", " rind", "schwein", " kalb", " lamm", "spare ribs", "ribs", "cevapi",
                 "sauerbraten", "tafelspitz", "kassler", "kasseler", "leberknödel",
                 "spätzle", "spaetzle", "spatzen", "knödel", "maultaschen", "schupfnudeln",
                 "würst", "krainer", "debrecziner", " wiener ", "schaschlik", "lüngerl",
                 "gröstl", "pork", "beef", " roast"]),
    # Zuletzt: Belegtes Brot ohne Fleisch/Fisch und Obst sind keine Salate
    # ("Gemüse Sandwich", "Fruchtplatte" standen unter Salate, Dezember 2026).
    ("sonstiges", ["sandwich", "panini", "tramezzin", "baguette", "ciabatta", "bagel",
                   " toast", " wrap", " wraps", "fruchtplatte", "früchteplatte", "obstplatte",
                   "fruchtteller", "früchteteller", "obstteller", "obstsalat", "fruchtsalat",
                   "früchtesalat"]),
]

# Steht eines davon im Hauptteil des Namens, ist es kein Salat ("Caesar Wrap").
_NO_SALAD = re.compile(r"sandwich|panini|tramezzin|baguette|ciabatta|bagel|\btoast|\bwraps?\b"
                       r"|obstsalat|fruchtsalat|früchtesalat")
# Ab hier folgen nur noch Beilagen: "Zander mit Salat" ist kein Salat.
_SIDES = re.compile(r"\b(?:mit|dazu|inkl|inklusive|with)\b")


def _pattern(word: str) -> re.Pattern:
    return re.compile((r"\b" if word.startswith(" ") else "") + re.escape(word.strip())
                      + (r"\b" if word.endswith(" ") else ""))


_PATTERNS = [(kind, [_pattern(w) for w in words]) for kind, words in _RULES]


def is_salad(text: str) -> bool:
    """Ist das Gericht selbst ein Salat, nicht nur die Beilage oder ein Brot?"""
    main = _SIDES.split(text, maxsplit=1)[0]
    if not main.strip():  # Name beginnt mit "Mit ..."
        main = text
    salad = dict(_PATTERNS)["salat"]
    return any(p.search(main) for p in salad) and not _NO_SALAD.search(main)


def rule_kind(name: str) -> str | None:
    """Kategorie nach Stichwort im Namen, None wenn keins passt."""
    text = " " + (name or "").lower() + " "
    for kind, patterns in _PATTERNS:
        if kind == "salat":
            if is_salad(text):
                return kind
        elif any(p.search(text) for p in patterns):
            return kind
    return None


PROMPT = """Ordne jedes Gericht einer Speisekarte genau einer Kategorie zu.
Erlaubte Kategorien (nur diese Schlüssel verwenden):
pizza (Pizza, Flammkuchen), pasta (italienische Nudeln, Lasagne, Gnocchi; Risotto ist KEINE Pasta),
burger, doener (Döner, Dürüm, Kebab, Gyros, Falafel, Balkan-Grill), schnitzel,
fleisch (Fleischgerichte, Braten, Steak, Geflügel, Wurst, bayerische/deutsche Hausmannskost),
fisch (Fisch und Meeresfrüchte), asiatisch (chinesisch, thai, vietnamesisch, japanisch,
koreanisch, indisch, Currys, Sushi),
salat (nur echte Salate; ein Gericht mit Salat als Beilage, belegte Brote und Obst sind KEIN Salat),
suppe (Suppen und Eintöpfe),
sonstiges (alles andere, z. B. Risotto, Bowls, Wraps, Sandwiches, Obst, Aufläufe, Mittagsmenüs ohne Angabe).
Antworte NUR mit JSON in der Form {"k": {"<Gericht>": "<schlüssel>", ...}}
und ordne JEDES Gericht genau einmal zu."""

BATCH = 80


def classify_with_ai(names: list[str], groq: GroqExtractor) -> dict[str, str]:
    """Gericht -> Kategorie-Schlüssel über Groq (in Paketen). Unklare fehlen."""
    result: dict[str, str] = {}
    for i in range(0, len(names), BATCH):
        chunk = names[i:i + BATCH]
        data = groq._chat(PROMPT, "\n".join(chunk), max_tokens=4000)
        mapping = data.get("k", data) if isinstance(data, dict) else {}
        if not isinstance(mapping, dict):
            continue
        wanted = set(chunk)
        for name, kind in mapping.items():
            kind = str(kind or "").strip().lower()
            if name in wanted and kind in KINDS:
                result[name] = kind
    return result


class GeminiChat:
    """Bezahlte Gemini-KI mit derselben Schnittstelle wie Groq (_chat),
    zählt die Kosten mit und hört am Kostendeckel auf."""

    def __init__(self, max_cost_usd: float, extractor=None):
        from .extract import GeminiExtractor
        self.gemini = extractor or GeminiExtractor()
        self.max_cost_usd = max_cost_usd

    @property
    def cost_usd(self) -> float:
        return self.gemini.cost_usd

    def _chat(self, prompt: str, text: str, max_tokens: int = 4000) -> dict:
        if self.gemini.cost_usd >= self.max_cost_usd:
            raise QuotaExhausted(f"Kostendeckel {self.max_cost_usd:.2f} $ erreicht")
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt + "\n--- GERICHTE ---\n" + text}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "maxOutputTokens": max_tokens},
        }
        from .extract import API_URL
        g = self.gemini
        for _ in range(4):
            r = g.session.post(API_URL.format(model=g.model), headers={"x-goog-api-key": g.api_key},
                               json=body, timeout=120)
            if r.status_code == 402:
                raise QuotaExhausted(f"Gemini: {r.status_code} {r.text[:200]}")
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(20)
                continue
            r.raise_for_status()
            response = r.json()
            usage = response.get("usageMetadata", {})
            g.cost_usd += (usage.get("promptTokenCount", 0) * g.price_in
                           + (usage.get("candidatesTokenCount", 0)
                              + usage.get("thoughtsTokenCount", 0)) * g.price_out) / 1e6
            try:
                data = json.loads(response["candidates"][0]["content"]["parts"][0]["text"])
            except (KeyError, IndexError, TypeError, json.JSONDecodeError):
                return {}
            return data if isinstance(data, dict) else {}
        return {}


# Lokal-Kontext: Gerichte unter "Sonstiges" bekommen die Kategorie, die bei
# den übrigen Gerichten des Lokals klar überwiegt (z. B. "Chori Sake" beim
# Sushi-Lokal -> Asiatisch, "Capri" bei der Pizzeria -> Pizza).
MIN_KNOWN = 3      # so viele eingeordnete Gerichte braucht das Lokal mindestens
MIN_SHARE = 0.7    # Anteil der häufigsten Kategorie daran


def _not_a_salad(name: str) -> str | None:
    """Richtige Kategorie, wenn ein als Salat gespeichertes Gericht sicher keiner
    ist, sonst None (z. B. "Tomate Mozzarella": Einordnung der KI bleibt)."""
    rule = rule_kind(name)
    if rule:
        return rule if rule != "salat" else None
    text = " " + name.lower() + " "
    only_side = any(p.search(text) for p in dict(_PATTERNS)["salat"])
    return "sonstiges" if only_side else None


def kinds_from_context(rows: list[dict]) -> dict[int, str]:
    """rows: {id, restaurant_id, name, kind}. Ergebnis: Gericht-id -> neue Kategorie
    für Gerichte ohne bzw. mit "sonstiges", dazu falsch als Salat gespeicherte.
    "salat" wird nie nur wegen der übrigen Karte vergeben: in einem Café mit
    vielen Salaten ist die Fruchtplatte trotzdem keiner."""
    by_restaurant: dict[str, list[dict]] = {}
    for row in rows:
        by_restaurant.setdefault(row["restaurant_id"], []).append(row)
    result: dict[int, str] = {}
    for dishes in by_restaurant.values():
        known: dict[str, int] = {}
        open_rows = []
        for d in dishes:
            kind = d.get("kind")
            if kind == "salat" and (right := _not_a_salad(d.get("name") or "")):
                result[d["id"]] = kind = right
                if right == "sonstiges":
                    continue
            if kind in (None, "sonstiges"):
                rule = rule_kind(d.get("name") or "")
                if rule == "sonstiges":  # steht fest, nicht nach der übrigen Karte
                    if kind is None:
                        result[d["id"]] = rule
                elif rule:
                    result[d["id"]] = rule
                    known[rule] = known.get(rule, 0) + 1
                else:
                    open_rows.append(d)
            else:
                known[kind] = known.get(kind, 0) + 1
        total = sum(known.values())
        if not open_rows or total < MIN_KNOWN:
            continue
        top, count = max(known.items(), key=lambda kv: kv[1])
        if count / total >= MIN_SHARE and top != "salat":
            for d in open_rows:
                result[d["id"]] = top
    return result


def run_context(store) -> int:
    """Kategorien nach Lokal-Kontext und neuen Stichwörtern nachbessern (kostenlos)."""
    rows = store.dishes_for_context()
    changes = kinds_from_context(rows)
    by_kind: dict[str, list[int]] = {}
    for dish_id, kind in changes.items():
        by_kind.setdefault(kind, []).append(dish_id)
    for kind, ids in by_kind.items():
        store.set_kind_for_ids(ids, kind)
    print(f"Lokal-Kontext: {len(changes)} Gerichte umsortiert "
          + ", ".join(f"{k} {len(v)}" for k, v in sorted(by_kind.items())), file=sys.stderr)
    return len(changes)


def run_classify(store, limit: int, groq: GroqExtractor | None = None) -> int:
    """Bis zu `limit` Gerichtnamen ohne Kategorie einordnen und speichern."""
    try:
        names = sorted(store.names_without_kind(limit))
    except RuntimeError as e:
        if "kind" in str(e):
            print("Hinweis: Spalte kind fehlt in Supabase (supabase/kategorien.sql "
                  "ausführen), nichts eingeordnet", file=sys.stderr)
            return 0
        raise
    by_rule = {n: k for n in names if (k := rule_kind(n))}
    rest = [n for n in names if n not in by_rule]
    print(f"Kategorien: {len(names)} Gerichtnamen ohne Kategorie, {len(by_rule)} per "
          f"Stichwort, {len(rest)} für die KI", file=sys.stderr)
    for name, kind in by_rule.items():
        store.save_kind(name, kind)
    done_ai = 0
    if rest:
        groq = groq or GroqExtractor()
        for i in range(0, len(rest), BATCH):
            chunk = rest[i:i + BATCH]
            try:
                found = classify_with_ai(chunk, groq)
            except QuotaExhausted as e:
                print(f"Groq-Kontingent aufgebraucht, Rest beim nächsten Lauf: {e}", file=sys.stderr)
                break
            if not found:
                continue  # KI-Antwort unbrauchbar: beim nächsten Lauf nochmal
            for name in chunk:
                # Was die KI nicht einordnen kann, kommt zu "Sonstiges" (sonst
                # würde es jeden Tag erneut angefragt).
                store.save_kind(name, found.get(name, "sonstiges"))
            done_ai += len(found)
    print(f"Eingeordnet: {len(by_rule)} per Stichwort, {done_ai} per KI", file=sys.stderr)
    if isinstance(groq, GeminiChat):
        print(f"Kosten Gemini: {groq.cost_usd:.4f} $", file=sys.stderr)
    if hasattr(store, "dishes_for_context"):
        run_context(store)
    return 0

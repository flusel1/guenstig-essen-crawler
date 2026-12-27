from datetime import datetime, timedelta, timezone

import pytest

from guenstig_crawler import place_ids as pi


@pytest.fixture(autouse=True)
def keine_pause(monkeypatch):
    """Die Tests prüfen den normalen Lauf, unabhängig von einer gerade gesetzten Pause."""
    monkeypatch.setattr(pi, "PAUSED_UNTIL", datetime(2020, 1, 1, tzinfo=timezone.utc))


def test_pause_asks_google_nothing(monkeypatch):
    monkeypatch.setattr(pi, "PAUSED_UNTIL", datetime.now(timezone.utc) + timedelta(days=1))
    st, g = Store([dict(R)]), FakeGoogle(["A"], {"A": place()})
    assert pi.run(st, "k", session=g) == {"pausiert": True}
    assert not g.calls and not st.saved

R = {"id": "osm-node-1", "name": "Ariana Pizza Haus", "lat": 48.1958, "lng": 11.3734,
     "address": "Kirchenstraße 31, 82194 Gröbenzell"}


class Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, str(data)

    def json(self):
        return self._data


class FakeGoogle:
    """search: Liste von ids; places: id -> Felder (inkl. displayName)."""

    def __init__(self, search, places, status=200):
        self.search, self.places, self.status = search, places, status
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(("search", headers["X-Goog-FieldMask"]))
        if self.status != 200:
            return Resp({}, self.status)
        if "displayName" in headers["X-Goog-FieldMask"]:
            return Resp({"places": [{"id": i, **self.places.get(i, {})} for i in self.search]})
        return Resp({"places": [{"id": i} for i in self.search]})

    def get(self, url, params=None, headers=None, timeout=None):
        pid = url.rsplit("/", 1)[1]
        mask = headers["X-Goog-FieldMask"]
        self.calls.append(("details", mask))
        if pid not in self.places:
            return Resp({}, 404)
        p = self.places[pid]
        out = {"id": p.get("newId", pid)}
        if "types" in mask:
            out.update({k: p[k] for k in ("types", "location", "formattedAddress") if k in p})
        if "displayName" in mask:
            out["displayName"] = p.get("displayName")
        return Resp(out)


def place(lat=48.1958, lng=11.3734, addr="Kirchenstraße 31, 82194 Gröbenzell, Deutschland",
          types=("restaurant", "food"), name="Ariana Pizza Haus"):
    return {"types": list(types), "location": {"latitude": lat, "longitude": lng},
            "formattedAddress": addr, "displayName": {"text": name}}


def client(fake, **kw):
    return pi.PlacesClient("k", session=fake, **kw)


def test_names_like_app():
    assert pi.names_match(pi.name_tokens("Wirtshaus Stadl"), pi.name_tokens("Stadl"))
    assert not pi.names_match(pi.name_tokens("Stadl"),
                              pi.name_tokens("Kunst im Stadl – Kulturfestival"))
    assert not pi.names_match(pi.name_tokens("Ariana"), pi.name_tokens("El Greco"))


def test_house_number_and_address():
    assert pi.house_number("Kirchenstraße 31a, 82194 Gröbenzell") == "31a"
    assert pi.house_number("82194 Gröbenzell") == ""
    assert pi.same_address("Kirchenstraße 31, 82194 X", "Kirchenstr. 31, 82194 X, Deutschland")
    assert not pi.same_address("Kirchenstraße 31, 82194 X", "Kirchenstraße 33, 82194 X")
    assert not pi.same_address("Kirchenstraße 31, 82194 X", "Bahnhofstraße 31, 82194 X")


def test_sure_hit_needs_only_free_search_and_one_essentials():
    g = FakeGoogle(["A"], {"A": place()})
    c = client(g)
    assert pi.find_place_id(R, c) == "A"
    assert c.calls["essentials"] == 1 and c.calls["pro"] == 0
    assert g.calls[0] == ("search", "places.id")  # kostenlose Stufe


def test_not_food_or_far_is_rejected_without_name_check():
    g = FakeGoogle(["A", "B"], {"A": place(types=("church",)), "B": place(lat=48.20)})
    c = client(g)
    assert pi.find_place_id(R, c) == ""
    assert c.calls["pro"] == 0


def test_doubt_is_settled_by_name():
    # andere Hausnummer -> Zweifel -> Name passt
    g = FakeGoogle(["A"], {"A": place(addr="Kirchenstraße 29, 82194 Gröbenzell")})
    c = client(g)
    assert pi.find_place_id(R, c) == "A"
    assert c.calls["pro"] == 1


def test_festival_at_same_place_rejected_by_name():
    stadl = {**R, "name": "Stadl", "address": "Hauptstraße 5, 82194 Gröbenzell"}
    g = FakeGoogle(["F"], {"F": place(addr="Hauptstraße 7, 82194 Gröbenzell",
                                      name="Kunst im Stadl – Kulturfestival")})
    assert pi.find_place_id(stadl, client(g)) == ""


def test_second_hit_used_when_first_is_neighbour_shop():
    g = FakeGoogle(["X", "A"], {"X": place(types=("hair_care",)), "A": place()})
    assert pi.find_place_id(R, client(g)) == "A"


def test_due_rules():
    now = datetime.now(timezone.utc)
    iso = lambda d: (now - timedelta(days=d)).isoformat()
    assert pi.due({}, now)
    assert not pi.due({"google_place_id": "", "google_checked_at": iso(30)}, now)
    assert pi.due({"google_place_id": "", "google_checked_at": iso(100)}, now)
    assert not pi.due({"google_place_id": "A", "google_checked_at": iso(100)}, now)
    assert pi.due({"google_place_id": "A", "google_checked_at": iso(400)}, now)


class Store:
    def __init__(self, rows):
        self.rows, self.saved = rows, {}

    def restaurants_for_place_ids(self):
        return self.rows

    def save_place_id(self, rid, pid):
        self.saved[rid] = pid


def test_run_saves_and_stops_at_budget():
    rows = [{**R, "id": f"r{i}"} for i in range(10)]
    g = FakeGoogle(["A"], {"A": place()})
    st = Store(rows)
    stats = pi.run(st, "k", max_essentials=5, session=g)
    assert len(st.saved) == 4 and set(st.saved.values()) == {"A"}
    assert stats["offen"] == 6


def test_run_refreshes_old_id_for_free_and_skips_second_run_same_day():
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    st = Store([{**R, "google_place_id": "OLD", "google_checked_at": old}])
    g = FakeGoogle([], {"OLD": {"newId": "NEW"}})
    pi.run(st, "k", session=g)
    assert st.saved == {"osm-node-1": "NEW"}
    assert all(mask == "id" for kind, mask in g.calls)  # nur kostenlose Abrufe
    now = datetime.now(timezone.utc).isoformat()
    st2 = Store([{**R, "google_checked_at": now, "google_place_id": "A"}, {**R, "id": "neu"}])
    assert pi.run(st2, "k", session=g) == {"uebersprungen": True}


def test_refreshing_old_ids_counts_towards_budget():
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    rows = [{**R, "id": f"r{i}", "google_place_id": "A", "google_checked_at": old} for i in range(10)]
    st = Store(rows)
    stats = pi.run(st, "k", max_essentials=5, session=FakeGoogle([], {"A": place()}))
    assert len(st.saved) == 4 and stats["offen"] == 6


def test_quota_error_stops_run_without_marking():
    st = Store([{**R, "id": "r1"}, {**R, "id": "r2"}])
    stats = pi.run(st, "k", session=FakeGoogle([], {}, status=429))
    assert st.saved == {} and stats["offen"] == 2


def test_compare_prints_both(capsys):
    st = Store([{**R, "id": "r1"}])
    g = FakeGoogle(["A"], {"A": place()})
    res = pi.compare(st, "k", n=5, session=g)
    assert res == [{"id": "r1", "neu": "A", "app": "A"}]
    assert "1 von 1 gleich" in capsys.readouterr().err


def test_fallback_to_app_search_when_new_way_finds_nothing():
    far = place(lat=48.20)  # zu weit für den neuen Weg
    g = FakeGoogle(["A"], {"A": {**far, "displayName": {"text": "Ariana Pizza Haus"}}})
    assert pi.find_place_id(R, client(g)) == ""  # ohne Ersatz-Suche
    c = client(g, max_search_pro=1)
    assert pi.find_place_id(R, c) == "A" and c.calls["suche_pro"] == 1
    assert pi.find_place_id(R, c) == ""  # Grenze erreicht

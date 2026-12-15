from guenstig_crawler import uebersicht as ub

REGIONS = [{"name": "München", "lat": 48.1374, "lng": 11.5755, "radius_km": 17},
           {"name": "Ludwigshafen Nord", "lat": 49.5220, "lng": 8.3980, "radius_km": 3},
           {"name": "Ludwigshafen Süd", "lat": 49.4430, "lng": 8.4000, "radius_km": 3}]


def test_region_group_merges_parts():
    assert ub.region_group("Ludwigshafen Nord") == "Ludwigshafen"
    assert ub.region_group("Rhein-Pfalz-Kreis Mitte") == "Rhein-Pfalz-Kreis"
    assert ub.region_group("Landkreis Fürstenfeldbruck") == "Landkreis Fürstenfeldbruck"


def test_overview_counts():
    rs = [{"id": "osm-node-1", "lat": 48.14, "lng": 11.58, "website": "https://a.de", "checked_at": "x"},
          {"id": "osm-ovt-2", "lat": 48.15, "lng": 11.56, "website": "", "checked_at": None},
          {"id": "osm-node-3", "lat": 49.52, "lng": 8.40, "website": "https://c.de"},
          {"id": "osm-node-4", "lat": 49.44, "lng": 8.40, "website": "https://d.de"},
          {"id": "osm-node-5", "lat": 40.0, "lng": 0.0, "website": "https://e.de"}]
    ds = [{"restaurant_id": "osm-node-1", "name_en": "Pizza", "kind": "pizza"},
          {"restaurant_id": "osm-node-1", "name_en": None, "kind": None, "special": "Mittagsmenü"},
          {"restaurant_id": "osm-node-3", "name_en": "Soup", "kind": "suppe"}]
    ov = ub.build_overview(rs, ds, REGIONS)
    g = ov["gesamt"]
    assert (g["lokale"], g["mit_webseite"], g["mit_gerichten"], g["gerichte"]) == (5, 4, 2, 3)
    assert (g["englisch"], g["kategorie"], g["angebote"], g["overture"]) == (2, 2, 1, 1)
    m = ov["regionen"]["München"]
    assert (m["lokale"], m["mit_gerichten"], m["gerichte"]) == (2, 1, 2)
    lu = ov["regionen"]["Ludwigshafen"]
    assert (lu["lokale"], lu["mit_gerichten"], lu["gerichte"]) == (2, 1, 1)
    assert ov["regionen"]["außerhalb"]["lokale"] == 1
    assert sum(s["lokale"] for s in ov["regionen"].values()) == g["lokale"]


def test_print_and_estimate(capsys):
    ov = ub.build_overview([{"id": "a", "lat": 48.14, "lng": 11.58, "website": "x"}], [], REGIONS)
    ub.print_overview(ov, ub.estimate_mb(1_000_000, 1000), {"app_gebiete": 3})
    err = capsys.readouterr().err
    assert "GESAMT" in err and "von 500 MB" in err and "UEBERSICHT_JSON" in err
    assert round(ub.estimate_mb(1_000_000, 1000), 2) == 1.56


def test_freshness_counts_age_of_dishes():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 16, 12, tzinfo=timezone.utc).timestamp()
    rs = [
        {"id": "a", "website": "https://a.de", "checked_at": "2026-12-16T09:00:00+00:00"},  # frisch
        {"id": "b", "website": "https://b.de", "checked_at": "2026-12-15T00:00:00+00:00"},  # 1,5 Tage
        {"id": "c", "website": "https://c.de", "checked_at": "2026-12-11T00:00:00+00:00"},  # 5,5 Tage
        {"id": "d", "website": "https://d.de", "checked_at": None},
        {"id": "e", "website": "", "checked_at": None},  # ohne Webseite
        {"id": "f", "website": "https://f.de", "checked_at": "2026-12-01T00:00:00+00:00"},  # keine Gerichte
    ]
    ds = [{"restaurant_id": "a"}, {"restaurant_id": "b", "days": "Mo-Fr"},
          {"restaurant_id": "c"}, {"restaurant_id": "d"}, {"restaurant_id": "e"}]
    f = ub.freshness(rs, ds, now)
    assert f["mit_gerichten"] == 5
    assert (f["bis_1_tag"], f["bis_2_tage"], f["aelter_2_tage"]) == (1, 1, 2)
    assert f["aelter_4_tage"] == 1 and f["nie_geprueft"] == 1
    assert f["angebote_aelter_1_tag"] == 1
    assert f["ohne_webseite_oder_kette"] == 1

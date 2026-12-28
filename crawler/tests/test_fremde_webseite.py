"""Webadresse gehört nicht mehr dem Lokal (Et Dünyasi Berlin, 28.12.2026)."""
from guenstig_crawler.osm import element_to_restaurant, is_foreign_website

ET = "osm-node-4306025975"


def element(i, website):
    return {"type": "node", "id": i, "lat": 52.5, "lon": 13.3, "tags": {"name": "Et Dünyasi", "website": website}}


def test_fremde_adresse_wird_nicht_uebernommen():
    assert element_to_restaurant(element(4306025975, "https://ehli-kebap.de/"))["website"] == ""
    assert element_to_restaurant(element(1, "https://ehli-kebap.de/"))["website"] == "https://ehli-kebap.de/"


def test_neue_adresse_des_lokals_gilt_wieder():
    assert is_foreign_website(ET, "http://www.ehli-kebap.de")
    assert not is_foreign_website(ET, "https://et-duenyasi.de/") and not is_foreign_website(ET, "")

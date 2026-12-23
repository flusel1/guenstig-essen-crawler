import pytest

from guenstig_crawler import eiscafe, osm
from guenstig_crawler.eiscafe import is_ice_cafe
from guenstig_crawler.osm import EXTRA_WEBSITES, element_to_restaurant
from guenstig_crawler.overture import row_to_place


@pytest.mark.parametrize("name", [
    "Eiscafé Venezia", "Eiscafe Klatsch", "Eis-Café Philip Franck", "Das Eis-Cafe", "Eis Cafe Dolomiti",
    "EriDona Eiskaffee", "Ice Cafe Dolomiti", "Campo Eis", "Giovanni´s Eisdiele", "Gelatissimo",
    "Gelateria Piccolo Mondo", "Cremagelato", "EISPALAST GmbH & Co", "Der Eisladen Kaulsdorf",
    "Philip Franck - Eis-manufaktur Cafe", "P5 Eiscafe und Espresso Bar"])
def test_ice_cafes(name):
    assert is_ice_cafe(name)


@pytest.mark.parametrize("name", [
    "Reis 23 Restaurant", "Pho Reis", "Der Eiserne Gustav", "Fleischerei Domke", "Gleis 1", "Eisbach Stuben",
    "Zum Eisenhut", "Café Kreis", "Tricolore – Bistro und Eiscafé", "Little Italy - Eiscafé & Pizzeria",
    "Pastello Eiscafe und Ristaurantino", "Eiscafé Pinseria Massimo", "Café Venezia"])
def test_other_places_stay(name):
    assert not is_ice_cafe(name)


def test_cuisine():
    assert is_ice_cafe("Venezia", "ice_cream")
    assert is_ice_cafe("Venezia", "ice_cream; coffee_shop")
    assert is_ice_cafe("Eiscafé Venezia", "ice_cream;italian")
    assert not is_ice_cafe("Venezia", "ice_cream;italian")
    assert not is_ice_cafe("Eiscafé Venezia", "ice_cream;pizza")
    assert not is_ice_cafe("Venezia", "coffee_shop")


def test_website_shows_real_kitchen():
    assert not is_ice_cafe("Familato Gelato Naturale", website="https://www.trattoria-familato.berlin/")
    assert is_ice_cafe("Eiscafé Eliza", website="https://eiscafe-eliza.de/")


def test_website_shows_ice_cafe():
    assert is_ice_cafe("Böer Thorsten", website="http://www.eiscafe-sardegna.de")
    assert is_ice_cafe("Eislust Kassel") and is_ice_cafe("Eisquartier")
    assert not is_ice_cafe("Wirt", website="https://www.reiscafe.de/")
    assert not is_ice_cafe("Wirt", website="https://wirt.de/eiscafe-nebenan")
    assert not is_ice_cafe("Pizzeria Roma", website="https://eiscafe-roma.de")


def test_both_sources_skip_ice_cafes():
    def el(**tags):
        return {"type": "node", "id": 1, "lat": 51.3, "lon": 9.4, "tags": {"amenity": "cafe", **tags}}
    assert element_to_restaurant(el(name="Eiscafé Venezia")) is None
    assert element_to_restaurant(el(name="Venezia", cuisine="ice_cream")) is None
    assert element_to_restaurant(el(name="Café Rosa"))

    def row(name):
        return {"id": "1", "names": {"primary": name}, "basic_category": "cafe",
                "bbox": {"xmin": 9.4, "xmax": 9.4, "ymin": 51.3, "ymax": 51.3}}
    assert row_to_place(row("Eiscafé Venezia")) is None
    assert row_to_place(row("Café Rosa"))


def test_no_ice_cafe_in_nachtrag():
    assert [e["name"] for e in EXTRA_WEBSITES.values() if is_ice_cafe(e["name"])] == []


def test_clean_up_only_deletes_on_request(monkeypatch):
    class Store:
        deleted = None

        def regions(self): return []
        def all_names(self):
            return [{"id": "a", "name": "Eiscafé Roma"}, {"id": "b", "name": "Roma"}, {"id": "d", "name": "Menke"}, {"id": "c", "name": "Wirt"}]
        def dish_prices(self, ids): return {"a": [7.5], "d": [9.5]}
        def delete_restaurants(self, ids): self.deleted = ids

    monkeypatch.setattr(osm, "fetch_ice_cuisine_ids", lambda regions: {"b", "d"})
    st = Store()
    assert [r["id"] for r in eiscafe.clean_up(st)] == ["a", "b"] and st.deleted is None
    eiscafe.clean_up(st, delete=True)
    assert st.deleted == ["a", "b"]

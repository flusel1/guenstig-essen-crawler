import pytest

from guenstig_crawler import __main__ as main_mod


@pytest.fixture(autouse=True)
def kein_webseiten_nachtrag(monkeypatch):
    """Die echte webseiten_nachtrag.json soll Tests des normalen Laufs nicht stören."""
    monkeypatch.setattr(main_mod, "EXTRA_WEBSITES", {})

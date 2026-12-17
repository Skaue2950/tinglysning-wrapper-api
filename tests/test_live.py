"""Live checks against tinglysning.dk. Off unless TINGLYSNING_LIVE=1."""

import os

import pytest
from fastapi.testclient import TestClient

from app.main import create_app

pytestmark = pytest.mark.skipif(os.environ.get("TINGLYSNING_LIVE") != "1", reason="set TINGLYSNING_LIVE=1")


def test_live_pennehavevej_lookup():
    with TestClient(create_app()) as client:
        response = client.get("/api/lookup", params={"q": "Østre Pennehavevej 21, 2960 Rungsted Kyst"})
    assert response.status_code == 200, response.text
    body = response.json()
    prop = body["property"]
    assert "Pennehavevej 21" in prop["address"]
    assert "2960" in prop["address"]
    assert prop["uuid"]
    assert prop["property_type"]
    assert prop["cadastral_units"]
    assert prop["owners"]
    assert prop["mortgages"]
    assert prop["easements"]
    assert prop["valuation"]["property_value"]["amount"]
    assert prop["valuation"]["land_value"]["amount"]
    assert prop["valuation"]["valuation_date"]
    assert prop["bfe_nummer"] is None


def test_live_andelsbolig_lookup():
    with TestClient(create_app()) as client:
        response = client.get("/api/andel/lookup", params={"q": "Vesterbrogade 50, 1. tv, 1620 København V"})
    assert response.status_code == 200, response.text
    share = response.json()["share"]
    assert "Vesterbrogade 50" in share["address"]
    assert share["uuid"]
    assert isinstance(share["mortgages"], list)

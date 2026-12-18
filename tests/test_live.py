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


def test_live_pennehavevej_sales():
    with TestClient(create_app()) as client:
        response = client.get("/api/sales", params={"q": "Østre Pennehavevej 21, 2960 Rungsted Kyst"})
        raw = client.get(
            "/api/sales",
            params={"q": "Østre Pennehavevej 21, 2960 Rungsted Kyst", "raw": "true"},
        )
        street = client.get("/api/sales", params={"q": "Østre Pennehavevej, 2960 Rungsted Kyst"})
        missing = client.get("/api/sales", params={"q": "Findesikkevej 1, 9999 Ukendtby"})
    assert response.status_code == 200, response.text
    body = response.json()
    address = body["address"]
    assert "Pennehavevej 21" in address["address"]
    assert address["postal_code"] == "2960"
    assert "Rungsted" in address["city"]
    assert address["municipality"]
    assert address["property_type"]
    assert address["living_area_m2"]
    assert address["address_id"]
    assert address["url"].startswith("https://www.boligsiden.dk/adresse/")
    assert isinstance(body["sales"], list)
    dates = [sale["date"] for sale in body["sales"]]
    assert dates == sorted(dates, reverse=True)
    for sale in body["sales"]:
        assert isinstance(sale["price_dkk"], int)
        assert "price_per_sqm" in sale
        assert "sale_type" in sale
    if body["sales"]:
        assert body["latest_sale"]["date"] == body["sales"][0]["date"]
        assert body["latest_sale"]["price_dkk"] == body["sales"][0]["price_dkk"]
    else:
        assert body["latest_sale"] is None
    listing = body["active_listing"]
    assert isinstance(listing["is_for_sale"], bool)
    if listing["is_for_sale"]:
        assert isinstance(listing["price_dkk"], int)
        assert listing["url"].startswith("https://www.boligsiden.dk/")
    else:
        assert listing == {"is_for_sale": False}
    assert "raw" not in body
    assert raw.status_code == 200, raw.text
    assert raw.json()["raw"]["addressID"] == address["address_id"]
    assert street.status_code == 409, street.text
    assert street.json()["code"] == "ambiguous_address"
    assert len(street.json()["candidates"]) > 1
    assert missing.status_code == 404, missing.text


def test_live_andelsbolig_lookup():
    with TestClient(create_app()) as client:
        response = client.get("/api/andel/lookup", params={"q": "Vesterbrogade 50, 1. tv, 1620 København V"})
    assert response.status_code == 200, response.text
    share = response.json()["share"]
    assert "Vesterbrogade 50" in share["address"]
    assert share["uuid"]
    assert isinstance(share["mortgages"], list)

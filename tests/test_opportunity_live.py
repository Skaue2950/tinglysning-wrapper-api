"""Live checks. Off unless OPPORTUNITY_LIVE=1.

The Hørsholm window below was read from Plandata on 18 December 2026 from
another network path. This process may be unable to complete TLS to
geoserver.plandata.dk; a failure here is a failed live check, not a skipped one.
"""

import os

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app

pytestmark = pytest.mark.skipif(os.environ.get("OPPORTUNITY_LIVE") != "1", reason="set OPPORTUNITY_LIVE=1")


def test_live_plandata_window_around_hoersholm():
    with TestClient(create_app()) as client:
        response = client.get(
            "/api/opportunities/search",
            params={"west": 12.52, "south": 55.88, "east": 12.54, "north": 55.90, "opportunity": "building_rights", "limit": 5},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result_level"] in {"plan_area", "property"}
    assert body["plan_areas"]
    names = [area["name"]["value"] for area in body["plan_areas"] if area["kind"] == "municipal_frame"]
    assert "Område ved Ulvemosen" in names or "Piet Heins Vej" in names
    for area in body["plan_areas"]:
        if area["kind"] == "municipal_frame" and area["building_percentage"]["value"] is not None:
            assert area["building_percentage"]["source"].startswith("Plandata")
            assert area["building_percentage"]["retrieved_at"]
            assert area["building_percentage"]["confidence"] == "reported"
    matrikel = next(item for item in body["sources"] if item["id"] == "datafordeler_matrikel")
    if not os.environ.get("DATAFORDELER_API_KEY"):
        assert matrikel["status"] == "credentials_required"
        assert body["properties"] == []


def test_live_datafordeler_and_bifrost_reject_missing_credentials():
    with httpx.Client(timeout=20) as client:
        matrikel = client.get(
            "https://wfs.datafordeler.dk/MAT/MAT_WFS/1.0.0/WFS",
            params={"service": "WFS", "version": "2.0.0", "request": "GetCapabilities"},
        )
        bifrost = client.post("https://bifrost.dataforsyningen.dk/search", json={"input": "1", "target": "ejendom"})
    assert matrikel.status_code == 401
    assert bifrost.status_code == 401
    assert "missing bearer credential" in bifrost.text

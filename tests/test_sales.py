import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.boligsiden import ACCEPT, BoligsidenClient
from app.errors import NotFoundError, UpstreamError, UpstreamTimeout
from app.main import create_app
from app.sales import normalize_sales, parse_address_query

FIXTURES = Path(__file__).parent / "fixtures"
ADDRESS = json.loads((FIXTURES / "boligsiden_address.json").read_text())
SEARCH = json.loads((FIXTURES / "boligsiden_search.json").read_text())
ADDRESS_ID = ADDRESS["addressID"]
HOUSE_21 = "0a3f50aa-2a85-32b8-e044-0003ba298018"


class FakeSales:
    base_url = "https://api.boligsiden.dk"

    def __init__(self):
        self.search_payload = SEARCH
        self.details = {
            ADDRESS_ID: ADDRESS,
            HOUSE_21: {
                "addressID": HOUSE_21,
                "addressType": "villa",
                "cityName": "Rungsted Kyst",
                "houseNumber": "21",
                "isOnMarket": False,
                "livingArea": 171,
                "municipality": {"name": "Hørsholm"},
                "roadName": "Østre Pennehavevej",
                "slug": "oestre-pennehavevej-21-2960-rungsted-kyst",
                "zipCode": 2960,
            },
        }
        self.calls = []
        self.fail: Exception | None = None

    def close(self):
        return None

    def search_addresses(self, **params):
        self.calls.append(("search", params))
        if self.fail and params.get("page", 1) == 1:
            raise self.fail
        if params.get("page", 1) != 1:
            return {"addresses": [], "totalHits": self.search_payload.get("totalHits", 0)}
        return self.search_payload

    def get_address(self, address_id: str):
        self.calls.append(("address", address_id))
        if self.fail:
            raise self.fail
        detail = self.details.get(address_id)
        if detail is None:
            raise NotFoundError("Address was not found")
        return detail


class FakeRegisters:
    base_url = "https://www.tinglysning.dk"

    def close(self):
        return None


def _client(sales: FakeSales) -> TestClient:
    return TestClient(create_app(FakeRegisters(), sales))


def test_parse_address_query():
    full = parse_address_query("Østre Pennehavevej 21, 2960 Rungsted Kyst")
    assert full.street == "Østre Pennehavevej"
    assert full.house == "21"
    assert full.postal_code == "2960"
    assert full.city == "Rungsted Kyst"
    assert full.floor is None

    letter = parse_address_query("Østre Pennehavevej 20B, 2960 Rungsted Kyst")
    assert letter.house == "20B"
    assert letter.postal_code == "2960"

    unit = parse_address_query("Vesterbrogade 50, 1. tv, 1620 København V")
    assert unit.street == "Vesterbrogade"
    assert unit.house == "50"
    assert unit.floor == "1"
    assert unit.door == "tv"
    assert unit.postal_code == "1620"
    assert unit.city == "København V"

    ground = parse_address_query("Østre Pennehavevej 8, st. th, 2960 Rungsted Kyst")
    assert ground.house == "8"
    assert ground.floor == "0"
    assert ground.door == "th"

    spaced = parse_address_query("Vesterbrogade 50 1. tv 1620 København V")
    assert spaced.street == "Vesterbrogade"
    assert spaced.house == "50"
    assert spaced.floor == "1"
    assert spaced.door == "tv"
    assert spaced.postal_code == "1620"

    street = parse_address_query("Østre Pennehavevej, 2960 Rungsted Kyst")
    assert street.street == "Østre Pennehavevej"
    assert street.house is None
    assert street.postal_code == "2960"


def test_normalize_sales_sorts_and_fills_price_per_sqm():
    sales = normalize_sales(ADDRESS["registrations"])
    assert [sale.date for sale in sales] == ["2023-11-27", "2016-12-24", "1992-09-20"]
    assert sales[0].sale_type == "family"
    assert sales[0].price_dkk == 1636250
    assert sales[0].price_per_sqm == round(1636250 / 223, 2)
    assert sales[1].price_per_sqm == 27122
    assert sales[1].sale_type == "normal"
    assert sales[2].price_per_sqm is None
    assert normalize_sales(None) == []


def test_sales_route_returns_normalized_history_and_listing():
    sales = FakeSales()
    with _client(sales) as client:
        response = client.get("/api/sales", params={"q": "Østre Pennehavevej 27, 2960 Rungsted Kyst"})
        plain = client.get("/api/sales", params={"q": "oestre pennehavevej 21, 2960"})
        raw = client.get(
            "/api/sales",
            params={"q": "Østre Pennehavevej 27, 2960 Rungsted Kyst", "raw": "true"},
        )
        by_id = client.get("/api/sales", params={"q": ADDRESS_ID})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["address"]["address"] == "Østre Pennehavevej 27, 2960 Rungsted Kyst"
    assert body["address"]["postal_code"] == "2960"
    assert body["address"]["city"] == "Rungsted Kyst"
    assert body["address"]["municipality"] == "Hørsholm"
    assert body["address"]["property_type"] == "villa"
    assert body["address"]["living_area_m2"] == 250
    assert body["address"]["address_id"] == ADDRESS_ID
    assert body["address"]["case_id"] == "033ee639-1095-4691-b627-b55074d24885"
    assert body["address"]["url"] == "https://www.boligsiden.dk/adresse/oestre-pennehavevej-27-2960-rungsted-kyst"
    assert [sale["date"] for sale in body["sales"]] == ["2023-11-27", "2016-12-24", "1992-09-20"]
    assert body["latest_sale"]["price_dkk"] == 1636250
    assert body["latest_sale"]["sale_type"] == "family"
    assert body["active_listing"] == {
        "is_for_sale": True,
        "price_dkk": 12995000,
        "days_on_market": 93,
        "url": body["address"]["url"],
    }
    assert "raw" not in body
    assert sales.calls[0][0] == "search"
    assert sales.calls[0][1]["roads"] == "Østre Pennehavevej"
    assert sales.calls[0][1]["zip_code"] == "2960"
    assert sales.calls[0][1]["city"] is None

    quiet = plain.json()
    assert plain.status_code == 200
    assert quiet["sales"] == []
    assert quiet["latest_sale"] is None
    assert quiet["active_listing"] == {"is_for_sale": False}
    assert quiet["address"]["living_area_m2"] == 171
    assert "case_id" not in quiet["address"]

    assert raw.status_code == 200
    assert raw.json()["raw"]["addressID"] == ADDRESS_ID
    assert raw.json()["raw"]["registrations"][1]["type"] == "family"

    assert by_id.status_code == 200
    assert by_id.json()["address"]["address_id"] == ADDRESS_ID
    assert by_id.json()["sales"]


def test_sales_route_treats_null_address_list_as_no_match():
    sales = FakeSales()
    sales.search_payload = {"addresses": None, "totalHits": 0}
    with _client(sales) as client:
        response = client.get("/api/sales", params={"q": "Findesikkevej 1, 9999 Ukendt"})
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_sales_route_404_and_409():
    sales = FakeSales()
    with _client(sales) as client:
        missing = client.get("/api/sales", params={"q": "Findesikkevej 1, 9999 Ukendt"})
        street = client.get("/api/sales", params={"q": "Østre Pennehavevej, 2960 Rungsted Kyst"})
        floors = client.get("/api/sales", params={"q": "Østre Pennehavevej 8, 2960"})
        empty = client.get("/api/sales", params={"q": ""})

    assert missing.status_code == 404
    assert missing.json()["code"] == "not_found"
    assert all(name != "address" for name, _ in sales.calls)

    assert street.status_code == 409
    assert street.json()["code"] == "ambiguous_address"
    assert len(street.json()["candidates"]) == 6
    assert floors.status_code == 409
    assert {item["address_id"] for item in floors.json()["candidates"]} == {
        "0a3f50aa-2a75-32b8-e044-0003ba298018",
        "0a3f50aa-2a76-32b8-e044-0003ba298018",
    }
    assert empty.status_code == 422


def test_sales_route_upstream_errors():
    sales = FakeSales()
    sales.fail = UpstreamError("api.boligsiden.dk returned HTTP 503")
    with _client(sales) as client:
        failed = client.get("/api/sales", params={"q": "Østre Pennehavevej 27, 2960"})
    assert failed.status_code == 502
    assert failed.json()["code"] == "upstream_error"

    sales.fail = UpstreamTimeout("Timed out calling api.boligsiden.dk")
    with _client(sales) as client:
        timed_out = client.get("/api/sales", params={"q": "Østre Pennehavevej 27, 2960"})
    assert timed_out.status_code == 504
    assert timed_out.json()["code"] == "upstream_timeout"


def test_sales_route_pages_until_the_house_is_found_and_caches():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if request.url.path.startswith("/addresses/"):
            assert request.url.path.endswith(ADDRESS_ID)
            return httpx.Response(200, json=ADDRESS)
        assert request.url.params["roads"] == "Østre Pennehavevej"
        assert request.url.params["zipCodes"] == "2960"
        assert request.url.params["sortBy"] == "address"
        assert request.headers["accept"] == ACCEPT
        assert request.headers["origin"] == "https://www.boligsiden.dk"
        page = request.url.params["page"]
        if page == "1":
            return httpx.Response(
                200,
                json={
                    "totalHits": 2,
                    "addresses": [
                        {
                            "addressID": "other",
                            "roadName": "Østre Pennehavevej",
                            "houseNumber": "1",
                            "zipCode": 2960,
                            "cityName": "Rungsted Kyst",
                        }
                    ],
                },
            )
        assert page == "2"
        return httpx.Response(200, json={"totalHits": 2, "addresses": SEARCH["addresses"][:1]})

    client = BoligsidenClient(http=httpx.Client(transport=httpx.MockTransport(handler)), cache_ttl=60)
    try:
        with TestClient(create_app(FakeRegisters(), client)) as api:
            first = api.get("/api/sales", params={"q": "Østre Pennehavevej 27, 2960 Rungsted Kyst"})
            second = api.get("/api/sales", params={"q": "Østre Pennehavevej 27, 2960 Rungsted Kyst"})
    finally:
        client.close()

    assert first.status_code == 200, first.text
    assert second.json()["latest_sale"]["date"] == "2023-11-27"
    assert calls["n"] == 3


def test_boligsiden_client_maps_upstream_failures():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("missing"):
            return httpx.Response(404, json={"message": "Not Found"})
        if request.url.path.endswith("down"):
            return httpx.Response(503, json={"message": "unavailable"})
        if request.url.path.endswith("slow"):
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(403, text="<!DOCTYPE html>Just a moment")

    client = BoligsidenClient(http=httpx.Client(transport=httpx.MockTransport(handler)), cache_ttl=0)
    try:
        try:
            client.get_address("missing")
            raise AssertionError("expected NotFoundError")
        except NotFoundError as exc:
            assert exc.status_code == 404
            assert exc.message == "Not Found"
        try:
            client.get_address("down")
            raise AssertionError("expected UpstreamError")
        except UpstreamError as exc:
            assert exc.status_code == 502
            assert "unavailable" in exc.message
        try:
            client.get_address("slow")
            raise AssertionError("expected UpstreamTimeout")
        except UpstreamTimeout as exc:
            assert exc.status_code == 504
        try:
            client.search_addresses(roads="Testvej")
            raise AssertionError("expected UpstreamError")
        except UpstreamError as exc:
            assert exc.status_code == 502
            assert "403" in exc.message
    finally:
        client.close()


def test_openapi_lists_sales():
    with TestClient(create_app(FakeRegisters(), FakeSales())) as client:
        schema = client.get("/openapi.json").json()
    assert "/api/sales" in schema["paths"]

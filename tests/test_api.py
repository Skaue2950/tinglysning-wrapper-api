import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.errors import NotFoundError, RateLimitError, UpstreamError
from app.main import create_app

FIXTURES = Path(__file__).parent / "fixtures"
TINGBOG = json.loads((FIXTURES / "tingbog.json").read_text())
ANDELSBOG = json.loads((FIXTURES / "andelsbog.json").read_text())
PROPERTY_UUID = TINGBOG["uuid"]
SHARE_UUID = ANDELSBOG["uuid"]


class FakeRegisters:
    base_url = "https://www.tinglysning.dk"

    def __init__(self):
        self.addresses = []
        self.ejendom_hits = {"statuskode": 0, "items": []}
        self.andel_hits = {"statuskode": 0, "items": []}
        self.books = {PROPERTY_UUID: TINGBOG}
        self.shares = {SHARE_UUID: ANDELSBOG}
        self.calls = []
        self.fail: Exception | None = None

    def close(self):
        return None

    def autocomplete(self, query: str):
        self.calls.append(("autocomplete", query))
        return {"addresses": self.addresses}

    def search_ejendom(self, **params):
        self.calls.append(("ejendom", params))
        if self.fail:
            raise self.fail
        return self.ejendom_hits

    def get_tingbog(self, uuid: str):
        self.calls.append(("tingbog", uuid))
        if self.fail:
            raise self.fail
        book = self.books.get(uuid)
        if book is None:
            raise NotFoundError("Ejendommen kunne ikke findes.")
        return book

    def search_andel(self, **params):
        self.calls.append(("andel", params))
        if self.fail:
            raise self.fail
        return self.andel_hits

    def get_andelsbog(self, uuid: str):
        self.calls.append(("andelsbog", uuid))
        book = self.shares.get(uuid)
        if book is None:
            raise NotFoundError("Andelen kunne ikke findes.")
        return book


def _address(text, house, floor=None, door=None, postal="2960", street="Østre Pennehavevej", city="Rungsted Kyst"):
    adresse = {"vejnavn": street, "husnummer": house, "postnummer": postal, "postdistrikt": city}
    if floor:
        adresse["etage"] = floor
    if door:
        adresse["doer"] = door
    return {"tekst": text, "adresse": adresse}


def _client(registers: FakeRegisters) -> TestClient:
    return TestClient(create_app(registers))


def test_health_and_root():
    registers = FakeRegisters()
    with _client(registers) as client:
        health = client.get("/health")
        root = client.get("/")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "upstream": "https://www.tinglysning.dk"}
    assert root.status_code == 200
    assert root.headers["content-type"].startswith("text/html")
    assert 'href="/docs"' in root.text


def test_search_and_lookup_unique_address():
    registers = FakeRegisters()
    registers.addresses = [_address("Østre Pennehavevej 21, 2960 Rungsted Kyst", "21")]
    registers.ejendom_hits = {
        "statuskode": 0,
        "items": [{"uuid": PROPERTY_UUID, "adresse": "Østre Pennehavevej 21, 2960 Rungsted Kyst", "bog": "Tingbog"}],
    }
    with _client(registers) as client:
        search = client.get("/api/search", params={"q": "Østre Pennehavevej 21, 2960 Rungsted Kyst"})
        lookup = client.get("/api/lookup", params={"q": "Østre Pennehavevej 21"})
        raw = client.get(f"/api/property/{PROPERTY_UUID}", params={"raw": "true"})
        plain = client.get(f"/api/property/{PROPERTY_UUID}")

    assert search.status_code == 200
    body = search.json()
    assert body["ambiguous"] is False
    assert body["results"][0]["uuid"] == PROPERTY_UUID
    assert body["results"][0]["register"] == "tingbog"

    looked = lookup.json()
    assert lookup.status_code == 200
    assert looked["match_type"] == "unique"
    assert looked["property"]["property_type"] == "Parcel"
    assert looked["property"]["bfe_nummer"] is None
    assert "raw" not in looked["property"]

    assert raw.status_code == 200
    assert raw.json()["raw"]["uuid"] == PROPERTY_UUID
    assert "raw" not in plain.json()
    assert plain.json()["valuation"]["valuation_date"] == "2020-01-01"


def test_unknown_address_and_property_are_404():
    registers = FakeRegisters()
    with _client(registers) as client:
        missing_address = client.get("/api/search", params={"q": "Findesikkevej 1, 9999"})
        missing_property = client.get("/api/property/00000000-0000-0000-0000-000000000000")
        bad_uuid = client.get("/api/property/not-a-uuid")
    assert missing_address.status_code == 404
    assert missing_address.json()["code"] == "not_found"
    assert missing_property.status_code == 404
    assert bad_uuid.status_code == 422


def test_ambiguous_search_does_not_call_the_register():
    registers = FakeRegisters()
    registers.addresses = [
        _address("Østre Pennehavevej 1A, 2960 Rungsted Kyst", "1A"),
        _address("Østre Pennehavevej 1B, 2960 Rungsted Kyst", "1B"),
    ]
    with _client(registers) as client:
        response = client.get("/api/search", params={"q": "Østre Pennehavevej 1"})
    assert response.status_code == 200
    body = response.json()
    assert body["ambiguous"] is True
    assert body["results"] == []
    assert [item["house_number"] for item in body["candidates"]] == ["1A", "1B"]
    assert all(name != "ejendom" for name, _ in registers.calls)


def test_street_search_and_lookup_conflict():
    registers = FakeRegisters()
    registers.addresses = [
        _address("Østre Pennehavevej 13, 2960 Rungsted Kyst", "13"),
        _address("Østre Pennehavevej 14, 2960 Rungsted Kyst", "14"),
    ]
    registers.ejendom_hits = {
        "statuskode": 0,
        "items": [
            {"uuid": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "adresse": "Østre Pennehavevej 13", "bog": "Tingbog"},
            {"uuid": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "adresse": "Østre Pennehavevej 14", "bog": "Tingbog"},
        ],
    }
    with _client(registers) as client:
        search = client.get("/api/search", params={"q": "Østre Pennehavevej"})
        lookup = client.get("/api/lookup", params={"q": "Østre Pennehavevej"})
    assert search.status_code == 200
    assert search.json()["resolved_address"] == "Østre Pennehavevej, 2960"
    assert len(search.json()["results"]) == 2
    assert registers.calls[-2] == ("ejendom", {"postnummer": "2960", "vejnavn": "Østre Pennehavevej"})
    assert lookup.status_code == 409
    assert lookup.json()["code"] == "ambiguous_address"
    assert len(lookup.json()["candidates"]) == 2


def test_lookup_by_uuid_and_best_address_match():
    registers = FakeRegisters()
    registers.addresses = [
        _address("Østre Pennehavevej 1A, 2960 Rungsted Kyst", "1A"),
        _address("Østre Pennehavevej 1B, 2960 Rungsted Kyst", "1B"),
    ]
    registers.books["cccccccc-cccc-cccc-cccc-cccccccccccc"] = {
        **TINGBOG,
        "uuid": "cccccccc-cccc-cccc-cccc-cccccccccccc",
        "adresse": "Østre Pennehavevej 1A, 2960 Rungsted Kyst",
    }
    registers.ejendom_hits = {
        "statuskode": 0,
        "items": [
            {"uuid": "cccccccc-cccc-cccc-cccc-cccccccccccc", "adresse": "Østre Pennehavevej 1A", "bog": "Tingbog"}
        ],
    }
    with _client(registers) as client:
        by_uuid = client.get("/api/lookup", params={"q": PROPERTY_UUID})
        best = client.get("/api/lookup", params={"q": "Østre Pennehavevej 1"})
    assert by_uuid.status_code == 200
    assert by_uuid.json()["match_type"] == "uuid"
    assert best.status_code == 200
    assert best.json()["match_type"] == "best"
    assert best.json()["matched_address"].startswith("Østre Pennehavevej 1A")
    assert best.json()["alternatives"][0]["house_number"] == "1B"


def test_andel_search_and_detail():
    registers = FakeRegisters()
    registers.addresses = [
        _address(
            "Vesterbrogade 50, 1. tv, 1620 København V",
            "50",
            floor="1",
            door="tv",
            postal="1620",
            street="Vesterbrogade",
            city="København V",
        )
    ]
    registers.andel_hits = {
        "statuskode": 0,
        "items": [{"uuid": SHARE_UUID, "adresse": "Vesterbrogade 50, 1. TV, 1620 København V", "bog": "Andelsboligbog"}],
    }
    with _client(registers) as client:
        search = client.get("/api/andel/search", params={"q": "Vesterbrogade 50, 1. tv, 1620 København V"})
        detail = client.get(f"/api/andel/{SHARE_UUID}")
        lookup = client.get("/api/andel/lookup", params={"q": "Vesterbrogade 50, 1. tv, 1620"})
    assert search.status_code == 200
    assert search.json()["results"][0]["register"] == "andelsboligbog"
    assert detail.status_code == 200
    assert detail.json()["municipality_code"] == "0101"
    assert detail.json()["mortgages"][0]["principal"]["amount"] == 5218000
    assert lookup.status_code == 200
    assert lookup.json()["share"]["uuid"] == SHARE_UUID
    andel_call = next(params for name, params in registers.calls if name == "andel")
    assert andel_call["etage"] == "1"
    assert andel_call["sidedoer"] == "tv"


def test_upstream_errors_become_429_and_502():
    registers = FakeRegisters()
    registers.addresses = [_address("Østre Pennehavevej 21, 2960 Rungsted Kyst", "21")]
    registers.fail = RateLimitError("Begrænsning nået")
    with _client(registers) as client:
        limited = client.get("/api/search", params={"q": "Østre Pennehavevej 21"})
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"

    registers.fail = UpstreamError("tinglysning.dk returned HTTP 503")
    with _client(registers) as client:
        failed = client.get("/api/search", params={"q": "Østre Pennehavevej 21"})
    assert failed.status_code == 502
    assert failed.json()["code"] == "upstream_error"


def test_openapi_lists_the_public_routes():
    with _client(FakeRegisters()) as client:
        schema = client.get("/openapi.json").json()
    paths = set(schema["paths"])
    assert "/" not in paths
    assert "/api/search" in paths
    assert "/api/property/{property_uuid}" in paths
    assert "/api/lookup" in paths
    assert "/api/andel/search" in paths
    assert "/api/andel/lookup" in paths
    assert "/api/andel/{share_uuid}" in paths
    assert "/api/sales" in paths


def test_root_serves_the_danish_ui_without_breaking_the_api():
    registers = FakeRegisters()
    registers.addresses = [_address("Østre Pennehavevej 21, 2960 Rungsted Kyst", "21")]
    registers.ejendom_hits = {
        "statuskode": 0,
        "items": [{"uuid": PROPERTY_UUID, "adresse": "Østre Pennehavevej 21, 2960 Rungsted Kyst", "bog": "Tingbog"}],
    }
    with _client(registers) as client:
        page = client.get("/")
        css = client.get("/static/app.css")
        script = client.get("/static/app.js?v=1")
        missing = client.get("/static/does-not-exist.css")
        health = client.get("/health")
        docs = client.get("/docs")
        schema = client.get("/openapi.json")
        search = client.get("/api/search", params={"q": "Østre Pennehavevej 21, 2960 Rungsted Kyst"})
        lookup = client.get("/api/lookup", params={"q": "Østre Pennehavevej 21, 2960 Rungsted Kyst"})

    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    html = page.text
    assert 'lang="da"' in html
    assert "Tingbog (Ejendom)" in html
    assert "Andelsboligbog" in html
    assert "Østre Pennehavevej 21, 2960 Rungsted Kyst" in html
    assert "Vesterbrogade 50, 1. tv, 1620 København V" in html
    assert "Inkludér rå svar (?raw=true)" in html
    assert 'href="/docs"' in html
    assert "/static/app.css" in html
    assert "/static/app.js" in html

    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "@media" in css.text

    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    source = script.text
    assert "outcome.status === 409" in source
    assert '"/api/search"' in source
    assert '"/api/andel/search"' in source
    assert "/api/property/${uuid}" in source
    assert "/api/andel/${uuid}" in source

    assert missing.status_code == 404
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "upstream": "https://www.tinglysning.dk"}
    assert docs.status_code == 200
    assert "text/html" in docs.headers["content-type"]

    paths = set(schema.json()["paths"])
    assert "/" not in paths
    assert "/api/lookup" in paths
    assert "/api/andel/lookup" in paths
    assert "/api/sales" in paths
    assert search.status_code == 200
    assert search.headers["content-type"].startswith("application/json")
    assert search.json()["results"][0]["uuid"] == PROPERTY_UUID
    assert lookup.status_code == 200
    assert lookup.json()["property"]["uuid"] == PROPERTY_UUID


def test_vercel_config_ships_the_test_page_with_the_api():
    config = json.loads((Path(__file__).parents[1] / "vercel.json").read_text())
    function = config["functions"]["app/main.py"]
    assert function["maxDuration"] == 120
    assert "app/static" in function["includeFiles"]

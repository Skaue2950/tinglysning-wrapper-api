"""Deal-radar tests. Upstream registers are fakes. No demonstration parcels are served as live data."""

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.radar.geoaddr import GeoAddressClient

from app.cache import TTLCache
from app.errors import NotFoundError
from app.main import create_app
from app.models import LookupResponse, PropertyRecord
from app.opportunity.models import (
    CadastralParcel,
    Estimate,
    OpportunitySearchResponse,
    PropertyOpportunity,
    SourceStatus,
    SourcedValue,
)
from app.radar.area import AreaResolver
from app.radar.geoaddr import AddressHit, GeoHit
from app.radar.scoring import ScoreInputs, matches_strategy, score_deal
from app.radar.service import RadarService
from app.sales import SalesService
from tests.test_api import FakeRegisters

WHEN = "2026-12-19T09:00:00Z"
WINDOW = {"west": 12.50, "south": 55.80, "east": 12.51, "north": 55.81}


def _sv(value, source="test", unit=None, missing=False, reason=None):
    return SourcedValue(
        value=None if missing else value,
        unit=unit,
        source=source,
        retrieved_at=WHEN,
        confidence="missing" if missing else "reported",
        missing=missing,
        missing_reason=reason,
    )


def _estimate(potential, residual=None, theoretical=None, plots=None, reason="missing"):
    results = {}
    if residual is not None:
        results["residual_floor_m2"] = _sv(residual, unit="m2")
    else:
        results["residual_floor_m2"] = _sv(None, unit="m2", missing=True, reason=reason)
    if theoretical is not None:
        results["theoretical_max_floor_m2"] = _sv(theoretical, unit="m2")
    if plots is not None:
        results["plots_at_published_minimum"] = _sv(plots)
    return Estimate(
        method="test",
        potential=potential,
        confidence="low" if potential is not None else "missing",
        uncertainty=reason,
        inputs={},
        results=results,
    )


def _property(*, rights=True, split=False, residual=200, floor=200, matrikel="10a"):
    return PropertyOpportunity(
        id=f"matrikel:200:{matrikel}",
        bfe_nummer=_sv(None, missing=True, reason="no BFE"),
        plot_area_m2=_sv(1000, unit="m2"),
        existing_floor_area_m2=_sv(floor, unit="m2") if floor is not None else _sv(None, unit="m2", missing=True, reason="BBR was not queried because DATAFORDELER_API_KEY is not set."),
        cadastral_parcels=[
            CadastralParcel(
                matrikelnummer=_sv(matrikel),
                ejerlav_code=_sv("200"),
                ejerlav_name=_sv("Test By"),
                registered_area_m2=_sv(1000, unit="m2"),
                bfe_nummer=_sv(None, missing=True, reason="no BFE"),
                faelleslod=_sv(False),
            )
        ],
        zone=_sv({"code": 1, "label": "Byzone"}),
        centroid=[12.505, 55.805],
        building_rights=_estimate(rights, residual=residual if rights is not None else None, theoretical=400 if rights is not None else None, reason="bebygpct is null."),
        subdivision=_estimate(split, plots=2.5 if split is not None else None, reason="minuds is null."),
    )


class FakeOpportunity:
    def __init__(self, properties, *, configured=True, plan_areas=None, error=None):
        self.properties = properties
        self.configured = configured
        self.plan_areas = plan_areas or []
        self.error = error
        self.cadastre = type("Cadastre", (), {"configured": configured})()
        self.settings = type("Settings", (), {"max_area_m2": 4_000_000})()
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        sources = [
            SourceStatus(id="plandata_kommuneplanramme", status="ok", retrieved_at=WHEN),
            SourceStatus(
                id="datafordeler_matrikel",
                status="ok" if self.configured else "credentials_required",
                detail=None if self.configured else "Set DATAFORDELER_API_KEY. Matrikel is not queried without it.",
            ),
            SourceStatus(
                id="datafordeler_bbr",
                status="ok" if self.configured else "credentials_required",
                detail=None if self.configured else "Set DATAFORDELER_API_KEY. BBR is not queried without it.",
            ),
        ]
        return OpportunitySearchResponse(
            query={"bbox": WINDOW},
            disclaimer="test",
            result_level="property" if self.properties else "plan_area",
            attributions=["Contains data from Plandata.dk."],
            sources=sources,
            plan_areas=self.plan_areas,
            properties=self.properties,
        )

    def close(self):
        return None


class FakeGeo:
    def __init__(self, hit=None, reverse=None):
        self.hit = hit
        self.reverse = reverse
        self.cvr_names = []
        self.closed = False
        self.datafordeler_key = None
        self.reverse_calls = []

    def postcode(self, nr):
        return self.hit

    def place_name(self, name):
        return self.hit

    def street(self, street, postcode=None):
        return self.hit

    def reverse_parcel(self, lon, lat, metres=80, geometry=None):
        self.reverse_calls = getattr(self, "reverse_calls", [])
        self.reverse_calls.append({"lon": lon, "lat": lat, "geometry": geometry})
        return self.reverse

    def close(self):
        self.closed = True


class FakeBoligsiden:
    def __init__(self, rows=None, details=None):
        self.rows = rows or []
        self.details = details or {}
        self.calls = []

    def search_area(self, **kwargs):
        self.calls.append(("area", kwargs))
        return {"addresses": self.rows, "totalHits": len(self.rows)}

    def search_addresses(self, **kwargs):
        self.calls.append(("street", kwargs))
        return {"addresses": self.rows, "totalHits": len(self.rows)}

    def get_address(self, address_id):
        self.calls.append(("detail", address_id))
        return self.details[address_id]


class FakeLookup:
    def __init__(self, prop=None, error=None):
        self.prop = prop
        self.error = error
        self.queries = []

    def lookup_property(self, query, include_raw=False):
        self.queries.append(query)
        if self.error:
            raise self.error
        return LookupResponse(query=query, match_type="unique", matched_address=self.prop.address, property=self.prop)


class RecordingCvr:
    def __init__(self):
        self.names = []

    def lookup_name(self, name, retrieved_at):
        self.names.append(name)
        from app.cvr import CvrLookup

        return CvrLookup(
            status="ok",
            company={"vat": 22222222, "name": name, "industrydesc": "Udlejning", "protected": False, "enddate": None, "creditbankrupt": False},
            retrieved_at=retrieved_at,
        )

    def close(self):
        return None


class ExplodingCvr:
    def lookup_name(self, name, retrieved_at):
        raise AssertionError(f"CVR was called for {name}")

    def close(self):
        return None


def _owner_property(name):
    return PropertyRecord.model_validate({
        "uuid": "931d5d4b-128e-42d6-9e7e-feb3ab9a7568",
        "address": "Østre Pennehavevej 21, 2960 Rungsted Kyst",
        "owners": [{"name": name, "share": "1/1"}],
        "mortgages": [{"type": "Realkreditpantebrev", "principal": {"amount": 800000, "currency": "DKK"}}],
        "easements": [{"title": "Dok om fredning", "text": "Fredning af arealet"}],
        "valuation": {"property_value": {"amount": 5000000, "currency": "DKK"}, "valuation_date": "2020-01-01"},
    })


def _sales_client():
    details = {
        "self": {
            "addressID": "self",
            "roadName": "Østre Pennehavevej",
            "houseNumber": "21",
            "zipCode": 2960,
            "cityName": "Rungsted Kyst",
            "livingArea": 171,
            "slug": "oestre-pennehavevej-21-2960-rungsted-kyst",
            "coordinates": {"lat": 55.805, "lon": 12.505, "type": "EPSG4326"},
            "registrations": [{"date": "2010-05-01", "amount": 4000000, "type": "normal", "perAreaPrice": 23391, "area": 171}],
        },
        "comp": {
            "addressID": "comp",
            "roadName": "Østre Pennehavevej",
            "houseNumber": "23",
            "zipCode": 2960,
            "cityName": "Rungsted Kyst",
            "registrations": [{"date": "2018-01-01", "amount": 5000000, "type": "normal", "perAreaPrice": 25000, "area": 200}],
        },
    }
    rows = [
        {"addressID": "self", "roadName": "Østre Pennehavevej", "houseNumber": "21", "zipCode": 2960, "cityName": "Rungsted Kyst", "coordinates": {"lat": 55.805, "lon": 12.505, "type": "EPSG4326"}},
        {"addressID": "comp", "roadName": "Østre Pennehavevej", "houseNumber": "23", "zipCode": 2960, "cityName": "Rungsted Kyst", "coordinates": {"lat": 55.8051, "lon": 12.5051, "type": "EPSG4326"}},
    ]
    return FakeBoligsiden(rows, details)


def _service(*, properties, configured=True, owner="Boet efter Karen Johanne Worm", cvr=None, geo=None, lookup=None):
    bolig = _sales_client()
    sales = SalesService(bolig)
    hit = GeoHit(
        label="2960 Rungsted Kyst",
        west=12.50,
        south=55.80,
        east=12.51,
        north=55.81,
        source="Datafordeler DAGI GraphQL, DAGI_Postnummerinddeling",
        source_url="https://graphql.datafordeler.dk/DAGI/v2",
        retrieved_at=WHEN,
        kind="postcode",
    )
    geo = geo or FakeGeo(
        hit=hit,
        reverse=AddressHit(address="Østre Pennehavevej 21, 2960 Rungsted Kyst", lon=12.505, lat=55.805, source="Adressevælger / DAR"),
    )
    resolver = AreaResolver(geo, bolig, max_area_m2=4_000_000)
    lookup = lookup or FakeLookup(_owner_property(owner))
    return RadarService(
        FakeOpportunity(properties, configured=configured),
        lookup,
        sales,
        cvr or (RecordingCvr() if "ApS" in owner or "A/S" in owner else ExplodingCvr()),
        resolver,
        geo,
        cache=TTLCache(0),
    )


def test_score_uses_only_available_signals_and_reports_completeness():
    deal, signals, tags, risks, uplift = score_deal(ScoreInputs(
        residual_floor_m2=200,
        theoretical_floor_m2=400,
        building_rights_potential=True,
        subdivision_potential=None,
        subdivision_reason="minuds is null.",
        mortgage_principal_dkk=800000,
        latest_sale_dkk=4000000,
        latest_sale_date="2010-05-01",
        owner_kind="private_person",
        easement_texts=["Dok om fredning"],
        neighbourhood_m2_price=25000,
        retrieved_at=WHEN,
    ))
    by_id = {item.id: item for item in signals}
    assert by_id["building_rights"].score is not None
    assert by_id["subdivision"].score is None
    assert by_id["subdivision"].missing_reason
    assert by_id["low_debt"].value["ratio"] == 0.2
    assert "Uudnyttet byggeret" in tags
    assert "Lav tinglyst gæld" in tags
    assert "Lang ejertid" in tags
    assert any("Fredning" in item for item in risks)
    assert deal.value is not None
    assert 0 <= deal.value <= 100
    assert deal.completeness < 1
    assert "subdivision" in deal.missing_signals
    assert uplift == 5_000_000
    assert matches_strategy("building_rights", signals, tags) is True
    assert matches_strategy("subdivision", signals, tags) is False


def test_missing_floor_area_leaves_building_rights_null():
    deal, signals, tags, risks, uplift = score_deal(ScoreInputs(
        building_rights_potential=None,
        building_rights_reason="BBR was not queried because DATAFORDELER_API_KEY is not set.",
        retrieved_at=WHEN,
    ))
    rights = next(item for item in signals if item.id == "building_rights")
    assert rights.score is None
    assert "DATAFORDELER_API_KEY" in (rights.missing_reason or "")
    assert deal.value is None
    assert deal.confidence == "missing"
    assert uplift is None
    assert tags == []


def test_area_resolver_accepts_postcode_and_clips_a_large_hit():
    geo = FakeGeo(hit=GeoHit(
        label="2960 Rungsted Kyst",
        west=12.45,
        south=55.85,
        east=12.60,
        north=55.92,
        source="DAGI",
        source_url="https://graphql.datafordeler.dk/DAGI/v2",
        retrieved_at=WHEN,
        kind="postcode",
    ))
    resolver = AreaResolver(geo, FakeBoligsiden(), max_area_m2=4_000_000)
    area = resolver.resolve(q="2960", west=None, south=None, east=None, north=None)
    assert area.kind == "postcode"
    assert area.clipped is True
    assert area.area_m2 <= 4_000_000
    assert area.source == "DAGI"


def test_area_resolver_uses_explicit_bbox_and_rejects_oversized_or_foreign_boxes():
    resolver = AreaResolver(FakeGeo(), FakeBoligsiden(), max_area_m2=4_000_000)
    area = resolver.resolve(q=None, west=12.50, south=55.80, east=12.51, north=55.81)
    assert area.kind == "bbox"
    try:
        resolver.resolve(q=None, west=12.0, south=55.0, east=13.0, north=56.0)
        raise AssertionError("expected invalid request")
    except Exception as exc:
        assert "Denmark" in str(exc) or "m²" in str(exc)
    try:
        resolver.resolve(q=None, west=2.0, south=48.0, east=2.1, north=48.1)
        raise AssertionError("expected invalid request")
    except Exception as exc:
        assert "Denmark" in str(exc)


def test_area_resolver_falls_back_to_boligsiden_sample_without_inventing_a_city_box():
    bolig = FakeBoligsiden(rows=[
        {"coordinates": {"lat": 55.88, "lon": 12.53, "type": "EPSG4326"}, "cityName": "Rungsted Kyst"},
        {"coordinates": {"lat": 55.885, "lon": 12.54, "type": "EPSG4326"}, "cityName": "Rungsted Kyst"},
    ])
    resolver = AreaResolver(FakeGeo(hit=None), bolig, max_area_m2=4_000_000)
    area = resolver.resolve(q="2960", west=None, south=None, east=None, north=None)
    assert "Boligsiden" in area.source
    assert area.confidence == "derived"
    assert area.bbox["west"] < area.bbox["east"]


def test_scan_without_datafordeler_key_does_not_invent_properties():
    service = _service(properties=[], configured=False)
    result = service.scan(q="2960", strategy="all", limit=10, enrich_top=5)
    assert result.deals == []
    statuses = {item.id: item.status for item in result.sources}
    assert statuses["datafordeler_matrikel"] == "credentials_required"
    assert statuses["datafordeler_bbr"] == "credentials_required"
    assert any(item.id == "social_media" and item.status == "not_collected" for item in result.sources)
    service.close()


def test_private_owner_is_not_sent_to_cvr_and_company_owner_is():
    private = _service(properties=[_property()], owner="Boet efter Karen Johanne Worm", cvr=ExplodingCvr())
    private_scan = private.scan(west=12.50, south=55.80, east=12.51, north=55.81, enrich_top=1, limit=5)
    assert private_scan.deals
    assert private_scan.deals[0].owner_kind.value == "private_person"
    assert private_scan.deals[0].company is None
    private.close()

    cvr = RecordingCvr()
    company = _service(properties=[_property()], owner="Eksempel Ejendomme ApS", cvr=cvr)
    company_scan = company.scan(west=12.50, south=55.80, east=12.51, north=55.81, strategy="company_owned", enrich_top=1, limit=5)
    assert cvr.names == ["Eksempel Ejendomme ApS"]
    assert company_scan.deals
    assert company_scan.deals[0].company.cvr_nummer == "22222222"
    assert "Selskabsejet" in company_scan.deals[0].tags
    company.close()


def test_endpoint_docs_ui_and_existing_routes_still_work():
    service = _service(properties=[_property()])
    with TestClient(create_app(FakeRegisters(), radar=service, opportunity=FakeOpportunity([_property()]))) as client:
        page = client.get("/")
        docs = client.get("/openapi.json")
        scan = client.get("/api/radar/scan", params={**WINDOW, "limit": 5, "enrich_top": 1})
        missing = client.get("/api/radar/scan")
        health = client.get("/health")
        lookup = client.get("/api/search", params={"q": "Findesikkevej 1, 9999"})
    assert page.status_code == 200
    html = page.text
    assert "Deal-radar" in html
    assert "Find og ranger top-emner i et område" in html
    assert "2960" in html
    script = (Path(__file__).parents[1] / "app/static/app.js").read_text()
    assert "/api/radar/scan" in script
    assert "Åbn ejendomsdossier" in script
    assert "/api/dossier" in script
    assert "facebook.com" not in script
    paths = set(docs.json()["paths"])
    assert "/api/radar/scan" in paths
    assert "/api/dossier" in paths
    assert "/api/opportunities/search" in paths
    assert "/api/lookup" in paths
    assert scan.status_code == 200, scan.text
    body = scan.json()
    assert body["deals"]
    assert body["deals"][0]["deal_score"]["value"] is not None
    assert body["deals"][0]["address"]["source"]
    assert body["deals"][0]["address"]["retrieved_at"]
    assert missing.status_code == 422
    assert health.json()["status"] == "ok"
    assert lookup.status_code == 404
    service.close()


def test_postcode_plus_city_resolves_as_postcode_not_as_a_street():
    geo = FakeGeo(hit=GeoHit(
        label="2960 Rungsted Kyst",
        west=12.50,
        south=55.80,
        east=12.51,
        north=55.81,
        source="DAGI",
        source_url="https://graphql.datafordeler.dk/DAGI/v2",
        retrieved_at=WHEN,
        kind="postcode",
    ))
    resolver = AreaResolver(geo, FakeBoligsiden(), max_area_m2=4_000_000)
    area = resolver.resolve(q="2960 Rungsted Kyst", west=None, south=None, east=None, north=None)
    assert area.kind == "postcode"
    assert area.label == "2960 Rungsted Kyst"


def test_coastal_postcode_clips_around_land_addresses_not_the_sea_midpoint():
    geo = FakeGeo(hit=GeoHit(
        label="2960 Rungsted Kyst",
        west=12.48,
        south=55.84,
        east=12.64,
        north=55.94,
        source="Datafordeler DAGI GraphQL, DAGI_Postnummerinddeling",
        source_url="https://graphql.datafordeler.dk/DAGI/v2",
        retrieved_at=WHEN,
        kind="postcode",
    ))
    bolig = FakeBoligsiden(rows=[
        {"coordinates": {"lat": 55.882, "lon": 12.528, "type": "EPSG4326"}, "cityName": "Rungsted Kyst", "zipCode": 2960},
        {"coordinates": {"lat": 55.886, "lon": 12.534, "type": "EPSG4326"}, "cityName": "Rungsted Kyst", "zipCode": 2960},
        {"coordinates": {"lat": 55.890, "lon": 12.531, "type": "EPSG4326"}, "cityName": "Rungsted Kyst", "zipCode": 2960},
    ])
    resolver = AreaResolver(geo, bolig, max_area_m2=4_000_000)
    area = resolver.resolve(q="2960", west=None, south=None, east=None, north=None)
    assert area.clipped is True
    assert area.area_m2 <= 4_000_000
    mid_lon = (area.bbox["west"] + area.bbox["east"]) / 2
    mid_lat = (area.bbox["south"] + area.bbox["north"]) / 2
    sea_lon = (12.48 + 12.64) / 2
    assert abs(mid_lon - 12.531) < 0.01
    assert abs(mid_lat - 55.886) < 0.01
    assert abs(mid_lon - sea_lon) > 0.02
    assert area.bbox["east"] < 12.56


def test_shortlist_prefers_parcels_with_observed_building_rights():
    edge = _property(rights=None, split=None, residual=None, floor=None, matrikel="7000a")
    strong = _property(rights=True, split=False, residual=220, floor=180, matrikel="10a")
    service = _service(properties=[edge, strong])
    result = service.scan(west=12.50, south=55.80, east=12.51, north=55.81, strategy="all", limit=1, enrich_top=1)
    assert result.deals
    assert result.deals[0].matrikelnummer.value == "10a"
    assert result.deals[0].deal_score.value is not None
    assert result.deals[0].dossier_query
    service.close()

    rights = _service(properties=[edge, strong])
    rights_scan = rights.scan(west=12.50, south=55.80, east=12.51, north=55.81, strategy="building_rights", limit=5, enrich_top=1)
    assert rights_scan.deals
    assert rights_scan.enriched >= 1
    assert rights_scan.deals[0].address.value
    rights.close()


def test_bbox_scan_joins_address_from_dar_reverse_when_key_is_configured():
    geo = FakeGeo(
        hit=None,
        reverse=AddressHit(address="Østre Pennehavevej 21, 2960 Rungsted Kyst", lon=12.505, lat=55.805, source="Datafordeler DAR GraphQL"),
    )
    geo.datafordeler_key = "test-key"
    service = _service(properties=[_property()], geo=geo)
    result = service.scan(west=12.50, south=55.80, east=12.51, north=55.81, enrich_top=1, limit=5)
    assert geo.reverse_calls
    assert result.deals[0].address.value == "Østre Pennehavevej 21, 2960 Rungsted Kyst"
    assert result.deals[0].dossier_query == "Østre Pennehavevej 21, 2960 Rungsted Kyst"
    assert result.deals[0].deal_score.value is not None
    assert any(item.id == "tingbog" and item.status == "ok" for item in result.sources)
    assert any(item.id == "boligsiden" and item.status == "ok" for item in result.sources)
    service.close()


def test_dar_reverse_lookup_joins_husnummer_address_not_the_address_point_id():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        body = request.read().decode()
        if "DAR_Adressepunkt" in body:
            return httpx.Response(200, json={
                "data": {"DAR_Adressepunkt": {"nodes": [{
                    "id_lokalId": "point-1",
                    "position": {"wkt": "POINT (12.505 55.805)", "crs": 4326},
                }]}}
            })
        if "DAR_Husnummer" in body:
            assert "point-1" in body
            assert "adgangspunkt" in body
            return httpx.Response(200, json={
                "data": {"DAR_Husnummer": {"nodes": [{
                    "id_lokalId": "hus-1",
                    "adgangsadressebetegnelse": "Østre Pennehavevej 21, 2960 Rungsted Kyst",
                    "status": "3",
                }]}}
            })
        return httpx.Response(404, json={"detail": "unexpected"})

    client = GeoAddressClient(
        datafordeler_key="test-key",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        cache=TTLCache(0),
    )
    hit = client.reverse_parcel(12.505, 55.805)
    assert hit is not None
    assert hit.address == "Østre Pennehavevej 21, 2960 Rungsted Kyst"
    assert hit.husnummer_id == "hus-1"
    assert any("/DAR/v3" in url for url in calls)
    client.close()


def test_unknown_area_is_404():
    geo = FakeGeo(hit=None)
    bolig = FakeBoligsiden(rows=[])
    resolver = AreaResolver(geo, bolig, max_area_m2=4_000_000)
    try:
        resolver.resolve(q="Findesikke By", west=None, south=None, east=None, north=None)
        raise AssertionError("expected not found")
    except NotFoundError as exc:
        assert "kortudsnit" in exc.message

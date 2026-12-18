"""Opportunity search tests.

Recorded Plandata attributes are the Hørsholm window returned on 18 December
2026. Geometries used to test joining are squares declared in this file, not
that window's published shape. No test serves a fixture as a live register.
"""

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.cache import TTLCache
from app.main import create_app
from app.opportunity.datafordeler import CadastreFeature, CadastrePage, DatafordelerClient
from app.opportunity.geo import bbox_area_m2, forward, inverse, polygons_from_geojson
from app.opportunity.models import OpportunitySearchResponse
from app.opportunity.plandata import FeaturePage, MapFeature, PlandataClient, parse_feature_collection
from app.opportunity.scoring import building_rights, subdivision
from app.opportunity.service import DISCLAIMER, OpportunityService, Settings
from tests.test_api import FakeRegisters

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "plandata_ramme.json").read_text())

WINDOW = {"west": 12.50, "south": 55.80, "east": 12.51, "north": 55.81}


def _ring(west, south, east, north):
    return [
        [west, south],
        [east, south],
        [east, north],
        [west, north],
        [west, south],
    ]


def _map_feature(source_id, source, properties, ring):
    geometry = {"type": "Polygon", "coordinates": [ring]}
    return MapFeature(
        source_id=source_id,
        source=source,
        source_url="https://geoserver.plandata.dk/geoserver/wfs",
        documentation_url="https://www.plandata.dk/webservices",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T17:16:56.846Z",
        feature_id=f"{source_id}.{properties.get('planid')}",
        properties=properties,
        polygons=polygons_from_geojson(geometry),
        geometry=geometry,
    )


def _page(source_id, features):
    return FeaturePage(
        source_id=source_id,
        source=features[0].source if features else source_id,
        source_url="https://geoserver.plandata.dk/geoserver/wfs",
        documentation_url="https://www.plandata.dk/webservices",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T17:16:56.846Z",
        features=features,
        matched=len(features),
        truncated=False,
    )


class FakePlandata:
    def __init__(self, frames, local, zones):
        self.frame_page = frames
        self.local_page = local
        self.zone_page = zones
        self.calls = []

    def municipal_frames(self, bbox, limit, attribute_cql):
        self.calls.append(("frames", attribute_cql, limit))
        return self.frame_page

    def local_subareas(self, bbox, limit, attribute_cql):
        self.calls.append(("local", attribute_cql, limit))
        return self.local_page

    def zones(self, bbox, limit):
        self.calls.append(("zones", limit))
        return self.zone_page

    def close(self):
        return None


class FakeCadastre:
    def __init__(self, parcels: CadastrePage, buildings: CadastrePage, configured: bool = False):
        self._parcels = parcels
        self._buildings = buildings
        self.configured = configured
        self.parcel_calls = 0
        self.building_calls = 0

    def parcels(self, bbox, limit):
        self.parcel_calls += 1
        return self._parcels

    def buildings(self, bbox, limit):
        self.building_calls += 1
        return self._buildings

    def close(self):
        return None


class FakeCommercial:
    def __init__(self, page):
        self.page = page
        self.configured = page.status != "not_configured"
        self.calls = 0

    def search(self, west, south, east, north, limit):
        self.calls += 1
        return self.page

    def close(self):
        return None


def _not_configured_cadastre():
    empty = dict(documentation_url="https://datafordeler.dk/", licence="unset", detail="Set DATAFORDELER_API_KEY.")
    return FakeCadastre(
        CadastrePage(source_id="datafordeler_matrikel", status="credentials_required", **empty),
        CadastrePage(source_id="datafordeler_bbr", status="credentials_required", **empty),
    )


def _service(plandata, cadastre=None, commercial=None) -> OpportunityService:
    from app.opportunity.commercial import CommercialPage

    settings = Settings(
        plandata_url="https://geoserver.plandata.dk/geoserver/wfs",
        timeout=5,
        cache_ttl=0,
        max_area_m2=4_000_000,
        user_agent="test",
        datafordeler_key=None,
        mat_url="https://wfs.datafordeler.dk/mat",
        mat_type="mat:Jordstykke_Gaeldende",
        bbr_url="https://wfs.datafordeler.dk/bbr",
        bbr_type="bygning_current",
        commercial_url=None,
        commercial_key=None,
        commercial_name="commercial",
    )
    return OpportunityService(
        plandata,
        cadastre or _not_configured_cadastre(),
        commercial or FakeCommercial(CommercialPage()),
        settings,
        cache=TTLCache(0),
    )


def _cover(source_id, source, properties):
    return _map_feature(source_id, source, properties, _ring(12.50, 55.80, 12.51, 55.81))


def test_recorded_plandata_attributes_keep_a_null_geometry():
    page = parse_feature_collection(
        FIXTURE,
        source_id="plandata_kommuneplanramme",
        source="Plandata.dk WFS",
        source_url="https://geoserver.plandata.dk/geoserver/wfs",
        limit=50,
    )
    feature = page.features[0]
    assert feature.properties["plannavn"] == "Område ved Ulvemosen"
    assert feature.properties["bebygpct"] == 40
    assert feature.properties["bebygpctaf"] == 3
    assert feature.properties["anvgen"] == 21
    assert feature.properties["komnr"] == 223
    assert feature.polygons == []
    assert feature.geometry is None
    assert page.matched == 35
    assert page.truncated is True
    assert page.retrieved_at == "2026-12-18T17:16:56.846Z"


def test_utm_roundtrip_and_window_area():
    lon, lat = inverse(*forward(12.52, 55.88))
    assert abs(lon - 12.52) < 1e-6
    assert abs(lat - 55.88) < 1e-6
    area = bbox_area_m2(12.52, 55.88, 12.54, 55.90)
    assert 2_000_000 < area < 4_000_000


def test_building_rights_stay_missing_without_an_input():
    missing_floor = building_rights(
        plot_area_m2=1000,
        existing_floor_m2=None,
        percentage=40,
        basis_code=3,
        basis_label="Den enkelte grund",
        floor_area_missing_reason="BBR was not queried.",
        percentage_missing_reason=None,
        zone_label="Byzone",
    )
    assert missing_floor.potential is None
    assert missing_floor.theoretical_max_floor_m2 == 400
    assert missing_floor.residual_floor_m2 is None
    whole_area = building_rights(
        plot_area_m2=1000,
        existing_floor_m2=200,
        percentage=40,
        basis_code=1,
        basis_label="Området som helhed",
        floor_area_missing_reason=None,
        percentage_missing_reason=None,
        zone_label="Byzone",
    )
    assert whole_area.potential is None
    assert whole_area.theoretical_max_floor_m2 is None


def test_subdivision_does_not_score_landzone_or_a_ban_as_permission():
    banned = subdivision(
        plot_area_m2=5000,
        minimum_plot_m2=400,
        forbidden=True,
        regulates_subdivision=False,
        zone_label="Byzone",
        faelleslod=False,
        road_parcel=False,
        minimum_missing_reason=None,
    )
    assert banned.potential is False
    assert banned.confidence == "low"
    land = subdivision(
        plot_area_m2=5000,
        minimum_plot_m2=400,
        forbidden=False,
        regulates_subdivision=False,
        zone_label="Landzone",
        faelleslod=False,
        road_parcel=False,
        minimum_missing_reason=None,
    )
    assert land.potential is None


def test_search_without_a_datafordeler_key_returns_plan_areas_and_no_properties():
    frame = _cover(
        "plandata_kommuneplanramme",
        "Plandata.dk WFS municipal",
        {"planid": 11331133, "plannavn": "Område ved Ulvemosen", "anvgen": 21, "fzone": 1, "bebygpct": 40, "bebygpctaf": 3, "komnr": 223},
    )
    plandata = FakePlandata(_page("plandata_kommuneplanramme", [frame]), _page("plandata_lokalplan", []), _page("plandata_zonekort", []))
    cadastre = _not_configured_cadastre()
    service = _service(plandata, cadastre)
    with TestClient(create_app(FakeRegisters(), opportunity=service)) as client:
        response = client.get("/api/opportunities/search", params={**WINDOW, "opportunity": "building_rights"})
        root = client.get("/")
        sources = client.get("/api/opportunities/sources")
    assert root.status_code == 200
    assert root.headers["content-type"].startswith("text/html")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["disclaimer"] == DISCLAIMER
    assert body["result_level"] == "plan_area"
    assert body["properties"] == []
    assert body["plan_areas"][0]["name"]["value"] == "Område ved Ulvemosen"
    assert body["plan_areas"][0]["name"]["source"].startswith("Plandata")
    assert body["plan_areas"][0]["name"]["retrieved_at"] == "2026-12-18T17:16:56.846Z"
    assert body["plan_areas"][0]["building_percentage"]["value"] == 40
    assert body["plan_areas"][0]["use"]["value"]["label"] == "Blandet bolig og erhverv"
    assert body["plan_areas"][0]["zone"]["value"]["label"] == "Byzone"
    assert "bfe" not in json.dumps(body["plan_areas"]).lower() or body["properties"] == []
    statuses = {item["id"]: item["status"] for item in body["sources"]}
    assert statuses["plandata_kommuneplanramme"] == "ok"
    assert statuses["datafordeler_matrikel"] == "credentials_required"
    assert statuses["datafordeler_bbr"] == "credentials_required"
    assert statuses["commercial"] == "not_configured"
    assert cadastre.parcel_calls == 1
    assert plandata.calls[0][1] == "bebygpct > 0"
    described = sources.json()["sources"]
    assert described[3]["configured"] is False
    assert all("secret" not in json.dumps(item) for item in described)


def test_property_estimate_uses_only_supplied_register_fields():
    frame = _cover(
        "plandata_kommuneplanramme",
        "Plandata.dk WFS municipal",
        {"planid": 1, "plannavn": "Bolig", "anvgen": 11, "fzone": 1, "bebygpct": None, "bebygpctaf": None, "komnr": 223},
    )
    local = _cover(
        "plandata_lokalplan",
        "Plandata.dk WFS local",
        {
            "planid": 2,
            "lp_plannavn": "Lokalplan test",
            "anvgen": 11,
            "bebygpct": 40,
            "bebygpctaf": 3,
            "minuds": 400,
            "udsbefor": False,
            "iudstykreg": False,
            "komnr": 223,
        },
    )
    zone = _cover(
        "plandata_zonekort",
        "Plandata.dk WFS zone",
        {"planid": 3, "zone": 1, "zonestatus": "Byzone", "komnr": 223, "kommunenavn": "Test"},
    )
    parcel_geometry = {"type": "Polygon", "coordinates": [_ring(12.502, 55.802, 12.508, 55.808)]}
    parcels = CadastrePage(
        source_id="datafordeler_matrikel",
        status="ok",
        documentation_url="https://datafordeler.dk/mat",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T18:00:00Z",
        features=[
            CadastreFeature(
                feature_id="parcel-1",
                properties={"BFEnummer": 123456, "matrikelnummer": "10a", "ejerlavskode": 200, "ejerlavsnavn": "Test By", "registreretAreal": 1000, "faelleslod": False},
                geometry=parcel_geometry,
                retrieved_at="2026-12-18T18:00:00Z",
                source="Matriklen2 WFS Jordstykke_Gaeldende",
                source_url="https://wfs.datafordeler.dk/MATRIKLEN2/MatGaeldendeOgForeloebigWFS/1.0.0/WFS",
            )
        ],
        matched=1,
    )
    buildings = CadastrePage(
        source_id="datafordeler_bbr",
        status="ok",
        documentation_url="https://datafordeler.dk/bbr",
        licence="BBR terms",
        retrieved_at="2026-12-18T18:00:01Z",
        features=[
            CadastreFeature(
                feature_id="building-1",
                properties={"status": "Gældende", "byg038SamletBygningsareal": 200},
                geometry={"type": "Point", "coordinates": [12.505, 55.805]},
                retrieved_at="2026-12-18T18:00:01Z",
                source="BBR WFS bygning_current",
                source_url="https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS",
            )
        ],
        matched=1,
    )
    service = _service(
        FakePlandata(_page("plandata_kommuneplanramme", [frame]), _page("plandata_lokalplan", [local]), _page("plandata_zonekort", [zone])),
        FakeCadastre(parcels, buildings, configured=True),
    )
    result = service.search(**WINDOW, limit=50, opportunity="all", include_geometry=False)
    assert isinstance(result, OpportunitySearchResponse)
    assert result.result_level == "property"
    assert len(result.properties) == 1
    prop = result.properties[0]
    assert prop.bfe_nummer.value == 123456
    assert prop.bfe_nummer.source.startswith("Matriklen")
    assert prop.plot_area_m2.value == 1000
    assert prop.existing_floor_area_m2.value == 200
    assert prop.existing_floor_area_m2.confidence == "derived"
    assert prop.building_rights.potential is True
    assert prop.building_rights.confidence == "low"
    assert prop.building_rights.not_an_official_determination is True
    assert prop.building_rights.results["theoretical_max_floor_m2"].value == 400
    assert prop.building_rights.results["residual_floor_m2"].value == 200
    assert prop.subdivision.potential is True
    assert prop.zone.value["label"] == "Byzone"
    assert prop.local_plan.name.value == "Lokalplan test"


def test_area_wide_percentage_and_missing_bbr_do_not_invent_a_residual():
    frame = _cover(
        "plandata_kommuneplanramme",
        "Plandata.dk WFS municipal",
        {"planid": 1, "plannavn": "Helhed", "anvgen": 11, "fzone": 1, "bebygpct": 40, "bebygpctaf": 1, "komnr": 223},
    )
    zone = _cover("plandata_zonekort", "Plandata.dk WFS zone", {"planid": 3, "zone": 1, "zonestatus": "Byzone", "komnr": 223})
    parcels = CadastrePage(
        source_id="datafordeler_matrikel",
        status="ok",
        documentation_url="https://datafordeler.dk/mat",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T18:00:00Z",
        features=[
            CadastreFeature(
                feature_id="parcel-1",
                properties={"BFEnummer": 99, "matrikelnummer": "1a", "registreretAreal": 1000},
                geometry={"type": "Polygon", "coordinates": [_ring(12.502, 55.802, 12.508, 55.808)]},
                retrieved_at="2026-12-18T18:00:00Z",
                source="Matriklen2 WFS",
                source_url="https://wfs.datafordeler.dk/mat",
            )
        ],
    )
    buildings = CadastrePage(
        source_id="datafordeler_bbr",
        status="credentials_required",
        documentation_url="https://datafordeler.dk/bbr",
        licence="BBR terms",
        detail="Set DATAFORDELER_API_KEY. BBR is not queried without it.",
    )
    service = _service(
        FakePlandata(_page("plandata_kommuneplanramme", [frame]), _page("plandata_lokalplan", []), _page("plandata_zonekort", [zone])),
        FakeCadastre(parcels, buildings, configured=True),
    )
    prop = service.search(**WINDOW, limit=50, opportunity="all", include_geometry=False).properties[0]
    assert prop.building_rights.potential is None
    assert prop.building_rights.results["residual_floor_m2"].value is None
    assert prop.building_rights.results["theoretical_max_floor_m2"].value is None
    assert prop.existing_floor_area_m2.value is None
    assert "DATAFORDELER_API_KEY" in prop.existing_floor_area_m2.missing_reason


def test_plandata_outage_is_an_error_and_not_an_empty_map():
    class Down:
        def municipal_frames(self, *args):
            from app.errors import UpstreamError
            raise UpstreamError("ConnectTimeout")

        def local_subareas(self, *args):
            from app.errors import UpstreamError
            raise UpstreamError("ConnectTimeout")

        def zones(self, *args):
            from app.errors import UpstreamError
            raise UpstreamError("ConnectTimeout")

        def close(self):
            return None

    service = _service(Down())
    with TestClient(create_app(FakeRegisters(), opportunity=service)) as client:
        response = client.get("/api/opportunities/search", params=WINDOW)
    assert response.status_code == 502
    assert response.json()["code"] == "upstream_error"
    assert "ConnectTimeout" in response.json()["detail"]
    assert "plan_areas" not in response.json()


def test_oversized_window_is_rejected():
    service = _service(FakePlandata(_page("plandata_kommuneplanramme", []), _page("plandata_lokalplan", []), _page("plandata_zonekort", [])))
    with TestClient(create_app(FakeRegisters(), opportunity=service)) as client:
        response = client.get("/api/opportunities/search", params={"west": 12.0, "south": 55.0, "east": 13.0, "north": 56.0})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


def test_plandata_retries_one_timeout_and_does_not_invent_features_when_it_stays_down():
    calls = {"n": 0}

    def once(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("handshake")
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [], "numberMatched": 0, "timeStamp": "2026-12-18T19:40:00Z"})

    client = PlandataClient(user_agent="test", timeout=5, http=httpx.Client(transport=httpx.MockTransport(once)))
    page = client.zones((0, 0, 1, 1), 1)
    client.close()
    assert calls["n"] == 2
    assert page.features == []
    assert page.matched == 0

    def always(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("handshake")

    down = PlandataClient(user_agent="test", timeout=5, http=httpx.Client(transport=httpx.MockTransport(always)))
    try:
        down.zones((0, 0, 1, 1), 1)
    except Exception as exc:
        message = str(exc)
    else:
        raise AssertionError("a dead Plandata host returned a page")
    down.close()
    assert "ConnectTimeout" in message
    assert "No plan features were substituted" in message


def test_plandata_cql_uses_projected_bbox_and_attribute_filter():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["cql"] = request.url.params["CQL_FILTER"]
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [], "numberMatched": 0, "timeStamp": "2026-12-18T17:16:56Z"})

    client = PlandataClient(user_agent="test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    east, north = forward(12.54, 55.90)
    west, south = forward(12.52, 55.88)
    page = client.municipal_frames((west, south, east, north), 2, "bebygpct > 0")
    client.close()
    assert "bebygpct > 0" in seen["cql"]
    assert "12.52" not in seen["cql"]
    assert "720" in seen["cql"]
    assert page.features == []
    assert page.matched == 0


def test_datafordeler_is_not_called_without_a_key_and_a_rejected_key_adds_no_parcels():
    called = {"n": 0}

    def boom(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(500)

    quiet = DatafordelerClient(api_key=None, user_agent="test", http=httpx.Client(transport=httpx.MockTransport(boom)))
    page = quiet.parcels((0, 0, 1, 1), 5)
    quiet.close()
    assert page.status == "credentials_required"
    assert page.features == []
    assert called["n"] == 0

    def reject(request: httpx.Request) -> httpx.Response:
        assert request.url.params["apikey"] == "secret-key"
        assert "Jordstykke_Gaeldende" in request.url.params["typeNames"]
        return httpx.Response(401, text="secret-key")

    noisy = DatafordelerClient(api_key="secret-key", user_agent="test", http=httpx.Client(transport=httpx.MockTransport(reject)))
    rejected = noisy.parcels((720000, 6198000, 721000, 6199000), 5)
    noisy.close()
    assert rejected.status == "unauthorized"
    assert rejected.features == []
    assert "secret-key" not in (rejected.detail or "")


def test_commercial_provider_is_optional_and_does_not_replace_public_area():
    from app.opportunity.commercial import CommercialPage

    frame = _cover(
        "plandata_kommuneplanramme",
        "Plandata.dk WFS municipal",
        {"planid": 1, "plannavn": "Bolig", "anvgen": 11, "fzone": 1, "bebygpct": 30, "bebygpctaf": 2, "komnr": 223},
    )
    zone = _cover("plandata_zonekort", "Plandata.dk WFS zone", {"planid": 3, "zone": 1, "zonestatus": "Byzone", "komnr": 223})
    parcels = CadastrePage(
        source_id="datafordeler_matrikel",
        status="ok",
        documentation_url="https://datafordeler.dk/mat",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T18:00:00Z",
        features=[
            CadastreFeature(
                feature_id="parcel-1",
                properties={"BFEnummer": 55, "matrikelnummer": "2a", "registreretAreal": 800},
                geometry={"type": "Polygon", "coordinates": [_ring(12.502, 55.802, 12.508, 55.808)]},
                retrieved_at="2026-12-18T18:00:00Z",
                source="Matriklen2 WFS",
                source_url="https://wfs.datafordeler.dk/mat",
            )
        ],
    )
    buildings = CadastrePage(
        source_id="datafordeler_bbr",
        status="ok",
        documentation_url="https://datafordeler.dk/bbr",
        licence="BBR terms",
        retrieved_at="2026-12-18T18:00:01Z",
        features=[],
        matched=0,
    )
    commercial = CommercialPage(
        status="ok",
        name="example-commercial",
        source_url="https://commercial.example",
        retrieved_at="2026-12-18T18:00:02Z",
        parcels=[{"bfe_nummer": 55, "plot_area_m2": 99999}],
        detail=None,
    )
    service = _service(
        FakePlandata(_page("plandata_kommuneplanramme", [frame]), _page("plandata_lokalplan", []), _page("plandata_zonekort", [zone])),
        FakeCadastre(parcels, buildings, configured=True),
        FakeCommercial(commercial),
    )
    prop = service.search(**WINDOW, limit=50, opportunity="all", include_geometry=False).properties[0]
    assert prop.plot_area_m2.value == 800
    assert prop.plot_area_m2.source.startswith("Matriklen")
    assert prop.commercial_plot_area_m2.value == 99999
    assert prop.commercial_plot_area_m2.source == "example-commercial"
    assert prop.existing_floor_area_m2.value == 0


def test_bbr_request_uses_the_documented_25832_bbox_without_a_degree_srs():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json={"type": "FeatureCollection", "features": [], "numberMatched": "0"})

    client = DatafordelerClient(api_key="secret-key", user_agent="test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    page = client.buildings((720163.4, 6198325.6, 721300.2, 6200614.8), 20)
    client.close()
    params = seen["params"]
    assert params["typeName"] == "bygning_current"
    assert params["version"] == "2.0.0"
    assert params["outputFormat"] == "application/json"
    assert "srsName" not in params
    assert params["bbox"] == "720163,6198326,721300,6200615"
    assert "EPSG" not in params["bbox"]
    assert params["apikey"] == "secret-key"
    assert page.status == "ok"
    assert page.matched == 0
    assert "secret-key" not in (page.detail or "")


def test_matrikel_request_uses_the_documented_urn_and_gml_still_yields_a_parcel():
    gml = """<?xml version="1.0" encoding="UTF-8"?>
    <wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:mat="https://data.gov.dk/mat" numberMatched="1">
      <wfs:member>
        <mat:Jordstykke_Gaeldende gml:id="parcel.1">
          <mat:matrikelnummer>10eo</mat:matrikelnummer>
          <mat:ejerlavskode>130753</mat:ejerlavskode>
          <mat:registreretAreal>1000</mat:registreretAreal>
          <mat:BFEnummer>2382606</mat:BFEnummer>
          <mat:geometri>
            <gml:Polygon srsName="urn:ogc:def:crs:EPSG::25832">
              <gml:exterior>
                <gml:LinearRing>
                  <gml:posList>720000 6198000 720100 6198000 720100 6198100 720000 6198100 720000 6198000</gml:posList>
                </gml:LinearRing>
              </gml:exterior>
            </gml:Polygon>
          </mat:geometri>
        </mat:Jordstykke_Gaeldende>
      </wfs:member>
    </wfs:FeatureCollection>
    """
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, text=gml, headers={"content-type": "application/gml+xml"})

    client = DatafordelerClient(api_key="secret-key", user_agent="test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    page = client.parcels((720000, 6198000, 720100, 6198100), 5)
    client.close()
    assert seen["params"]["typeNames"] == "mat:Jordstykke_Gaeldende"
    assert seen["params"]["outputFormat"] == "gml32"
    assert seen["params"]["srsName"] == "urn:ogc:def:crs:EPSG::25832"
    assert seen["params"]["bbox"].endswith("urn:ogc:def:crs:EPSG::25832")
    assert page.status == "ok"
    assert page.matched == 1
    assert page.features[0].properties["matrikelnummer"] == "10eo"
    assert page.features[0].properties["BFEnummer"] == "2382606"
    assert page.features[0].geometry["type"] == "Polygon"


def test_gml32_parcel_contains_pennehavevej_with_either_axis_order():
    lon, lat = 12.52417, 55.885216
    east, north = forward(lon, lat)

    def gml(swapped: bool, with_height: bool) -> str:
        def token(easting: float, northing: float) -> str:
            first, second = (northing, easting) if swapped else (easting, northing)
            return f"{first} {second} 0" if with_height else f"{first} {second}"

        ring = [
            (east - 40, north - 40),
            (east + 40, north - 40),
            (east + 40, north + 40),
            (east - 40, north + 40),
            (east - 40, north - 40),
        ]
        flat = " ".join(token(item_east, item_north) for item_east, item_north in ring)
        dimension = ' srsDimension="3"' if with_height else ""
        return f"""<?xml version="1.0"?>
        <wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:mat="https://data.gov.dk/mat" numberMatched="1">
          <wfs:member>
            <mat:Jordstykke_Gaeldende gml:id="js.1">
              <mat:matrikelnummer>10eo</mat:matrikelnummer>
              <mat:registreretAreal>1000</mat:registreretAreal>
              <mat:BFEnummer>2382606</mat:BFEnummer>
              <mat:geometri>
                <gml:Polygon srsName="urn:ogc:def:crs:EPSG::25832"{dimension}>
                  <gml:exterior><gml:LinearRing><gml:posList>{flat}</gml:posList></gml:LinearRing></gml:exterior>
                </gml:Polygon>
              </mat:geometri>
            </mat:Jordstykke_Gaeldende>
          </wfs:member>
        </wfs:FeatureCollection>"""

    for swapped, with_height in ((False, False), (True, False), (False, True), (True, True)):
        body = gml(swapped, with_height)

        def handler(request: httpx.Request, body=body) -> httpx.Response:
            if "Jordstykke" in request.url.params.get("typeNames", ""):
                assert request.url.params["outputFormat"] == "gml32"
                return httpx.Response(200, text=body, headers={"content-type": "text/xml"})
            assert request.url.params["outputFormat"] == "application/json"
            return httpx.Response(200, json={"type": "FeatureCollection", "features": [], "numberMatched": 0})

        client = DatafordelerClient(api_key="secret-key", user_agent="test", http=httpx.Client(transport=httpx.MockTransport(handler)))
        service = _service(
            FakePlandata(_page("plandata_kommuneplanramme", []), _page("plandata_lokalplan", []), _page("plandata_zonekort", [])),
            client,
        )
        survey = service.survey_point(lon, lat, bfe_numbers=[2382606], matrikelnumre=["10eo"])
        service.close()
        assert survey.parcel_status == "ok", (swapped, with_height, survey.parcel_detail)
        assert survey.selected is not None, (swapped, with_height, survey.selection_note)
        assert survey.selected.bfe_nummer.value == 2382606
        assert survey.selected.cadastral_parcels[0].matrikelnummer.value == "10eo"
        assert "secret-key" not in str(survey.parcel_detail)


def test_rejected_key_mentions_propagation_without_echoing_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text='{"message":"Unrecognized Authentication key. Allow at least 15 minutes. apikey=secret-key"}')

    client = DatafordelerClient(api_key="secret-key", user_agent="test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    page = client.parcels((720000, 6198000, 720100, 6198100), 5)
    client.close()
    assert page.status == "unauthorized"
    assert page.features == []
    assert "secret-key" not in (page.detail or "")
    assert "15 minutes" in (page.detail or "")


def test_opfoert_counts_as_floor_area_and_historisk_does_not_become_zero():
    frame = _cover(
        "plandata_kommuneplanramme",
        "Plandata.dk WFS municipal",
        {"planid": 1, "plannavn": "Bolig", "anvgen": 11, "fzone": 1, "bebygpct": 40, "bebygpctaf": 3, "komnr": 223},
    )
    zone = _cover("plandata_zonekort", "Plandata.dk WFS zone", {"planid": 3, "zone": 1, "zonestatus": "Byzone", "komnr": 223})
    geometry = {"type": "Polygon", "coordinates": [_ring(12.502, 55.802, 12.508, 55.808)]}

    def run(status):
        parcels = CadastrePage(
            source_id="datafordeler_matrikel",
            status="ok",
            documentation_url="https://datafordeler.dk/mat",
            licence="CC BY 4.0",
            retrieved_at="2026-12-18T18:00:00Z",
            features=[
                CadastreFeature(
                    feature_id="parcel-1",
                    properties={"BFEnummer": 7, "matrikelnummer": "1a", "registreretAreal": 1000, "faelleslod": False},
                    geometry=geometry,
                    retrieved_at="2026-12-18T18:00:00Z",
                    source="Matriklen2 WFS",
                    source_url="https://wfs.datafordeler.dk/mat",
                )
            ],
        )
        buildings = CadastrePage(
            source_id="datafordeler_bbr",
            status="ok",
            documentation_url="https://datafordeler.dk/bbr",
            licence="BBR terms",
            retrieved_at="2026-12-18T18:00:01Z",
            features=[
                CadastreFeature(
                    feature_id="building-1",
                    properties={"status": status, "byg038SamletBygningsareal": 200},
                    geometry={"type": "Point", "coordinates": [12.505, 55.805]},
                    retrieved_at="2026-12-18T18:00:01Z",
                    source="BBR WFS bygning_current",
                    source_url="https://wfs.datafordeler.dk/bbr",
                )
            ],
            matched=1,
        )
        service = _service(
            FakePlandata(_page("plandata_kommuneplanramme", [frame]), _page("plandata_lokalplan", []), _page("plandata_zonekort", [zone])),
            FakeCadastre(parcels, buildings, configured=True),
        )
        return service.search(**WINDOW, limit=10, opportunity="all", include_geometry=False).properties[0]

    built = run("6")
    assert built.existing_floor_area_m2.value == 200
    assert built.building_rights.potential is True
    historic = run("Historisk")
    assert historic.existing_floor_area_m2.value is None
    assert historic.building_rights.potential is None
    assert historic.building_rights.results["residual_floor_m2"].value is None


def test_other_lifecycle_buildings_do_not_discard_an_existing_floor_area():
    frame = _cover(
        "plandata_kommuneplanramme",
        "Plandata.dk WFS municipal",
        {"planid": 1, "plannavn": "Bolig", "anvgen": 11, "fzone": 1, "bebygpct": 40, "bebygpctaf": 3, "komnr": 223},
    )
    zone = _cover("plandata_zonekort", "Plandata.dk WFS zone", {"planid": 3, "zone": 1, "zonestatus": "Byzone", "komnr": 223})
    geometry = {"type": "Polygon", "coordinates": [_ring(12.502, 55.802, 12.508, 55.808)]}
    parcels = CadastrePage(
        source_id="datafordeler_matrikel",
        status="ok",
        documentation_url="https://datafordeler.dk/mat",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T18:00:00Z",
        features=[
            CadastreFeature(
                feature_id="parcel-1",
                properties={"matrikelnummer": "10eo", "ejerlavskode": 130753, "registreretAreal": 1418, "samletFastEjendomLokalId": "not-a-bfe"},
                geometry=geometry,
                retrieved_at="2026-12-18T18:00:00Z",
                source="Matriklen2 WFS",
                source_url="https://wfs.datafordeler.dk/mat",
            )
        ],
    )
    buildings = CadastrePage(
        source_id="datafordeler_bbr",
        status="ok",
        documentation_url="https://datafordeler.dk/bbr",
        licence="BBR terms",
        retrieved_at="2026-12-18T18:00:01Z",
        features=[
            CadastreFeature(
                feature_id="house",
                properties={"status": "6", "byg038SamletBygningsareal": 171},
                geometry={"type": "Point", "coordinates": [12.505, 55.805]},
                retrieved_at="2026-12-18T18:00:01Z",
                source="BBR",
                source_url="https://wfs.datafordeler.dk/bbr",
            ),
            CadastreFeature(
                feature_id="planned",
                properties={"status": "2", "byg038SamletBygningsareal": 999},
                geometry={"type": "Point", "coordinates": [12.505, 55.805]},
                retrieved_at="2026-12-18T18:00:01Z",
                source="BBR",
                source_url="https://wfs.datafordeler.dk/bbr",
            ),
            CadastreFeature(
                feature_id="unknown",
                properties={"byg038SamletBygningsareal": 50},
                geometry={"type": "Point", "coordinates": [12.506, 55.806]},
                retrieved_at="2026-12-18T18:00:01Z",
                source="BBR",
                source_url="https://wfs.datafordeler.dk/bbr",
            ),
        ],
        matched=3,
    )
    service = _service(
        FakePlandata(_page("plandata_kommuneplanramme", [frame]), _page("plandata_lokalplan", []), _page("plandata_zonekort", [zone])),
        FakeCadastre(parcels, buildings, configured=True),
    )
    prop = service.search(**WINDOW, limit=10, opportunity="building_rights", include_geometry=False).properties[0]
    assert prop.bfe_nummer.value is None
    assert "not a BFE number" in prop.bfe_nummer.missing_reason
    assert "not-a-bfe" not in str(prop.bfe_nummer.value)
    assert prop.existing_floor_area_m2.value == 171
    assert prop.building_rights.potential is True


def test_datafordeler_follows_startindex_until_every_feature_is_read():
    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params.get("startIndex", "0"))
        count = int(request.url.params["count"])
        features = []
        for index in range(start, min(start + count, 3)):
            features.append({
                "type": "Feature",
                "id": f"parcel-{index}",
                "properties": {"matrikelnummer": str(index), "registreretAreal": 10},
                "geometry": None,
            })
        return httpx.Response(200, json={"type": "FeatureCollection", "features": features, "numberMatched": 3})

    client = DatafordelerClient(api_key="secret-key", user_agent="test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    page = client.parcels((720000, 6198000, 720010, 6198010), 1)
    client.close()
    assert [feature.feature_id for feature in page.features] == ["parcel-0", "parcel-1", "parcel-2"]
    assert page.matched == 3
    assert page.truncated is False
    assert "secret-key" not in str(page.detail)


def test_address_parcel_is_kept_when_it_is_not_among_the_first_results():
    lon, lat = 12.505, 55.805
    features = []
    for index in range(60):
        features.append(
            CadastreFeature(
                feature_id=f"other-{index}",
                properties={"matrikelnummer": f"9{index}", "ejerlavskode": 1, "registreretAreal": 400, "samletFastEjendomLokalId": f"local-{index}"},
                geometry={"type": "Polygon", "coordinates": [_ring(12.40, 55.70, 12.401, 55.701)]},
                retrieved_at="2026-12-18T19:40:00Z",
                source="Matriklen2 WFS",
                source_url="https://wfs.datafordeler.dk/mat",
            )
        )
    features.append(
        CadastreFeature(
            feature_id="parcel-10eo",
            properties={"matrikelnummer": "10eo", "ejerlavskode": 130753, "registreretAreal": 1418, "samletFastEjendomLokalId": "sfe-local"},
            geometry={"type": "Polygon", "coordinates": [_ring(12.504, 55.804, 12.506, 55.806)]},
            retrieved_at="2026-12-18T19:40:00Z",
            source="Matriklen2 WFS",
            source_url="https://wfs.datafordeler.dk/mat",
        )
    )
    parcels = CadastrePage(
        source_id="datafordeler_matrikel",
        status="ok",
        documentation_url="https://datafordeler.dk/mat",
        licence="CC BY 4.0",
        retrieved_at="2026-12-18T19:40:00Z",
        features=features,
        matched=len(features),
    )
    buildings = CadastrePage(
        source_id="datafordeler_bbr",
        status="ok",
        documentation_url="https://datafordeler.dk/bbr",
        licence="BBR terms",
        retrieved_at="2026-12-18T19:40:00Z",
        features=[
            CadastreFeature(
                feature_id="house",
                properties={"status": "Opført", "byg038SamletBygningsareal": 171},
                geometry={"type": "Point", "coordinates": [lon, lat]},
                retrieved_at="2026-12-18T19:40:00Z",
                source="BBR",
                source_url="https://wfs.datafordeler.dk/bbr",
            )
        ],
        matched=1,
    )
    service = _service(
        FakePlandata(_page("plandata_kommuneplanramme", []), _page("plandata_lokalplan", []), _page("plandata_zonekort", [])),
        FakeCadastre(parcels, buildings, configured=True),
    )
    survey = service.survey_point(lon, lat, bfe_numbers=[2382606], matrikelnumre=["10eo"])
    assert survey.parcel_status == "ok"
    assert survey.selected is not None
    assert survey.selected.cadastral_parcels[0].matrikelnummer.value == "10eo"
    assert survey.selected.plot_area_m2.value == 1418
    assert survey.selected.bfe_nummer.value is None
    assert survey.selected.existing_floor_area_m2.value == 171
    missed = service.survey_point(12.42, 55.72)
    assert missed.parcel_status == "not_found"
    assert missed.selected is None
    assert "No parcel polygon" in (missed.parcel_detail or "")

"""Ejendomsdossier tests. Upstream registers are fakes."""

from fastapi.testclient import TestClient

from app.dossier import DossierService
from app.errors import AmbiguousAddress, NotFoundError
from app.main import create_app
from app.models import PropertyRecord
from app.opportunity.service import PointSurvey
from app.sales import SalesService
from tests.test_api import FakeRegisters

ADDRESS = "Testvej 1, 2100 København Ø"


class ExplodingCvr:
    def lookup_name(self, name, retrieved_at):
        raise AssertionError(f"CVR was called for {name}")

    def close(self):
        return None


class FakeLookup:
    def __init__(self, prop=None, error=None):
        self.prop = prop
        self.error = error

    def lookup_property(self, query, include_raw=False):
        if self.error:
            raise self.error
        from app.models import LookupResponse

        return LookupResponse(query=query, match_type="unique", matched_address=self.prop.address, property=self.prop)


class FakeSalesClient:
    def search_addresses(self, **kwargs):
        return {
            "addresses": [{
                "addressID": "abc",
                "roadName": "Testvej",
                "houseNumber": "1",
                "zipCode": 2100,
                "cityName": "København Ø",
            }],
            "totalHits": 1,
        }

    def get_address(self, address_id):
        return {
            "addressID": "abc",
            "roadName": "Testvej",
            "houseNumber": "1",
            "zipCode": 2100,
            "cityName": "København Ø",
            "municipality": {"name": "København"},
            "addressType": "villa",
            "livingArea": 171,
            "slug": "testvej-1-2100-koebenhavn-oe",
            "coordinates": {"lat": 55.7, "lon": 12.57, "type": "EPSG4326"},
            "bfeNumbers": [2382606],
            "propertyNumber": 58493,
            "buildings": [{"buildingNumber": "1", "totalArea": 171, "housingArea": 171}],
            "registrations": [{"date": "2016-12-24", "amount": 7350000, "type": "normal", "perAreaPrice": 27122}],
        }


class FakeOpportunity:
    def __init__(self):
        self.calls = []

    def survey_point(self, lon, lat, bfe_numbers=None, matrikelnumre=None):
        self.calls.append({"lon": lon, "lat": lat, "bfe": list(bfe_numbers or []), "matrikel": list(matrikelnumre or [])})
        return PointSurvey(
            bbox={"west": lon, "south": lat, "east": lon, "north": lat},
            retrieved_at="2026-12-18T19:00:00Z",
            sources=[],
            plan_areas=[],
            properties=[],
            selected=None,
            selection_note="Set DATAFORDELER_API_KEY. Matrikel is not queried without it.",
            planning_status="error",
            planning_detail="Plandata.dk WFS request failed: ConnectTimeout",
            parcel_status="credentials_required",
            parcel_detail="Set DATAFORDELER_API_KEY. Matrikel is not queried without it.",
            building_status="credentials_required",
            building_detail="Set DATAFORDELER_API_KEY. BBR is not queried without it.",
        )

    def close(self):
        return None


def _property(owner_name):
    return PropertyRecord.model_validate({
        "uuid": "931d5d4b-128e-42d6-9e7e-feb3ab9a7568",
        "address": ADDRESS,
        "ejendomsnummer": "58493",
        "cadastral_units": [{"matrikelnummer": "10eo", "ejerlav_code": "130753", "ejerlav_name": "Test"}],
        "owners": [{"name": owner_name, "share": "1/1"}],
        "mortgages": [{
            "type": "Ejerpantebrev",
            "principal": {"amount": 55000, "currency": "DKK", "text": "55.000 DKK"},
            "creditors": [owner_name],
        }],
        "easements": [{"title": "Dok om bebyggelse, benyttelse mv", "text": "Dok om bebyggelse, benyttelse mv"}],
        "valuation": {
            "property_value": {"amount": 5328000, "currency": "DKK", "text": "5328000 DKK"},
            "land_value": {"amount": 4316000, "currency": "DKK", "text": "4316000 DKK"},
            "valuation_date": "2020-01-01",
        },
    })


def _service(owner_name, cvr):
    return DossierService(
        FakeLookup(_property(owner_name)),
        SalesService(FakeSalesClient()),
        FakeOpportunity(),
        cvr,
    )


def test_private_owner_card_does_not_call_cvr_and_keeps_the_other_sources():
    service = _service("Boet efter Karen Johanne Worm", ExplodingCvr())
    dossier = service.build(ADDRESS)
    assert dossier.address == ADDRESS
    assert dossier.owners[0].kind == "private_person"
    assert dossier.owners[0].name.value == "Boet efter Karen Johanne Worm"
    assert dossier.owners[0].share.value == "1/1"
    assert dossier.owners[0].name.source.startswith("tinglysning.dk")
    assert dossier.owners[0].cvr_status == "not_applicable"
    assert dossier.owners[0].cvr is None
    assert "sociale medier" in dossier.disclaimer.lower() or "social" in dossier.disclaimer.lower()
    assert dossier.tingbog.status == "ok"
    assert dossier.sales.status == "ok"
    assert dossier.sales.coordinates.value == [12.57, 55.7]
    assert dossier.sales.bfe_numbers.value == [2382606]
    assert dossier.planning.status == "error"
    assert "ConnectTimeout" in dossier.planning.detail
    assert dossier.cadastre.status == "credentials_required"
    encumbrance = next(item for item in dossier.signals if item.id == "encumbrance_cover")
    assert encumbrance.value["mortgage_principal_dkk"] == 55000
    assert encumbrance.value["latest_sale_dkk"] == 7350000
    assert encumbrance.confidence == "low"
    identity = next(item for item in dossier.signals if item.id == "register_identity")
    assert identity.value["result"] == "match"
    easements = next(item for item in dossier.signals if item.id == "easement_text")
    assert easements.value == ["Dok om bebyggelse, benyttelse mv"]
    rights = next(item for item in dossier.signals if item.id == "building_rights")
    assert rights.value is None
    assert rights.confidence == "missing"
    assert any(source.id == "social_media" and source.status == "not_collected" for source in dossier.sources)
    service.close()


def test_company_owner_card_shows_cvr_fields_and_not_production_units():
    from app.cvr import CvrClient
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "vat": 22222222,
            "name": "Eksempel Ejendomme ApS",
            "address": "Testvej 1",
            "zipcode": "2100",
            "city": "København Ø",
            "protected": True,
            "enddate": None,
            "creditbankrupt": False,
            "industrycode": 682040,
            "industrydesc": "Udlejning af erhvervsejendomme",
            "phone": "12345678",
            "owners": [{"name": "Anne Hansen"}, {"name": "Anden Holding ApS"}],
            "productionunits": [{"pno": 1000000001, "name": "Butikken"}],
        })

    cvr = CvrClient(user_agent="tinglysning-wrapper-api test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    service = _service("Eksempel Ejendomme ApS", cvr)
    with TestClient(create_app(FakeRegisters(), dossier=service)) as client:
        response = client.get("/api/dossier", params={"q": ADDRESS})
    assert response.status_code == 200, response.text
    body = response.json()
    owner = body["owners"][0]
    assert owner["kind"] == "company"
    assert owner["cvr_status"] == "ok"
    card = owner["cvr"]
    assert card["cvr_nummer"]["value"] == "22222222"
    assert card["address"]["value"].startswith("Testvej 1")
    assert card["industry"]["value"]["label"] == "Udlejning af erhvervsejendomme"
    assert card["advertising_protected"]["value"] is True
    assert card["status"]["value"]["label"] == "ingen ophørsdato og intet konkursflag i svaret"
    assert [item["name"] for item in card["participants"]] == ["Anne Hansen", "Anden Holding ApS"]
    assert card["other_companies"] == [{
        "name": "Anden Holding ApS",
        "cvr_nummer": None,
        "relation": "Nævnt som ejer i CVR-svaret. Det er ikke en ejendom, og nummeret er ikke slået op.",
    }]
    assert "Butikken" not in response.text
    assert "12345678" not in response.text
    assert "facebook.com" not in response.text
    service.close()


def test_dossier_is_404_when_both_registers_miss_and_409_when_the_street_is_ambiguous():
    missing = DossierService(FakeLookup(error=NotFoundError("Ingen ejendom.")), SalesService(FakeSalesClient()), FakeOpportunity(), ExplodingCvr())

    class EmptySales:
        def get_record(self, query, include_raw=False):
            raise NotFoundError("No address matched")

    missing.sales = EmptySales()
    with TestClient(create_app(FakeRegisters(), dossier=missing)) as client:
        response = client.get("/api/dossier", params={"q": "Findes ikke 1, 9999 Ukendt"})
    assert response.status_code == 404

    ambiguous = DossierService(
        FakeLookup(error=AmbiguousAddress("Flere adresser.", [{"text": "Testvej 1, 2100 København Ø"}])),
        SalesService(FakeSalesClient()),
        FakeOpportunity(),
        ExplodingCvr(),
    )
    with TestClient(create_app(FakeRegisters(), dossier=ambiguous)) as client:
        response = client.get("/api/dossier", params={"q": "Testvej"})
    assert response.status_code == 409
    assert response.json()["candidates"][0]["text"].startswith("Testvej")


def test_a_matrikel_http_error_is_not_reported_as_a_missed_polygon():
    from app.dossier import _geo_sections
    from app.opportunity.service import PointSurvey

    survey = PointSurvey(
        bbox={},
        retrieved_at="2026-12-18T19:40:00Z",
        sources=[],
        plan_areas=[],
        properties=[],
        selected=None,
        selection_note="No parcel polygon contains the address point. A neighbouring parcel was not used.",
        planning_status="ok",
        planning_detail=None,
        parcel_status="error",
        parcel_detail="Matriklen2 WFS Jordstykke_Gaeldende returned HTTP 400.",
        building_status="ok",
        building_detail=None,
    )
    _, cadastre = _geo_sections(survey, None, "2026-12-18T19:40:00Z")
    assert cadastre.status == "error"
    assert "HTTP 400" in cadastre.detail
    assert "neighbouring" not in (cadastre.detail or "")


def test_page_exposes_the_dossier_and_does_not_collect_social_media():
    from pathlib import Path

    root = Path(__file__).parents[1]
    html = (root / "app/static/index.html").read_text()
    script = (root / "app/static/app.js").read_text()
    dossier = (root / "app/dossier.py").read_text()
    assert "Ejendomsdossier" in html
    assert "/api/dossier" in script
    assert "Andre virksomheder i CVR" in script
    for host in ("facebook.com", "instagram.com", "linkedin.com", "tiktok.com", "twitter.com"):
        assert host not in script
        assert host not in dossier

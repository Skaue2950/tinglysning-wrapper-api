import json
from pathlib import Path

from app.models import PropertyRecord, ShareRecord
from app.normalize import normalize_property, normalize_share, search_hits

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def test_tingbog_fixture_normalises_public_fields():
    record = PropertyRecord.model_validate(normalize_property(_load("tingbog.json")))

    assert record.register_id == "tingbog"
    assert record.uuid == "931d5d4b-128e-42d6-9e7e-feb3ab9a7568"
    assert record.address == "Østre Pennehavevej 21, 2960 Rungsted Kyst"
    assert record.property_type == "Parcel"
    assert record.ejendomsnummer == "58493"
    assert record.bfe_nummer is None
    assert record.area_m2 is None
    assert record.municipality == "Hørsholm Kommune"

    unit = record.cadastral_units[0]
    assert unit.matrikelnummer == "10eo"
    assert unit.ejerlav_code == "130753"
    assert unit.ejerlav_name == "Vallerød By, Rungsted"

    assert record.owners[0].name == "Boet efter Karen Johanne Worm"
    assert record.owners[0].share == "1/1"
    assert record.owners[0].acquisition_date is None
    assert record.owners[0].purchase_price is None

    mortgage = record.mortgages[0]
    assert mortgage.type == "Ejerpantebrev"
    assert mortgage.principal.amount == 55000
    assert mortgage.principal.currency == "DKK"
    assert mortgage.creditors == ["Boet efter Karen Johanne Worm"]
    assert mortgage.interest_rate_percent is None
    assert mortgage.date == "1976-04-08"
    assert mortgage.priority == 9
    assert mortgage.document_id == "08.04.1976-10318-14"

    rated = record.mortgages[2]
    assert rated.interest_rate_percent == 1.5
    assert rated.interest_type == "fast"
    assert rated.principal.amount == 512000

    easement = record.easements[0]
    assert easement.title == "Dok om bebyggelse, benyttelse mv"
    assert easement.text == easement.title
    assert easement.date == "1896-07-24"
    assert easement.priority == 1
    assert easement.entitled_party is None
    assert easement.type == "Servitut"

    assert record.valuation.property_value.amount == 5328000
    assert record.valuation.land_value.amount == 4316000
    assert record.valuation.valuation_date == "2020-01-01"
    assert record.raw is None


def test_optional_upstream_fields_are_picked_up_when_present():
    raw = {
        "uuid": "11111111-1111-1111-1111-111111111111",
        "adresse": "Testvej 1, 1000 København K",
        "bfeNummer": "1234567",
        "areal": 140,
        "ejere": [{"navn": "Ane", "andel": "1/2", "adkomstdato": "2019-05-02", "koebesum": "2.500.000 DKK"}],
        "servitutter": [{"tekst": "Vejret", "paataleberettiget": "Kommunen", "alias": "01.02.2000-1"}],
    }
    record = PropertyRecord.model_validate(normalize_property(raw, include_raw=True))
    assert record.bfe_nummer == "1234567"
    assert record.area_m2 == 140
    assert record.owners[0].acquisition_date == "2019-05-02"
    assert record.owners[0].purchase_price.amount == 2500000
    assert record.easements[0].entitled_party == "Kommunen"
    assert record.raw["uuid"] == raw["uuid"]


def test_andelsbog_fixture():
    record = ShareRecord.model_validate(normalize_share(_load("andelsbog.json")))
    assert record.register_id == "andelsboligbog"
    assert record.uuid == "e5d5f85b-3820-4acd-b7e8-c3a96e0f4a74"
    assert record.address == "Vesterbrogade 50, 1. TV, 1620 København V"
    assert record.municipality_code == "0101"
    assert record.street_code == "8204"
    assert record.notices == []
    assert record.mortgages[0].principal.amount == 5218000
    assert record.mortgages[0].interest_rate_percent == 0.0
    assert record.mortgages[0].interest_type == "variabel"
    assert record.mortgages[0].date == "2026-04-07"
    assert record.mortgages[0].creditors == ["Ole Høyer", "Tine Nørholt Høyer"]


def test_notice_and_search_hits():
    notice = normalize_share(
        {
            "uuid": "22222222-2222-2222-2222-222222222222",
            "meddelelser": [
                {
                    "alias": "03.03.2024-9",
                    "dokumenttype": "Meddelelse",
                    "prioritet": "2",
                    "afgoerelsesdato": "2024-03-03",
                    "tillaegstekst": "Note",
                    "disponenter": ["Ane"],
                    "debitorer": ["Bo"],
                }
            ],
        }
    )["notices"][0]
    assert notice["decision_date"] == "2024-03-03"
    assert notice["disposers"] == ["Ane"]
    assert notice["debtors"] == ["Bo"]
    assert notice["priority"] == 2

    hits = search_hits(
        {"items": [{"uuid": "abc", "adresse": "Testvej 1", "bog": "Tingbog"}, None, {"adresse": "no uuid"}]},
        register="tingbog",
    )
    assert hits == [{"uuid": "abc", "address": "Testvej 1", "register": "tingbog"}]

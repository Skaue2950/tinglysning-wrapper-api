"""CVR client tests. They do not call cvrapi.dk."""

import httpx

from app.cvr import CvrClient, owner_kind


def test_private_names_are_not_companies_and_legal_forms_are():
    assert owner_kind("Boet efter Karen Johanne Worm") == "private_person"
    assert owner_kind("Anne Hansen") == "private_person"
    assert owner_kind("Jens Jensen v/ Jensen El") == "private_person"
    assert owner_kind("Eksempel Ejendomme ApS") == "company"
    assert owner_kind("LEGO SYSTEM A/S") == "company"
    assert owner_kind("Andelsboligforeningen Solen") == "company"
    assert owner_kind("Københavns Kommune") == "company"
    assert owner_kind("12345678") == "company"


def test_company_lookup_requires_an_exact_name_and_hides_nothing_it_was_not_sent():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["name"] == "Eksempel Ejendomme ApS"
        assert request.url.params["country"] == "dk"
        assert "phone" not in request.url.params
        assert "tinglysning-wrapper-api" in request.headers["user-agent"]
        return httpx.Response(
            200,
            json={
                "companies": [
                    {"vat": 11111111, "name": "Et Andet ApS", "owners": [{"name": "Anne Hansen"}]},
                    {
                        "vat": 22222222,
                        "name": "Eksempel Ejendomme ApS",
                        "address": "Testvej 1",
                        "zipcode": "2100",
                        "city": "København Ø",
                        "protected": False,
                        "enddate": None,
                        "creditbankrupt": False,
                        "industrycode": 682040,
                        "industrydesc": "Udlejning af erhvervsejendomme",
                        "phone": "12345678",
                        "email": "hidden@example.test",
                        "owners": [{"name": "Anne Hansen"}, {"name": "Anden Holding ApS"}],
                        "productionunits": [{"pno": 1000000001, "name": "Eksempel Ejendomme ApS"}],
                    },
                ]
            },
        )

    client = CvrClient(user_agent="tinglysning-wrapper-api test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    found = client.lookup_name("Eksempel Ejendomme ApS", retrieved_at="2026-12-18T19:00:00Z")
    client.close()
    assert found.status == "ok"
    assert found.company["vat"] == 22222222
    assert found.company["owners"][1]["name"] == "Anden Holding ApS"


def test_fuzzy_company_is_not_adopted_and_quota_is_not_a_company():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("name") == "Ukendt Holding ApS":
            return httpx.Response(200, json={"vat": 9, "name": "Helt Andet ApS"})
        return httpx.Response(200, json={"error": "QUOTA_EXCEEDED"})

    client = CvrClient(user_agent="tinglysning-wrapper-api test", http=httpx.Client(transport=httpx.MockTransport(handler)))
    missed = client.lookup_name("Ukendt Holding ApS", retrieved_at="2026-12-18T19:00:00Z")
    limited = client.lookup_name("Andet Selskab ApS", retrieved_at="2026-12-18T19:00:00Z")
    client.close()
    assert missed.status == "not_found"
    assert missed.company is None
    assert limited.status == "rate_limited"

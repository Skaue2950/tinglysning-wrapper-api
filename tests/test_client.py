import base64
import hashlib
import json

import httpx

from app.client import ACCEPT, TinglysningClient
from app.errors import NotFoundError, RateLimitError, UpstreamError


def _challenge(number: int = 4) -> dict:
    salt = "testsalt?expires=1&"
    digest = hashlib.sha256(f"{salt}{number}".encode()).hexdigest()
    return {
        "algorithm": "SHA-256",
        "challenge": digest,
        "maxnumber": 20,
        "salt": salt,
        "signature": "sig",
    }


def _assert_token(request: httpx.Request) -> None:
    token = request.url.params["token"]
    payload = json.loads(base64.b64decode(token))
    digest = hashlib.sha256(f"{payload['salt']}{payload['number']}".encode()).hexdigest()
    assert digest == payload["challenge"]
    assert request.headers["accept"] == ACCEPT


def test_protected_search_solves_altcha_and_caches():
    calls = {"search": 0, "challenge": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("fetchChallenge"):
            calls["challenge"] += 1
            return httpx.Response(200, json=_challenge())
        if request.url.path.endswith("/ejendomsoeg/soeg"):
            calls["search"] += 1
            _assert_token(request)
            assert request.url.params["postnummer"] == "2960"
            assert request.url.params["vejnavn"] == "Østre Pennehavevej"
            assert request.url.params["husnummer"] == "21"
            return httpx.Response(
                200,
                json={"statuskode": 0, "items": [{"uuid": "u", "adresse": "Østre Pennehavevej 21", "bog": "Tingbog"}]},
            )
        return httpx.Response(404)

    client = TinglysningClient(http=httpx.Client(transport=httpx.MockTransport(handler)), cache_ttl=60)
    try:
        first = client.search_ejendom(postnummer="2960", vejnavn="Østre Pennehavevej", husnummer="21")
        second = client.search_ejendom(postnummer="2960", vejnavn="Østre Pennehavevej", husnummer="21")
    finally:
        client.close()

    assert first == second
    assert calls == {"search": 1, "challenge": 1}


def test_empty_token_body_is_retried_once():
    state = {"searches": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("fetchChallenge"):
            return httpx.Response(200, json=_challenge())
        if request.url.path.endswith("/ejendomsoeg/soeg"):
            _assert_token(request)
            state["searches"] += 1
            if state["searches"] == 1:
                return httpx.Response(200, content=b"")
            return httpx.Response(200, json={"statuskode": 0, "items": []})
        return httpx.Response(500)

    client = TinglysningClient(http=httpx.Client(transport=httpx.MockTransport(handler)), cache_ttl=0)
    try:
        payload = client.search_ejendom(postnummer="2100", vejnavn="Ryesgade", husnummer="1")
    finally:
        client.close()

    assert payload["items"] == []
    assert state["searches"] == 2


def test_detail_status_code_is_not_found_and_rate_limit():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("fetchChallenge"):
            return httpx.Response(200, json=_challenge())
        if "henttingbog" in request.url.path:
            return httpx.Response(
                200,
                json={"statuskode": 1, "statustekst": "Ejendommen kunne ikke findes.", "uuid": None},
            )
        if request.url.path.endswith("/andelsoeg/soeg"):
            return httpx.Response(200, json={"statuskode": 7, "statustekst": "Begrænsning nået"})
        return httpx.Response(404)

    client = TinglysningClient(http=httpx.Client(transport=httpx.MockTransport(handler)), cache_ttl=0)
    try:
        try:
            client.get_tingbog("00000000-0000-0000-0000-000000000000")
            raise AssertionError("expected NotFoundError")
        except NotFoundError as exc:
            assert "ikke findes" in exc.message
        try:
            client.search_andel(postnummer="2100", vejnavn="Ryesgade")
            raise AssertionError("expected RateLimitError")
        except RateLimitError as exc:
            assert exc.status_code == 429
    finally:
        client.close()


def test_upstream_http_failure():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    client = TinglysningClient(http=httpx.Client(transport=httpx.MockTransport(handler)), cache_ttl=0)
    try:
        try:
            client.autocomplete("Testvej 1")
            raise AssertionError("expected UpstreamError")
        except UpstreamError as exc:
            assert exc.status_code == 502
    finally:
        client.close()

"""HTTP client for the public, unauthenticated tinglysning.dk endpoints.

Verified live on 2026-12-17. No API key is required. Each register call except
address autocomplete must present a freshly solved ALTCHA payload as ``token``.

=========================  =====================================================
Endpoint                   Notes
=========================  =====================================================
``GET /tinglysning/unsecrest/altcha/fetchChallenge``
                           Challenge JSON. SHA-256, ``maxnumber`` 300000.
``GET /tinglysning/unsecrest/address/autocomplete?q=``
                           Free-form address suggestions. No token.
``GET /tinglysning/unsecrest/ejendomsoeg/soeg``
                           ``postnummer``, ``vejnavn``, optional ``husnummer``,
                           ``etage``, ``sidedoer``, and ``token``.
``GET /tinglysning/unsecrest/ejendomsoeg/henttingbog/{uuid}?token=``
                           Public tingbog summary. ``hentejendomsbog`` is 404.
``GET /tinglysning/unsecrest/andelsoeg/soeg``
                           Same address parameters as ejendom search.
``GET /tinglysning/unsecrest/andelsoeg/hentandelsboligbog/{uuid}?token=``
                           Public andelsboligbog summary.
=========================  =====================================================

The book endpoints answer ``Content-Type: application/javascript`` with a JSON
body. A request that only accepts ``application/json`` receives HTTP 406, so
the client sends ``Accept: application/json, text/plain, */*``.

An invalid or already-used token comes back as HTTP 200 with an empty body.
The client solves a new challenge and retries that call once.

``statuskode`` 7 is the site's own rate limit ("begrænsning nået"). A missing
property is HTTP 200 with ``statuskode`` 1, not HTTP 404.

The certified S2S API at ``/tinglysning/rest/`` needs MitID and is not used.
BFE and matrikel search live on that authenticated API. The public book still
returns matrikel numbers and the municipal ejendomsnummer.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import quote

import httpx

from app.altcha import solve_challenge
from app.cache import TTLCache
from app.errors import AltchaError, NotFoundError, RateLimitError, UpstreamError

logger = logging.getLogger("tinglysning.client")

DEFAULT_BASE_URL = "https://www.tinglysning.dk"
DEFAULT_USER_AGENT = "tinglysning-api/1.0 (public register lookup)"
ACCEPT = "application/json, text/plain, */*"

CHALLENGE_PATH = "/tinglysning/unsecrest/altcha/fetchChallenge"
AUTOCOMPLETE_PATH = "/tinglysning/unsecrest/address/autocomplete"
EJENDOM_SEARCH_PATH = "/tinglysning/unsecrest/ejendomsoeg/soeg"
TINGBOG_PATH = "/tinglysning/unsecrest/ejendomsoeg/henttingbog/{uuid}"
ANDEL_SEARCH_PATH = "/tinglysning/unsecrest/andelsoeg/soeg"
ANDELSBOG_PATH = "/tinglysning/unsecrest/andelsoeg/hentandelsboligbog/{uuid}"


class TinglysningClient:
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 20.0,
        cache_ttl: float = 600.0,
        user_agent: str = DEFAULT_USER_AGENT,
        http: httpx.Client | None = None,
        cache: TTLCache | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent
        self.cache = cache if cache is not None else TTLCache(cache_ttl)
        self._owns_http = http is None
        self._http = http or httpx.Client(
            timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            follow_redirects=True,
            headers=self._headers(),
        )

    @classmethod
    def from_env(cls) -> TinglysningClient:
        return cls(
            base_url=os.environ.get("TINGLYSNING_BASE_URL", DEFAULT_BASE_URL),
            timeout=float(os.environ.get("TINGLYSNING_TIMEOUT", "20")),
            cache_ttl=float(os.environ.get("TINGLYSNING_CACHE_TTL", "600")),
            user_agent=os.environ.get("TINGLYSNING_USER_AGENT", DEFAULT_USER_AGENT),
        )

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def autocomplete(self, query: str) -> dict[str, Any]:
        key = f"autocomplete:{query.casefold()}"
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        payload = self._get_json(AUTOCOMPLETE_PATH, {"q": query}, protected=False)
        self.cache.set(key, payload)
        return payload

    def search_ejendom(
        self,
        *,
        postnummer: str,
        vejnavn: str,
        husnummer: str | None = None,
        etage: str | None = None,
        sidedoer: str | None = None,
    ) -> dict[str, Any]:
        params = _address_params(postnummer, vejnavn, husnummer, etage, sidedoer)
        return self._cached_protected(EJENDOM_SEARCH_PATH, params, detail=False)

    def get_tingbog(self, uuid: str) -> dict[str, Any]:
        path = TINGBOG_PATH.format(uuid=quote(uuid, safe=""))
        return self._cached_protected(path, {}, detail=True)

    def search_andel(
        self,
        *,
        postnummer: str,
        vejnavn: str,
        husnummer: str | None = None,
        etage: str | None = None,
        sidedoer: str | None = None,
    ) -> dict[str, Any]:
        params = _address_params(postnummer, vejnavn, husnummer, etage, sidedoer)
        return self._cached_protected(ANDEL_SEARCH_PATH, params, detail=False)

    def get_andelsbog(self, uuid: str) -> dict[str, Any]:
        path = ANDELSBOG_PATH.format(uuid=quote(uuid, safe=""))
        return self._cached_protected(path, {}, detail=True)

    def _cached_protected(self, path: str, params: dict[str, str], *, detail: bool) -> dict[str, Any]:
        key = _cache_key(path, params)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        payload = self._get_json(path, params, protected=True, detail=detail)
        self.cache.set(key, payload)
        return payload

    def _get_json(
        self,
        path: str,
        params: dict[str, str],
        *,
        protected: bool,
        detail: bool = False,
    ) -> dict[str, Any]:
        response = self._send(path, params, token=self._token() if protected else None)
        if protected and response.status_code == 200 and not response.content:
            logger.info("empty upstream body for %s; retrying with a new ALTCHA token", path)
            response = self._send(path, params, token=self._token())
        return self._interpret(response, path, detail=detail)

    def _send(self, path: str, params: dict[str, str], *, token: str | None) -> httpx.Response:
        query = {key: value for key, value in params.items() if value not in (None, "")}
        if token:
            query["token"] = token
        url = self.base_url + path
        try:
            response = self._http.get(url, params=query, headers=self._headers(), timeout=self.timeout)
        except httpx.TimeoutException as exc:
            raise UpstreamError("Timed out calling tinglysning.dk") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError("Could not reach tinglysning.dk") from exc
        logger.info("upstream GET %s -> %s", path, response.status_code)
        return response

    def _token(self) -> str:
        response = self._send(CHALLENGE_PATH, {}, token=None)
        payload = self._read_json(response, CHALLENGE_PATH)
        try:
            return solve_challenge(payload)
        except AltchaError as exc:
            raise UpstreamError(str(exc)) from exc

    def _interpret(self, response: httpx.Response, path: str, *, detail: bool) -> dict[str, Any]:
        payload = self._read_json(response, path)
        code = _status_code(payload)
        message = _status_text(payload)
        if code == 7:
            raise RateLimitError(message or "tinglysning.dk rate limit reached")
        if detail and (code == 1 or not payload.get("uuid")):
            raise NotFoundError(message or "Property was not found")
        if code not in (0, 1, None):
            raise UpstreamError(message or f"tinglysning.dk returned status {code}")
        return payload

    def _read_json(self, response: httpx.Response, path: str) -> dict[str, Any]:
        if response.status_code == 404:
            raise NotFoundError(f"Upstream path was not found: {path}")
        if response.status_code == 406:
            raise UpstreamError("tinglysning.dk rejected the Accept header")
        if response.status_code == 429:
            raise RateLimitError("tinglysning.dk rate limit reached")
        if response.status_code >= 500:
            raise UpstreamError(f"tinglysning.dk returned HTTP {response.status_code}")
        if response.status_code >= 400:
            raise UpstreamError(f"tinglysning.dk returned HTTP {response.status_code}")
        if not response.content:
            raise UpstreamError("tinglysning.dk returned an empty body")
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            text = response.text.strip().splitlines()[0][:300] if response.text else ""
            raise UpstreamError(text or "tinglysning.dk returned a non-JSON body") from exc
        if not isinstance(payload, dict):
            raise UpstreamError("tinglysning.dk returned an unexpected JSON payload")
        return payload

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": ACCEPT,
            "Referer": f"{self.base_url}/tmv/",
        }


def _address_params(
    postnummer: str,
    vejnavn: str,
    husnummer: str | None,
    etage: str | None,
    sidedoer: str | None,
) -> dict[str, str]:
    params = {"postnummer": postnummer, "vejnavn": vejnavn}
    if husnummer:
        params["husnummer"] = husnummer
    if etage:
        params["etage"] = etage
    if sidedoer:
        params["sidedoer"] = sidedoer
    return params


def _cache_key(path: str, params: dict[str, str]) -> str:
    parts = "&".join(f"{key}={params[key]}" for key in sorted(params))
    return f"{path}?{parts}"


def _status_code(payload: dict[str, Any]) -> int | None:
    raw = payload.get("statuskode")
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _status_text(payload: dict[str, Any]) -> str | None:
    text = payload.get("statustekst")
    if text is None:
        return None
    cleaned = str(text).strip()
    return cleaned or None

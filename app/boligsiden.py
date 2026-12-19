"""HTTP client for the public Boligsiden address and sale-history API.

Verified live on 2026-12-17. No API key and no login. The origin is behind
Cloudflare and answers a browser-like client; a bare Python user agent is
challenged with HTTP 403.

====================================  ==========================================
Endpoint                              Notes
====================================  ==========================================
``GET /search/addresses``             ``roads`` is the street-name filter.
                                      ``zipCodes``, ``cities``, ``per_page``,
                                      ``page``, ``sortBy=address`` and
                                      ``sortAscending`` are honoured.
                                      ``houseNumber``, ``roadName``, ``q`` and
                                      ``query`` are ignored by the upstream, so
                                      house, floor and door are filtered here
                                      after the street search.
                                      Body is ``addresses`` plus ``totalHits``.
                                      Zero hits is ``addresses: null``.
                                      A registration, when present, has
                                      ``date``, ``amount``, ``type``, and
                                      sometimes ``perAreaPrice``, ``area`` and
                                      ``livingArea``. ``type`` values seen live
                                      are ``normal``, ``family`` and ``other``.
``GET /addresses/{addressID}``        One address. ``registrations`` holds the
                                      trade history. ``cases`` is present when
                                      the address is listed; the open case has
                                      ``caseID``, ``status``, ``priceCash`` and
                                      integer ``daysOnMarket``. Unknown ids are
                                      HTTP 404 ``{"message": "Not Found"}``.
====================================  ==========================================

The public address page is ``https://www.boligsiden.dk/adresse/{slug}``.
An open case at ``/cases/{caseID}`` redirects there.

Cloudflare challenges a plain HTTP client on ``/search/addresses`` (HTTP 403,
"Just a moment") and lets a Chrome 110 TLS fingerprint through. Live calls
therefore use ``curl_cffi`` with ``impersonate="chrome110"``. Tests inject an
``httpx`` client instead.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import quote

import httpx
from curl_cffi import requests as cffi_requests
from curl_cffi.requests import exceptions as cffi_exc

from app.cache import TTLCache
from app.errors import NotFoundError, RateLimitError, UpstreamError, UpstreamTimeout

logger = logging.getLogger("boligsiden.client")

DEFAULT_BASE_URL = "https://api.boligsiden.dk"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
ACCEPT = "application/json, text/plain, */*"
ORIGIN = "https://www.boligsiden.dk"
# Verified 2026-12-17: chrome120+ impersonation is challenged; chrome110 is not.
DEFAULT_IMPERSONATE = "chrome110"

SEARCH_PATH = "/search/addresses"
ADDRESS_PATH = "/addresses/{address_id}"


class BoligsidenClient:
    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 20.0,
        cache_ttl: float = 600.0,
        user_agent: str = DEFAULT_USER_AGENT,
        impersonate: str = DEFAULT_IMPERSONATE,
        http: httpx.Client | None = None,
        cache: TTLCache | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent
        self.cache = cache if cache is not None else TTLCache(cache_ttl)
        self._http = http
        self._session = None if http is not None else cffi_requests.Session(impersonate=impersonate)

    @classmethod
    def from_env(cls) -> BoligsidenClient:
        return cls(
            base_url=os.environ.get("BOLIGSIDEN_BASE_URL", DEFAULT_BASE_URL),
            timeout=float(os.environ.get("BOLIGSIDEN_TIMEOUT", os.environ.get("TINGLYSNING_TIMEOUT", "20"))),
            cache_ttl=float(os.environ.get("BOLIGSIDEN_CACHE_TTL", os.environ.get("TINGLYSNING_CACHE_TTL", "600"))),
            user_agent=os.environ.get("BOLIGSIDEN_USER_AGENT", DEFAULT_USER_AGENT),
            impersonate=os.environ.get("BOLIGSIDEN_IMPERSONATE", DEFAULT_IMPERSONATE),
        )

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    def search_addresses(
        self,
        *,
        roads: str,
        zip_code: str | None = None,
        city: str | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> dict[str, Any]:
        params = {
            "roads": roads,
            "per_page": str(per_page),
            "page": str(page),
            "sortBy": "address",
            "sortAscending": "true",
        }
        if zip_code:
            params["zipCodes"] = zip_code
        if city:
            params["cities"] = city
        return self._cached_get(SEARCH_PATH, params)

    def search_area(
        self,
        *,
        zip_code: str | None = None,
        city: str | None = None,
        roads: str | None = None,
        page: int = 1,
        per_page: int = 100,
    ) -> dict[str, Any]:
        """Search Boligsiden by postcode, city or street. Used by Deal-radar.

        ``/search/addresses`` honours ``zipCodes`` and ``cities`` without a
        street name. Coordinates on those rows are EPSG:4326 when present.
        """
        if not zip_code and not city and not roads:
            raise ValueError("search_area needs a postcode, city or street")
        params = {
            "per_page": str(per_page),
            "page": str(page),
            "sortBy": "address",
            "sortAscending": "true",
        }
        if roads:
            params["roads"] = roads
        if zip_code:
            params["zipCodes"] = zip_code
        if city:
            params["cities"] = city
        return self._cached_get(SEARCH_PATH, params)

    def get_address(self, address_id: str) -> dict[str, Any]:
        path = ADDRESS_PATH.format(address_id=quote(address_id, safe=""))
        return self._cached_get(path, {})

    def _cached_get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        key = _cache_key(path, params)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        payload = self._get_json(path, params)
        self.cache.set(key, payload)
        return payload

    def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            response = self._send(path, params)
        except httpx.TimeoutException as exc:
            raise UpstreamTimeout("Timed out calling api.boligsiden.dk") from exc
        except httpx.HTTPError as exc:
            raise UpstreamError("Could not reach api.boligsiden.dk") from exc
        except cffi_exc.Timeout as exc:
            raise UpstreamTimeout("Timed out calling api.boligsiden.dk") from exc
        except cffi_exc.RequestException as exc:
            raise UpstreamError("Could not reach api.boligsiden.dk") from exc
        logger.info("upstream GET %s -> %s", path, response.status_code)
        return self._read_json(response, path)

    def _send(self, path: str, params: dict[str, str]):
        url = self.base_url + path
        headers = self._headers()
        query = params or None
        if self._http is not None:
            return self._http.get(url, params=query, headers=headers, timeout=self.timeout)
        if self._session is None:
            raise UpstreamError("Boligsiden client is closed")
        return self._session.get(url, params=query, headers=headers, timeout=self.timeout)

    def _read_json(self, response: Any, path: str) -> dict[str, Any]:
        message = _error_message(response)
        if response.status_code == 404:
            raise NotFoundError(message or "Address was not found")
        if response.status_code == 429:
            raise RateLimitError(message or "api.boligsiden.dk rate limit reached")
        if response.status_code in (408, 504):
            raise UpstreamTimeout(message or f"api.boligsiden.dk returned HTTP {response.status_code}")
        if response.status_code >= 500:
            raise UpstreamError(message or f"api.boligsiden.dk returned HTTP {response.status_code}")
        if response.status_code >= 400:
            raise UpstreamError(message or f"api.boligsiden.dk returned HTTP {response.status_code}")
        if not response.content:
            raise UpstreamError("api.boligsiden.dk returned an empty body")
        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise UpstreamError(f"api.boligsiden.dk returned a non-JSON body for {path}") from exc
        if not isinstance(payload, dict):
            raise UpstreamError("api.boligsiden.dk returned an unexpected JSON payload")
        return payload

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": ACCEPT,
            "Origin": ORIGIN,
            "Referer": f"{ORIGIN}/",
        }


def _cache_key(path: str, params: dict[str, str]) -> str:
    parts = "&".join(f"{key}={params[key]}" for key in sorted(params))
    return f"boligsiden:{path}?{parts}"


def _error_message(response: Any) -> str:
    content_type = response.headers.get("content-type", "")
    if "json" not in content_type:
        return ""
    try:
        payload = response.json()
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    message = payload.get("message") or payload.get("detail")
    if message is None:
        return ""
    text = str(message).strip()
    return text

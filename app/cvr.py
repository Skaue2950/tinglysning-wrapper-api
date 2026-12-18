"""Public CVR lookup for company owners only.

The client calls CVR API (https://cvrapi.dk/api). Checked on 18 December 2026:

- No account and no API key. https://cvrapi.dk/documentation
- Terms (https://cvrapi.dk/terms, in force since 24 May 2019) allow copying
  and commercial use. They forbid charging specifically to display the data
  or to run a name search. This API does not do that.
- The same page documents 50 free lookups per IP per day (``QUOTA_EXCEEDED``).
- A descriptive User-Agent is required. A generic browser agent is rejected.
- Advertising-protected companies (``protected: true``) must be marked and
  must not be used for advertising. The flag is passed through.
- Official Datafordeler CVR and the Erhvervsstyrelsen system-to-system API
  need an account. They are not called, and this client does not sign up.
- CVRPerson is confidential and is not requested.

A private person's name is never sent here. The dossier decides that before
calling ``lookup_name``. One request is made per company name. Participants
are not looked up again. Production units (P-numbers) are not other companies.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.cache import TTLCache

CVR_URL = "https://cvrapi.dk/api"
CVR_DOC = "https://cvrapi.dk/documentation"
CVR_TERMS = "https://cvrapi.dk/terms"
CVR_SOURCE = "CVR via CVR API (cvrapi.dk). CVR is published by Erhvervsstyrelsen."
DEFAULT_USER_AGENT = "tinglysning-wrapper-api (ejendomsdossier; github.com/Skaue2950/tinglysning-wrapper-api)"

_COMPANY_MARK = re.compile(
    r"(?:"
    r"\b(a/s|aps|i/s|k/s|p/s|ivs|smba|amba|fmba)\b|"
    r"\b(aktieselskab|anpartsselskab|interessentskab|kommanditselskab|partnerselskab|iværksætterselskab|ivaerksaetterselskab)\b|"
    r"\b(?:andelsboligforening|ejerforening|boligforening|andelsforening|forening|stiftelse|fond)\w*\b|"
    r"\b(kommune|region)\b|"
    r"\b(selskab|holding)\b"
    r")",
    re.IGNORECASE,
)
_ESTATE = re.compile(r"^(boet efter|dødsbo|doedsbo)\b", re.IGNORECASE)
_CVR_NUMBER = re.compile(r"^\d{8}$")


@dataclass
class CvrLookup:
    status: str
    detail: str | None = None
    company: dict[str, Any] | None = None
    candidates: list[dict[str, str]] = field(default_factory=list)
    retrieved_at: str | None = None


class CvrClient:
    def __init__(
        self,
        *,
        base_url: str = CVR_URL,
        timeout: float = 20.0,
        user_agent: str = DEFAULT_USER_AGENT,
        http: httpx.Client | None = None,
        cache: TTLCache | None = None,
    ):
        self.base_url = base_url
        self.timeout = timeout
        self.user_agent = user_agent
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=True)
        self._owns_http = http is None
        self.cache = cache if cache is not None else TTLCache(600, max_items=128)

    @classmethod
    def from_env(cls) -> CvrClient:
        return cls(
            base_url=os.environ.get("CVR_API_URL", CVR_URL),
            timeout=float(os.environ.get("CVR_TIMEOUT", "20")),
            user_agent=os.environ.get("CVR_USER_AGENT", DEFAULT_USER_AGENT),
        )

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def lookup_name(self, name: str, *, retrieved_at: str) -> CvrLookup:
        cleaned = " ".join(name.split())
        if _CVR_NUMBER.fullmatch(cleaned):
            params = {"vat": cleaned, "country": "dk", "format": "json"}
        else:
            params = {"name": cleaned, "country": "dk", "format": "json", "list": "1"}
        cache_key = "cvr:" + "&".join(f"{key}={params[key]}" for key in sorted(params))
        cached = self.cache.get(cache_key)
        if isinstance(cached, dict):
            lookup = CvrLookup(**cached)
            lookup.retrieved_at = retrieved_at
            return lookup
        lookup = self._fetch(params, retrieved_at)
        self.cache.set(
            cache_key,
            {
                "status": lookup.status,
                "detail": lookup.detail,
                "company": lookup.company,
                "candidates": lookup.candidates,
                "retrieved_at": lookup.retrieved_at,
            },
        )
        return lookup

    def _fetch(self, params: dict[str, str], retrieved_at: str) -> CvrLookup:
        try:
            response = self._http.get(
                self.base_url,
                params=params,
                headers={"User-Agent": self.user_agent, "Accept": "application/json"},
                timeout=self.timeout,
            )
        except httpx.HTTPError:
            return CvrLookup(status="error", detail="CVR API could not be reached.", retrieved_at=retrieved_at)
        if response.status_code in {429, 403}:
            code = _error_code(response)
            if code in {"QUOTA_EXCEEDED", "BANNED", "FORBIDDEN"} or response.status_code == 429:
                return CvrLookup(
                    status="rate_limited",
                    detail="CVR API daily limit reached (50 lookups per IP on the free tier). No company data was invented.",
                    retrieved_at=retrieved_at,
                )
        if response.status_code >= 400:
            code = _error_code(response)
            if code == "INVALID_UA":
                return CvrLookup(status="unavailable", detail="CVR API rejected the User-Agent.", retrieved_at=retrieved_at)
            return CvrLookup(status="error", detail=f"CVR API returned HTTP {response.status_code}.", retrieved_at=retrieved_at)
        try:
            payload = response.json()
        except ValueError:
            return CvrLookup(status="error", detail="CVR API did not return JSON.", retrieved_at=retrieved_at)
        code = payload.get("error") if isinstance(payload, dict) else None
        if code == "NOT_FOUND":
            return CvrLookup(status="not_found", detail="CVR API found no company for that name.", retrieved_at=retrieved_at)
        if code == "QUOTA_EXCEEDED":
            return CvrLookup(
                status="rate_limited",
                detail="CVR API daily limit reached (50 lookups per IP on the free tier). No company data was invented.",
                retrieved_at=retrieved_at,
            )
        if code:
            return CvrLookup(status="error", detail=f"CVR API returned {code}.", retrieved_at=retrieved_at)
        companies = _companies(payload)
        if not companies:
            return CvrLookup(status="not_found", detail="CVR API returned no company.", retrieved_at=retrieved_at)
        query_name = params.get("name")
        if query_name:
            exact = [company for company in companies if normalize_company_name(str(company.get("name") or "")) == normalize_company_name(query_name)]
        else:
            exact = companies
        if not exact:
            return CvrLookup(
                status="not_found",
                detail="CVR API returned companies, but none had this exact name. No other company was substituted.",
                retrieved_at=retrieved_at,
            )
        if len(exact) > 1:
            return CvrLookup(
                status="ambiguous",
                detail="More than one CVR company has this exact name. None was selected.",
                candidates=[_candidate(company) for company in exact],
                retrieved_at=retrieved_at,
            )
        return CvrLookup(status="ok", company=exact[0], retrieved_at=retrieved_at)


def owner_kind(name: str | None) -> str:
    """Return ``company`` or ``private_person``.

    Only a legal-form word or an 8-digit CVR number is a company. A personal
    name, including an estate (``Boet efter``), is private. Ambiguous names
    stay private so they are not sent to CVR.
    """
    text = " ".join((name or "").split())
    if not text:
        return "private_person"
    if _ESTATE.match(text):
        return "private_person"
    if _CVR_NUMBER.fullmatch(text):
        return "company"
    if _COMPANY_MARK.search(text):
        return "company"
    return "private_person"


def normalize_company_name(name: str) -> str:
    text = name.casefold().strip()
    text = text.replace(".", "")
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s+", " ", text)
    return text


def _companies(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    if isinstance(payload.get("companies"), list):
        return [item for item in payload["companies"] if isinstance(item, dict)]
    if payload.get("vat") is not None or payload.get("name"):
        return [payload]
    return []


def _candidate(company: dict[str, Any]) -> dict[str, str]:
    vat = company.get("vat")
    return {"cvr_nummer": "" if vat is None else str(vat), "name": str(company.get("name") or "")}


def _error_code(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("error"), str):
        return payload["error"]
    return None

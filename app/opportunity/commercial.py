"""Optional commercial parcel provider.

Nothing is called unless both a base URL and an API key are set. The provider
is not a fallback for public registers: its values stay under its own source
name, and a failed call does not invent parcels.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class CommercialPage:
    source_id: str = "commercial"
    status: str = "not_configured"
    name: str = "commercial"
    source_url: str | None = None
    retrieved_at: str | None = None
    parcels: list[dict[str, Any]] = field(default_factory=list)
    detail: str | None = "No commercial provider is configured."


class CommercialClient:
    def __init__(self, *, base_url: str | None, api_key: str | None, name: str = "commercial", timeout: float = 20.0, user_agent: str, http: httpx.Client | None = None):
        self.base_url = (base_url or "").rstrip("/") or None
        self.api_key = api_key or None
        self.name = name or "commercial"
        self.timeout = timeout
        self.user_agent = user_agent
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=True)
        self._owns_http = http is None

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def search(self, west: float, south: float, east: float, north: float, limit: int) -> CommercialPage:
        if not self.configured:
            return CommercialPage()
        assert self.base_url and self.api_key
        url = f"{self.base_url}/parcels"
        try:
            response = self._http.get(
                url,
                params={"west": west, "south": south, "east": east, "north": north, "limit": limit},
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            return CommercialPage(
                status="error",
                name=self.name,
                source_url=self.base_url,
                detail=f"Commercial provider request failed: {exc.__class__.__name__}.",
            )
        if response.status_code in {401, 403}:
            return CommercialPage(
                status="unauthorized",
                name=self.name,
                source_url=self.base_url,
                detail=f"Commercial provider rejected the API key (HTTP {response.status_code}).",
            )
        if response.status_code != 200:
            return CommercialPage(
                status="error",
                name=self.name,
                source_url=self.base_url,
                detail=f"Commercial provider returned HTTP {response.status_code}.",
            )
        try:
            payload = response.json()
        except ValueError:
            return CommercialPage(status="error", name=self.name, source_url=self.base_url, detail="Commercial provider did not return JSON.")
        parcels = payload.get("parcels") if isinstance(payload, dict) else None
        if not isinstance(parcels, list):
            return CommercialPage(
                status="error",
                name=self.name,
                source_url=self.base_url,
                detail="Commercial provider JSON has no parcels list. No parcels were added.",
            )
        cleaned = [item for item in parcels if isinstance(item, dict)]
        stamp = payload.get("retrieved_at") if isinstance(payload.get("retrieved_at"), str) else None
        return CommercialPage(
            status="ok",
            name=self.name,
            source_url=self.base_url,
            retrieved_at=stamp,
            parcels=cleaned,
            detail=None,
        )

"""Datafordeler clients for Matriklen and BBR.

Both calls are skipped when DATAFORDELER_API_KEY is unset. A missing key is
reported as credentials_required. It is not replaced with parcels or floor areas.

The Matrikel request follows the published Matriklen2 example: type
mat:Jordstykke_Gaeldende and a bounding box in EPSG:25832. The BBR request
follows the entity WFS bbox example. Field names that come back are read only
when they match the grunddatamodel. Live responses were not available from
this environment because the key is not configured.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger("tinglysning.datafordeler")

MAT_URL = "https://wfs.datafordeler.dk/MATRIKLEN2/MatGaeldendeOgForeloebigWFS/1.0.0/WFS"
MAT_TYPE = "mat:Jordstykke_Gaeldende"
MAT_DOC = "https://datafordeler.dk/dataoversigt/matriklen-mat/matriklen2-gaeldende-og-foreloebig-wfs/"
BBR_URL = "https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS"
BBR_TYPE = "bygning_current"
BBR_DOC = "https://datafordeler.dk/dataoversigt/bygnings-og-boligregistret-bbr/bbr-wfs-entiteter/"
MAT_LICENCE = "CC BY 4.0, Geodatastyrelsen, Matriklen. Credit Geodatastyrelsen."
BBR_LICENCE = (
    "BBR terms on the Datafordeler service page: do not imply official endorsement; "
    "property records can be personal data. A CC BY statement was not on that page."
)

_SECRET = re.compile(r"(apikey|apiKey|token|password|username)=([^&]+)", re.IGNORECASE)


@dataclass
class CadastreFeature:
    feature_id: str
    properties: dict[str, Any]
    geometry: dict[str, Any] | None
    retrieved_at: str
    source: str
    source_url: str


@dataclass
class CadastrePage:
    source_id: str
    status: str
    documentation_url: str
    licence: str
    retrieved_at: str | None = None
    features: list[CadastreFeature] = field(default_factory=list)
    matched: int | None = None
    truncated: bool = False
    detail: str | None = None


class DatafordelerClient:
    def __init__(
        self,
        *,
        api_key: str | None,
        mat_url: str = MAT_URL,
        mat_type: str = MAT_TYPE,
        bbr_url: str = BBR_URL,
        bbr_type: str = BBR_TYPE,
        timeout: float = 30.0,
        user_agent: str,
        http: httpx.Client | None = None,
    ):
        self.api_key = api_key or None
        self.mat_url = mat_url
        self.mat_type = mat_type
        self.bbr_url = bbr_url
        self.bbr_type = bbr_type
        self.timeout = timeout
        self.user_agent = user_agent
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=True)
        self._owns_http = http is None

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def parcels(self, bbox: tuple[float, float, float, float], limit: int) -> CadastrePage:
        if not self.api_key:
            return CadastrePage(
                source_id="datafordeler_matrikel",
                status="credentials_required",
                documentation_url=MAT_DOC,
                licence=MAT_LICENCE,
                detail="Set DATAFORDELER_API_KEY. Matrikel is not queried without it.",
            )
        minx, miny, maxx, maxy = bbox
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": self.mat_type,
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "count": str(limit),
            "bbox": f"{minx},{miny},{maxx},{maxy},urn:ogc:def:crs:EPSG::25832",
            "apikey": self.api_key,
        }
        return self._collect("datafordeler_matrikel", self.mat_url, params, MAT_DOC, MAT_LICENCE, "Matriklen2 WFS Jordstykke_Gaeldende")

    def buildings(self, bbox: tuple[float, float, float, float], limit: int) -> CadastrePage:
        if not self.api_key:
            return CadastrePage(
                source_id="datafordeler_bbr",
                status="credentials_required",
                documentation_url=BBR_DOC,
                licence=BBR_LICENCE,
                detail="Set DATAFORDELER_API_KEY. BBR is not queried without it.",
            )
        minx, miny, maxx, maxy = bbox
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeName": self.bbr_type,
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "count": str(limit),
            "bbox": f"{round(minx)},{round(miny)},{round(maxx)},{round(maxy)}",
            "apikey": self.api_key,
        }
        return self._collect("datafordeler_bbr", self.bbr_url, params, BBR_DOC, BBR_LICENCE, "BBR WFS bygning_current")

    def _collect(self, source_id: str, url: str, params: dict[str, str], doc: str, licence: str, source: str) -> CadastrePage:
        try:
            response = self._http.get(
                url,
                params=params,
                headers={"User-Agent": self.user_agent, "Accept": "application/json"},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            logger.info("%s request failed: %s", source_id, exc.__class__.__name__)
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} request failed: {exc.__class__.__name__}.",
            )
        if response.status_code in {401, 403}:
            return CadastrePage(
                source_id=source_id,
                status="unauthorized",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} rejected the API key (HTTP {response.status_code}).",
            )
        if response.status_code != 200:
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} returned HTTP {response.status_code}. {redact(response.text[:240])}",
            )
        try:
            payload = response.json()
        except ValueError:
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} did not return JSON.",
            )
        if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} did not return a FeatureCollection. {redact(str(payload)[:240])}",
            )
        stamp = payload.get("timeStamp") if isinstance(payload.get("timeStamp"), str) else None
        raw_features = payload.get("features") if isinstance(payload.get("features"), list) else []
        features = []
        for raw in raw_features:
            if not isinstance(raw, dict):
                continue
            properties = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
            geometry = raw.get("geometry") if isinstance(raw.get("geometry"), dict) else None
            features.append(
                CadastreFeature(
                    feature_id=str(raw.get("id") or ""),
                    properties=properties,
                    geometry=geometry,
                    retrieved_at=stamp or "",
                    source=source,
                    source_url=url,
                )
            )
        matched = payload.get("numberMatched") if isinstance(payload.get("numberMatched"), int) else None
        limit = int(params.get("count") or len(features) or 0)
        truncated = bool(matched is not None and (matched > len(features) or matched > limit))
        return CadastrePage(
            source_id=source_id,
            status="ok",
            documentation_url=doc,
            licence=licence,
            retrieved_at=stamp,
            features=features,
            matched=matched,
            truncated=truncated,
        )


def redact(text: str) -> str:
    return _SECRET.sub(r"\1=redacted", text)


def prop(properties: dict[str, Any], *names: str) -> Any:
    """Read the first present property, ignoring case, underscores and a mat: prefix."""
    wanted = {_norm(name) for name in names}
    for key, value in properties.items():
        if _norm(str(key)) in wanted and value is not None:
            return value
    return None


def _norm(name: str) -> str:
    return name.lower().replace("_", "").replace(":", "")

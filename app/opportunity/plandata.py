"""Plandata.dk WFS client.

The geographic filter and, when a search asks for one, the attribute filter
are sent as CQL. Coordinates in that CQL are EPSG:25832 metres. A lon/lat
BBOX filter was tried on 18 December 2026 and matched nothing; the same window
in EPSG:25832 matched the municipal frames around Hørsholm.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
import httpx

from app.errors import UpstreamError
from app.opportunity.geo import polygons_from_geojson

logger = logging.getLogger("tinglysning.plandata")

WFS_URL = "https://geoserver.plandata.dk/geoserver/wfs"
DOC_URL = "https://www.plandata.dk/webservices/introduktion-til-webservices/wfs"
LICENCE = "CC BY 4.0 (Plandata.dk webservices page, municipal planning layers and layers owned by Plan- og Landdistriktsstyrelsen)"

MUNICIPAL_FRAME = "pdk:theme_pdk_kommuneplanramme_alle_vedtaget_v"
LOCAL_SUBAREA = "pdk:theme_pdk_lokalplandelomraade_vedtaget"
ZONE = "pdk:theme_pdk_zonekort_v"

FRAME_FIELDS = (
    "planid,plannavn,plannr,anvgen,bebygpct,bebygpctaf,bebygpctar,maxetager,"
    "maxbygnhjd,iomfangreg,fzone,komnr,datoikraft,distrikt,geometri"
)
LOCAL_FIELDS = (
    "planid,lp_plannavn,lp_plannr,delnr,anvgen,bebygpct,bebygpctaf,minuds,"
    "udsbefor,iudstykreg,iomfangreg,zone,zonestatus,komnr,datoikraft,geometri"
)
ZONE_FIELDS = "planid,komnr,zone,zonestatus,kommunenavn,datoopdt,geometri"


@dataclass
class MapFeature:
    source_id: str
    source: str
    source_url: str
    documentation_url: str
    licence: str
    retrieved_at: str
    feature_id: str
    properties: dict[str, Any]
    polygons: list
    geometry: dict[str, Any] | None


@dataclass
class FeaturePage:
    source_id: str
    source: str
    source_url: str
    documentation_url: str
    licence: str
    retrieved_at: str
    features: list[MapFeature] = field(default_factory=list)
    matched: int | None = None
    truncated: bool = False


class PlandataClient:
    def __init__(self, *, base_url: str = WFS_URL, timeout: float = 30.0, user_agent: str, http: httpx.Client | None = None):
        self.base_url = base_url
        self.timeout = timeout
        self.user_agent = user_agent
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=True)
        self._owns_http = http is None

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def municipal_frames(self, bbox: tuple[float, float, float, float], limit: int, attribute_cql: str | None) -> FeaturePage:
        return self._features(MUNICIPAL_FRAME, "plandata_kommuneplanramme", FRAME_FIELDS, bbox, limit, attribute_cql)

    def local_subareas(self, bbox: tuple[float, float, float, float], limit: int, attribute_cql: str | None) -> FeaturePage:
        return self._features(LOCAL_SUBAREA, "plandata_lokalplan", LOCAL_FIELDS, bbox, limit, attribute_cql)

    def zones(self, bbox: tuple[float, float, float, float], limit: int) -> FeaturePage:
        return self._features(ZONE, "plandata_zonekort", ZONE_FIELDS, bbox, limit, None)

    def _features(
        self,
        type_name: str,
        source_id: str,
        properties: str,
        bbox: tuple[float, float, float, float],
        limit: int,
        attribute_cql: str | None,
    ) -> FeaturePage:
        minx, miny, maxx, maxy = bbox
        cql = f"BBOX(geometri,{round(minx)},{round(miny)},{round(maxx)},{round(maxy)})"
        if attribute_cql:
            cql = f"{cql} AND ({attribute_cql})"
        params = {
            "service": "WFS",
            "version": "1.1.0",
            "request": "GetFeature",
            "typeName": type_name,
            "outputFormat": "json",
            "srsName": "EPSG:4326",
            "maxFeatures": str(limit),
            "CQL_FILTER": cql,
            "propertyName": properties,
        }
        payload = self._get(params)
        return parse_feature_collection(
            payload,
            source_id=source_id,
            source=f"Plandata.dk WFS {type_name}",
            source_url=self.base_url,
            limit=limit,
        )

    def _request_timeout(self) -> httpx.Timeout:
        read = float(self.timeout)
        connect = min(10.0, read)
        return httpx.Timeout(connect=connect, read=read, write=read, pool=connect)

    def _get(self, params: dict[str, str]) -> dict[str, Any]:
        # One retry covers a transient stall. A host that accepts TCP and then
        # sends nothing still fails; the empty map is not filled in.
        response = None
        last_timeout: httpx.TimeoutException | None = None
        for attempt in range(2):
            try:
                response = self._http.get(
                    self.base_url,
                    params=params,
                    headers={"User-Agent": self.user_agent, "Accept": "application/json, text/plain, */*"},
                    timeout=self._request_timeout(),
                )
                last_timeout = None
                break
            except httpx.TimeoutException as exc:
                last_timeout = exc
                if attempt == 0:
                    continue
            except httpx.HTTPError as exc:
                raise UpstreamError(f"Plandata.dk WFS request failed: {exc.__class__.__name__}") from exc
        if last_timeout is not None or response is None:
            kind = last_timeout.__class__.__name__ if last_timeout is not None else "Timeout"
            raise UpstreamError(
                f"Plandata.dk WFS timed out ({kind}) at {self.base_url}. "
                "The documented GetFeature request was sent twice. No plan features were substituted."
            )
        if response.status_code != 200:
            raise UpstreamError(f"Plandata.dk WFS returned HTTP {response.status_code}.")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("Plandata.dk WFS did not return JSON.") from exc
        if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
            detail = _exception_text(payload)
            raise UpstreamError(f"Plandata.dk WFS did not return features. {detail}".strip())
        return payload


def parse_feature_collection(payload: dict[str, Any], *, source_id: str, source: str, source_url: str, limit: int) -> FeaturePage:
    stamp = payload.get("timeStamp")
    retrieved_at = stamp if isinstance(stamp, str) and stamp else ""
    raw_features = payload.get("features")
    if not isinstance(raw_features, list):
        raw_features = []
    features = []
    for raw in raw_features:
        if not isinstance(raw, dict):
            continue
        properties = raw.get("properties") if isinstance(raw.get("properties"), dict) else {}
        geometry = raw.get("geometry") if isinstance(raw.get("geometry"), dict) else None
        if geometry is None and isinstance(properties.get("geometri"), dict):
            geometry = properties["geometri"]
        features.append(
            MapFeature(
                source_id=source_id,
                source=source,
                source_url=source_url,
                documentation_url=DOC_URL,
                licence=LICENCE,
                retrieved_at=retrieved_at,
                feature_id=str(raw.get("id") or properties.get("planid") or ""),
                properties=properties,
                polygons=polygons_from_geojson(geometry),
                geometry=geometry,
            )
        )
    matched = payload.get("numberMatched")
    if not isinstance(matched, int):
        matched = payload.get("totalFeatures") if isinstance(payload.get("totalFeatures"), int) else None
    truncated = bool(matched is not None and matched > len(features)) or len(features) >= limit and matched is None
    if matched is not None and matched > limit:
        truncated = True
    return FeaturePage(
        source_id=source_id,
        source=source,
        source_url=source_url,
        documentation_url=DOC_URL,
        licence=LICENCE,
        retrieved_at=retrieved_at,
        features=features,
        matched=matched,
        truncated=truncated,
    )


def _exception_text(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("exceptions", "exception", "message", "detail"):
            value = payload.get(key)
            if value:
                return str(value)[:300]
    text = str(payload)
    return text[:300]


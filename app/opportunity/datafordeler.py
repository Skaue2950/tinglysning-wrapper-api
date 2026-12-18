"""Datafordeler clients for Matriklen and BBR.

Both calls are skipped when DATAFORDELER_API_KEY is unset. A missing key is
reported as credentials_required. It is not replaced with parcels or floor areas.

Matriklen2 follows the service-page GetFeature example: ``typeNames``
``mat:Jordstykke_Gaeldende``, ``srsName=urn:ogc:def:crs:EPSG::25832`` and a
bbox in that CRS. BBR follows the entity-WFS bbox example: ``typeName``
``bygning_current`` and ``bbox=minx,miny,maxx,maxy`` in EPSG:25832, with no
``srsName``. The entity guide's default CRS is EPSG:25832. Sending
``srsName=EPSG:4326`` beside a metre bbox asks some servers to read the box as
degrees and return no buildings.

Matriklen2 GetCapabilities lists only ``gml32`` and
``application/gml+xml; version=3.2``. ``outputFormat=application/json`` is
HTTP 400 on that service, so parcels are requested as ``gml32``. BBR accepts
``application/json`` and still uses it. GML coordinates are read as
EPSG:25832 easting/northing. A pair that is northing then easting is swapped
so it matches the address point. The API key is read from the environment by
the caller and is redacted from any error text.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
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
# One GetFeature page. The client follows startIndex until numberMatched is
# reached. 5000 stays under the documented WFS count ceiling of 10000.
PAGE_CAP = 5000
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
            "startIndex": "0",
            "count": str(limit),
            "outputFormat": "gml32",
            "srsName": "urn:ogc:def:crs:EPSG::25832",
            "bbox": f"{minx},{miny},{maxx},{maxy},urn:ogc:def:crs:EPSG::25832",
            "apikey": self.api_key,
        }
        return self._collect(
            "datafordeler_matrikel",
            self.mat_url,
            params,
            MAT_DOC,
            MAT_LICENCE,
            "Matriklen2 WFS Jordstykke_Gaeldende",
            accept="application/gml+xml, application/xml, text/xml, */*",
        )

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
            "count": str(limit),
            "bbox": f"{round(minx)},{round(miny)},{round(maxx)},{round(maxy)}",
            "apikey": self.api_key,
        }
        return self._collect(
            "datafordeler_bbr",
            self.bbr_url,
            params,
            BBR_DOC,
            BBR_LICENCE,
            "BBR WFS bygning_current",
            accept="application/json",
        )

    def _collect(self, source_id: str, url: str, params: dict[str, str], doc: str, licence: str, source: str, accept: str) -> CadastrePage:
        page_size = max(1, min(int(params.get("count") or 100), 1000))
        features: list[CadastreFeature] = []
        seen: set[str] = set()
        matched: int | None = None
        stamp: str | None = None
        start = 0
        while start < PAGE_CAP:
            page_params = dict(params)
            page_params["startIndex"] = str(start)
            page_params["count"] = str(min(page_size, PAGE_CAP - start))
            page = self._fetch_page(source_id, url, page_params, doc, licence, source, accept)
            if page.status != "ok":
                if features:
                    return CadastrePage(
                        source_id=source_id,
                        status="error",
                        documentation_url=doc,
                        licence=licence,
                        retrieved_at=stamp,
                        features=features,
                        matched=matched,
                        truncated=True,
                        detail=page.detail,
                    )
                return page
            fresh = []
            for feature in page.features:
                key = feature.feature_id or _feature_key(feature)
                if key in seen:
                    continue
                seen.add(key)
                fresh.append(feature)
            if page.features and not fresh:
                break
            features.extend(fresh)
            stamp = stamp or page.retrieved_at
            if page.matched is not None:
                matched = page.matched
            if not page.features or not fresh:
                break
            if matched is not None and len(features) >= matched:
                break
            if len(page.features) < int(page_params["count"]):
                break
            start += len(page.features)
        truncated = bool(matched is not None and len(features) < matched) or len(features) >= PAGE_CAP and (matched is None or matched > len(features))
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

    def _fetch_page(self, source_id: str, url: str, params: dict[str, str], doc: str, licence: str, source: str, accept: str) -> CadastrePage:
        try:
            response = self._http.get(
                url,
                params=params,
                headers={"User-Agent": self.user_agent, "Accept": accept},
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
                detail=_auth_detail(source, response.status_code, response.text, self.api_key),
            )
        if response.status_code != 200:
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} returned HTTP {response.status_code}. {redact(response.text[:240], self.api_key)}",
            )
        payload, parse_error = read_feature_payload(response, self.api_key)
        if parse_error or not isinstance(payload, dict):
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=parse_error or f"{source} did not return a feature collection.",
            )
        if payload.get("type") == "ExceptionReport":
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} returned an exception. {redact(str(payload.get('detail') or '')[:240], self.api_key)}",
            )
        if payload.get("type") != "FeatureCollection":
            return CadastrePage(
                source_id=source_id,
                status="error",
                documentation_url=doc,
                licence=licence,
                detail=f"{source} did not return a FeatureCollection. {redact(str(payload)[:240], self.api_key)}",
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
        return CadastrePage(
            source_id=source_id,
            status="ok",
            documentation_url=doc,
            licence=licence,
            retrieved_at=stamp,
            features=features,
            matched=_matched_count(payload.get("numberMatched")),
            truncated=False,
        )


def _feature_key(feature: CadastreFeature) -> str:
    marker = feature.properties.get("matrikelnummer") or feature.properties.get("id_lokalId") or ""
    return f"{marker}:{feature.geometry}"


def redact(text: str, secret: str | None = None) -> str:
    cleaned = _SECRET.sub(r"\1=redacted", text or "")
    if secret:
        cleaned = cleaned.replace(secret, "redacted")
    return cleaned


def _auth_detail(source: str, status_code: int, body: str, secret: str | None) -> str:
    """Describe a rejected key without copying the key into the message."""
    folded = redact(body, secret).casefold()
    propagating = "unrecognized" in folded or "15 minute" in folded or "15 minut" in folded
    extra = ""
    if propagating:
        extra = " A newly created Datafordeler key can stay unrecognised for at least 15 minutes. No parcels or buildings were substituted."
    return f"{source} rejected the API key (HTTP {status_code}).{extra}"


def _matched_count(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def read_feature_payload(response: httpx.Response, secret: str | None = None) -> tuple[dict[str, Any] | None, str | None]:
    """Read a WFS body as a FeatureCollection dict, accepting GeoJSON or GML."""
    text = response.text or ""
    stripped = text.lstrip()
    content_type = response.headers.get("content-type", "").lower()
    if "json" in content_type or stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = response.json()
        except ValueError:
            return None, "The WFS response was not valid JSON."
        if not isinstance(payload, dict):
            return None, "The WFS response was not a JSON object."
        return payload, None
    if stripped.startswith("<"):
        try:
            return gml_feature_collection(text), None
        except ET.ParseError:
            return None, "The WFS response was XML that could not be parsed."
    return None, f"The WFS response was neither JSON nor GML. {redact(stripped[:120], secret)}"


def prop(properties: dict[str, Any], *names: str) -> Any:
    """Read the first present property, ignoring case, underscores and a mat: prefix."""
    wanted = {_norm(name) for name in names}
    for key, value in properties.items():
        if _norm(str(key)) in wanted and value is not None:
            return value
    return None


def _norm(name: str) -> str:
    return name.lower().replace("_", "").replace(":", "")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if tag else ""


def gml_feature_collection(xml_text: str) -> dict[str, Any]:
    """Turn a WFS 2.0 GML FeatureCollection into a GeoJSON-shaped dict.

    The composed Matriklen2 example omits ``outputFormat`` and therefore returns
    GML 3.2. Nested text fields are copied up one level so ``BFEnummer`` inside
    a related element is still visible to the parcel parser.
    """
    root = ET.fromstring(xml_text)
    root_name = _local(root.tag)
    if root_name in {"ExceptionReport", "ServiceExceptionReport", "Exception"}:
        detail = " ".join(part.strip() for part in root.itertext() if part.strip())
        return {"type": "ExceptionReport", "detail": detail[:500]}
    matched = None
    for key, value in root.attrib.items():
        if _local(key) == "numberMatched":
            matched = _matched_count(value)
    features = []
    for child in list(root):
        if _local(child.tag) not in {"member", "featureMember"}:
            continue
        feature_el = next((item for item in list(child) if isinstance(item.tag, str)), None)
        if feature_el is None:
            continue
        properties, geometry = _gml_feature(feature_el)
        feature_id = ""
        for key, value in feature_el.attrib.items():
            if _local(key) in {"id", "fid"}:
                feature_id = value
                break
        features.append({"type": "Feature", "id": feature_id, "properties": properties, "geometry": geometry})
    payload: dict[str, Any] = {"type": "FeatureCollection", "features": features}
    if matched is not None:
        payload["numberMatched"] = matched
    return payload


def _gml_feature(element: ET.Element) -> tuple[dict[str, Any], dict[str, Any] | None]:
    properties: dict[str, Any] = {}
    geometry = None
    for child in list(element):
        name = _local(child.tag)
        nested_geometry = _gml_geometry(child)
        if nested_geometry is not None and geometry is None:
            geometry = nested_geometry
            continue
        if list(child):
            nested: dict[str, Any] = {}
            for grandchild in list(child):
                text = (grandchild.text or "").strip()
                if text and not list(grandchild):
                    nested[_local(grandchild.tag)] = text
                grand_geometry = _gml_geometry(grandchild)
                if grand_geometry is not None and geometry is None:
                    geometry = grand_geometry
            if nested:
                properties[name] = nested
                for key, value in nested.items():
                    properties.setdefault(key, value)
            continue
        text = (child.text or "").strip()
        if text:
            properties[name] = text
    return properties, geometry


def _gml_geometry(element: ET.Element) -> dict[str, Any] | None:
    kind = _local(element.tag)
    if kind == "Point":
        coords = _gml_positions(element)
        if coords:
            return {"type": "Point", "coordinates": coords[0]}
        return None
    if kind in {"Polygon", "PolygonPatch"}:
        rings = _gml_rings(element)
        if rings:
            return {"type": "Polygon", "coordinates": rings}
        return None
    if kind in {"MultiSurface", "MultiPolygon", "Surface"}:
        polygons = []
        for node in element.iter():
            if node is element or _local(node.tag) not in {"Polygon", "PolygonPatch"}:
                continue
            polygon = _gml_geometry(node)
            if polygon and polygon.get("type") == "Polygon":
                polygons.append(polygon["coordinates"])
        if polygons:
            return {"type": "MultiPolygon", "coordinates": polygons} if len(polygons) > 1 else {"type": "Polygon", "coordinates": polygons[0]}
    for child in list(element):
        found = _gml_geometry(child)
        if found is not None:
            return found
    return None


def _gml_rings(element: ET.Element) -> list[list[list[float]]]:
    rings = []
    for ring_name in ("exterior", "interior"):
        for node in element.iter():
            if _local(node.tag) != ring_name:
                continue
            positions = _gml_positions(node)
            if len(positions) >= 4:
                rings.append(positions)
    return rings


def _gml_positions(element: ET.Element) -> list[list[float]]:
    dimension = _srs_dimension(element)
    positions: list[list[float]] = []
    for node in element.iter():
        name = _local(node.tag)
        text = (node.text or "").strip()
        if not text or name not in {"pos", "posList", "coordinates"}:
            continue
        numbers = _floats(text.replace(",", " "))
        width = 2 if name == "pos" else _pair_width(numbers, node.attrib.get("srsDimension") or dimension)
        if name == "pos":
            if len(numbers) >= 2:
                positions.append(_orient_pair(numbers[0], numbers[1]))
            continue
        for index in range(0, len(numbers) - width + 1, width):
            positions.append(_orient_pair(numbers[index], numbers[index + 1]))
    return positions


def _srs_dimension(element: ET.Element) -> str | None:
    for node in element.iter():
        dimension = node.attrib.get("srsDimension")
        if dimension:
            return dimension
    return None


def _pair_width(numbers: list[float], dimension: str | None) -> int:
    if dimension == "3":
        return 3
    if dimension == "2" or len(numbers) < 6 or len(numbers) % 3 != 0:
        return 2
    heights = numbers[2::3]
    others = [value for index, value in enumerate(numbers) if index % 3 != 2]
    if heights and all(abs(height) < 1000 for height in heights) and any(abs(value) > 1000 for value in others):
        return 3
    return 2


def _orient_pair(first: float, second: float) -> list[float]:
    """Return EPSG:25832 easting, northing.

    A geographic pair is left as longitude, latitude. In Denmark a projected
    easting is below 1_000_000 and a northing is above it. GML that emits
    northing first is swapped. A correct easting/northing pair is kept.
    """
    if abs(first) <= 180 and abs(second) <= 90:
        return [first, second]
    if first > 1_000_000 and second < 1_000_000:
        return [second, first]
    return [first, second]


def _floats(text: str) -> list[float]:
    values = []
    for item in text.split():
        try:
            values.append(float(item))
        except ValueError:
            continue
    return values

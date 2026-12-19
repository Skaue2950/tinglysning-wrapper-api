"""Official Danish area and address lookups used by Deal-radar.

DAWA (`dawa.aws.dk`) closed on 1 October 2026. The official replacements used
here are:

- Dataforsyningen's DAWA-compatible REST, which now answers 401 without a key
- Datafordeler DAGI GraphQL for postcode polygons, with ``DATAFORDELER_API_KEY``
- Klimadatastyrelsen's Adressevælger, the official DAWA autocomplete replacement
- DAR GraphQL reverse lookup of a parcel point, with the same Datafordeler key

A missing key is reported. It is not replaced with a guessed bounding box.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.cache import TTLCache
from app.opportunity.geo import inverse

logger = logging.getLogger("tinglysning.radar.geoaddr")

DATAFORSYNINGEN_URL = "https://api.dataforsyningen.dk"
ADRESSEVAELGER_URL = "https://adressevaelger.dk"
# Klimadatastyrelsen currently recommends this placeholder token. It is not a secret.
DEFAULT_ADRESSEVAELGER_TOKEN = "adressevaelger123"
DAGI_GRAPHQL = "https://graphql.datafordeler.dk/DAGI/v2"
DAR_GRAPHQL = "https://graphql.datafordeler.dk/DAR/v3"
DAR_GRAPHQL_FALLBACKS = (
    "https://graphql.datafordeler.dk/DAR/v3",
    "https://graphql.datafordeler.dk/DAR/v2",
    "https://graphql.datafordeler.dk/DAR/v1",
)
USER_AGENT = "tinglysning-api/1.3 (deal-radar area lookup)"

_SECRET = re.compile(r"(apikey|apiKey|token|password|username)=([^&]+)", re.IGNORECASE)
_WKT_NUMBERS = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class GeoHit:
    label: str
    west: float
    south: float
    east: float
    north: float
    source: str
    source_url: str
    retrieved_at: str
    confidence: str = "reported"
    kind: str = "place"
    note: str | None = None
    points: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class AddressHit:
    address: str
    lon: float | None = None
    lat: float | None = None
    husnummer_id: str | None = None
    source: str = "DAR"
    retrieved_at: str | None = None


class GeoAddressClient:
    def __init__(
        self,
        *,
        datafordeler_key: str | None = None,
        dataforsyningen_token: str | None = None,
        adressevaelger_token: str = DEFAULT_ADRESSEVAELGER_TOKEN,
        timeout: float = 20.0,
        user_agent: str = USER_AGENT,
        http: httpx.Client | None = None,
        cache: TTLCache | None = None,
        dataforsyningen_url: str = DATAFORSYNINGEN_URL,
        adressevaelger_url: str = ADRESSEVAELGER_URL,
        dagi_url: str = DAGI_GRAPHQL,
        dar_url: str = DAR_GRAPHQL,
    ):
        self.datafordeler_key = datafordeler_key or None
        self.dataforsyningen_token = dataforsyningen_token or datafordeler_key or None
        self.adressevaelger_token = adressevaelger_token
        self.timeout = timeout
        self.user_agent = user_agent
        self.dataforsyningen_url = dataforsyningen_url.rstrip("/")
        self.adressevaelger_url = adressevaelger_url.rstrip("/")
        self.dagi_url = dagi_url
        self.dar_url = dar_url
        self.cache = cache if cache is not None else TTLCache(600, max_items=256)
        self._http = http or httpx.Client(timeout=timeout, follow_redirects=True)
        self._owns_http = http is None

    @classmethod
    def from_env(cls) -> GeoAddressClient:
        return cls(
            datafordeler_key=os.environ.get("DATAFORDELER_API_KEY") or None,
            dataforsyningen_token=os.environ.get("DATAFORSYNINGEN_TOKEN") or None,
            adressevaelger_token=os.environ.get("ADRESSEVAELGER_TOKEN", DEFAULT_ADRESSEVAELGER_TOKEN),
            timeout=float(os.environ.get("OPPORTUNITY_TIMEOUT", os.environ.get("TINGLYSNING_TIMEOUT", "20"))),
            dataforsyningen_url=os.environ.get("DATAFORSYNINGEN_URL", DATAFORSYNINGEN_URL),
            adressevaelger_url=os.environ.get("ADRESSEVAELGER_URL", ADRESSEVAELGER_URL),
            dagi_url=os.environ.get("DATAFORDELER_DAGI_GRAPHQL", DAGI_GRAPHQL),
            dar_url=os.environ.get("DATAFORDELER_DAR_GRAPHQL", DAR_GRAPHQL),
        )

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def postcode(self, nr: str) -> GeoHit | None:
        retrieved = _now()
        hit = self._dataforsyningen_postcode(nr, retrieved)
        if hit is not None:
            return hit
        return self._dagi_postcode(nr, retrieved)

    def place_name(self, name: str) -> GeoHit | None:
        retrieved = _now()
        hit = self._dagi_postcode_name(name, retrieved)
        if hit is not None:
            return hit
        return self._adressevaelger_area(name, retrieved)

    def street(self, street: str, postcode: str | None = None) -> GeoHit | None:
        return self._adressevaelger_area(street, _now(), postcode=postcode, street=True)

    def reverse_parcel(self, lon: float, lat: float, *, metres: float = 80, geometry: dict[str, Any] | None = None) -> AddressHit | None:
        """Find one DAR husnummer on a parcel. Needs a Datafordeler key.

        DAR GraphQL v3 is the current official endpoint. An address-point id is
        not a husnummer id, so the point is joined through DAR_Husnummer.adgangspunkt
        and the official adgangsadressebetegnelse is read from that husnummer.
        """
        if not self.datafordeler_key:
            return None
        wkt = _geometry_wkt(geometry) or _buffer_wkt(lon, lat, metres)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        point_query = f"""
        query {{
          DAR_Adressepunkt(
            first: 12
            virkningstid: "{now}"
            registreringstid: "{now}"
            where: {{ position: {{ within: {{ wkt: "{wkt}", crs: 25832 }} }} }}
          ) {{
            nodes {{ id_lokalId position {{ wkt crs }} }}
          }}
        }}
        """
        payload = self._dar_graphql(point_query)
        nodes = _nodes(payload, "DAR_Adressepunkt")
        if not nodes and geometry is not None:
            payload = self._dar_graphql(point_query.replace(wkt, _buffer_wkt(lon, lat, metres)))
            nodes = _nodes(payload, "DAR_Adressepunkt")
        retrieved = _now()
        best: AddressHit | None = None
        best_dist = None
        for node in nodes:
            point_id = str(node.get("id_lokalId") or "")
            coords = _wkt_point((node.get("position") or {}).get("wkt"))
            if not point_id:
                continue
            hit_lon, hit_lat = (lon, lat)
            if coords is not None:
                hit_lon, hit_lat = inverse(coords[0], coords[1]) if abs(coords[0]) > 180 else (coords[0], coords[1])
            dist = (hit_lon - lon) ** 2 + (hit_lat - lat) ** 2
            address = self._husnummer_for_point(point_id, now) or self.husnummer(point_id)
            if address is None:
                continue
            address.lon = hit_lon
            address.lat = hit_lat
            address.retrieved_at = retrieved
            address.source = "Datafordeler DAR GraphQL"
            if best is None or dist < (best_dist or dist):
                best = address
                best_dist = dist
        return best

    def _husnummer_for_point(self, point_id: str, when: str) -> AddressHit | None:
        query = f"""
        query {{
          DAR_Husnummer(
            first: 3
            virkningstid: "{when}"
            registreringstid: "{when}"
            where: {{ adgangspunkt: {{ eq: "{point_id}" }} }}
          ) {{
            nodes {{ id_lokalId adgangsadressebetegnelse status }}
          }}
        }}
        """
        nodes = _nodes(self._dar_graphql(query), "DAR_Husnummer")
        for node in nodes:
            address = str(node.get("adgangsadressebetegnelse") or "").strip()
            if address:
                return AddressHit(
                    address=address,
                    husnummer_id=str(node.get("id_lokalId") or ""),
                    source="Datafordeler DAR GraphQL",
                    retrieved_at=_now(),
                )
        return None

    def _dar_graphql(self, query: str) -> dict[str, Any] | None:
        urls = []
        for url in (self.dar_url, *DAR_GRAPHQL_FALLBACKS):
            if url not in urls:
                urls.append(url)
        last = None
        for url in urls:
            payload = self._graphql(url, query, {})
            last = payload
            if _nodes(payload, "DAR_Adressepunkt") or _nodes(payload, "DAR_Husnummer"):
                self.dar_url = url
                return payload
            if isinstance(payload, dict) and payload.get("data") and not payload.get("errors"):
                self.dar_url = url
                return payload
        return last

    def husnummer(self, husnummer_id: str) -> AddressHit | None:
        payload = self._get_json(
            f"{self.adressevaelger_url}/husnumre/{quote(husnummer_id, safe='')}",
            {"token": self.adressevaelger_token},
        )
        if not isinstance(payload, dict):
            return None
        hus = payload.get("husnummer") if isinstance(payload.get("husnummer"), dict) else payload
        if not isinstance(hus, dict):
            return None
        address = str(hus.get("adgangsadressebetegnelse") or "").strip()
        if not address:
            return None
        lon = lat = None
        point = hus.get("adgangspunkt") if isinstance(hus.get("adgangspunkt"), dict) else {}
        coords = None
        geometry = point.get("geometri") if isinstance(point.get("geometri"), dict) else {}
        raw = geometry.get("coordinates")
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            coords = (float(raw[0]), float(raw[1]))
        elif isinstance(point.get("koordinater"), dict):
            xy = point["koordinater"]
            if xy.get("x") is not None and xy.get("y") is not None:
                coords = (float(xy["x"]), float(xy["y"]))
        if coords is not None:
            lon, lat = inverse(coords[0], coords[1]) if abs(coords[0]) > 180 else coords
        return AddressHit(
            address=address,
            lon=lon,
            lat=lat,
            husnummer_id=str(hus.get("id_lokalid") or husnummer_id),
            source="Adressevælger / DAR",
            retrieved_at=_now(),
        )

    def _dataforsyningen_postcode(self, nr: str, retrieved: str) -> GeoHit | None:
        params: dict[str, str] = {"format": "json"}
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if self.dataforsyningen_token:
            params["token"] = self.dataforsyningen_token
            headers["Authorization"] = f"Bearer {self.dataforsyningen_token}"
        payload = self._get_json(f"{self.dataforsyningen_url}/postnumre/{quote(nr)}", params, headers=headers, allow_http=(401, 403, 404))
        if not isinstance(payload, dict) or payload.get("_http_status") in {401, 403, 404}:
            return None
        bbox = payload.get("bbox")
        name = str(payload.get("navn") or nr)
        if isinstance(bbox, list) and len(bbox) == 4:
            west, south, east, north = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        else:
            center = payload.get("visueltcenter")
            if not (isinstance(center, list) and len(center) >= 2):
                return None
            lon, lat = float(center[0]), float(center[1])
            west, south, east, north = lon - 0.01, lat - 0.01, lon + 0.01, lat + 0.01
        return GeoHit(
            label=f"{nr} {name}".strip(),
            west=west,
            south=south,
            east=east,
            north=north,
            source="Dataforsyningen postnumre (DAWA-compatible)",
            source_url=f"{self.dataforsyningen_url}/postnumre/{nr}",
            retrieved_at=retrieved,
            kind="postcode",
        )

    def _dagi_postcode(self, nr: str, retrieved: str) -> GeoHit | None:
        if not self.datafordeler_key:
            return None
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        query = """
        query($nr: String!, $when: DafDateTime!) {
          DAGI_Postnummerinddeling(
            first: 5
            virkningstid: $when
            registreringstid: $when
            where: { postnummer: { eq: $nr } }
          ) {
            nodes { postnummer navn geometri { wkt crs } }
          }
        }
        """
        payload = self._graphql(self.dagi_url, query, {"nr": nr, "when": now})
        return _hit_from_dagi(_nodes(payload, "DAGI_Postnummerinddeling"), retrieved, kind="postcode")

    def _dagi_postcode_name(self, name: str, retrieved: str) -> GeoHit | None:
        if not self.datafordeler_key:
            return None
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        query = """
        query($name: String!, $when: DafDateTime!) {
          DAGI_Postnummerinddeling(
            first: 8
            virkningstid: $when
            registreringstid: $when
            where: { navn: { eq: $name } }
          ) {
            nodes { postnummer navn geometri { wkt crs } }
          }
        }
        """
        payload = self._graphql(self.dagi_url, query, {"name": name, "when": now})
        nodes = _nodes(payload, "DAGI_Postnummerinddeling")
        if not nodes:
            query = query.replace("navn: { eq: $name }", "navn: { startsWith: $name }")
            payload = self._graphql(self.dagi_url, query, {"name": name, "when": now})
            nodes = _nodes(payload, "DAGI_Postnummerinddeling")
        return _hit_from_dagi(nodes, retrieved, kind="place")

    def _adressevaelger_area(self, text: str, retrieved: str, *, postcode: str | None = None, street: bool = False) -> GeoHit | None:
        params = {"token": self.adressevaelger_token, "maksimum": "40"}
        if street:
            params["vejnavn"] = text
            if postcode:
                params["postnummer"] = postcode
        else:
            params["tekst"] = text
        payload = self._get_json(f"{self.adressevaelger_url}/husnumre/soeg", params)
        fund = payload.get("fund") if isinstance(payload, dict) else None
        if not isinstance(fund, list) or not fund:
            # "Rungsted Kyst" is a post district. Searching the first word finds the streets.
            first = text.split()[0] if text.split() else text
            if first != text:
                params["tekst"] = first
                payload = self._get_json(f"{self.adressevaelger_url}/husnumre/soeg", params)
                fund = payload.get("fund") if isinstance(payload, dict) else None
        if not isinstance(fund, list) or not fund:
            return None
        wanted = text.casefold()
        filtered = []
        for item in fund:
            if not isinstance(item, dict):
                continue
            blob = " ".join(str(item.get(key) or "") for key in ("titel", "vejnavn", "postdistrikt", "postnr")).casefold()
            if wanted in blob or any(part in blob for part in wanted.split() if len(part) > 2):
                filtered.append(item)
        rows = filtered or [item for item in fund if isinstance(item, dict)]
        ids = self._husnummer_ids(rows, postcode)
        points: list[tuple[float, float]] = []
        labels = []
        for hus_id in ids[:8]:
            hit = self.husnummer(hus_id)
            if hit and hit.lon is not None and hit.lat is not None:
                points.append((hit.lon, hit.lat))
                labels.append(hit.address)
        if not points:
            return None
        lons = [p[0] for p in points]
        lats = [p[1] for p in points]
        pad_lon = 0.004
        pad_lat = 0.003
        label = text
        if not street:
            districts = {str(item.get("postdistrikt") or "") for item in rows if item.get("postdistrikt")}
            if len(districts) == 1:
                label = next(iter(districts))
        return GeoHit(
            label=label,
            west=min(lons) - pad_lon,
            south=min(lats) - pad_lat,
            east=max(lons) + pad_lon,
            north=max(lats) + pad_lat,
            source="Klimadatastyrelsen Adressevælger (DAWA autocomplete replacement)",
            source_url=f"{self.adressevaelger_url}/husnumre/soeg",
            retrieved_at=retrieved,
            confidence="derived",
            kind="street" if street else "place",
            note="Bounding box derived from official DAR address coordinates returned by Adressevælger.",
            points=points,
        )

    def _husnummer_ids(self, rows: list[dict[str, Any]], postcode: str | None) -> list[str]:
        ids: list[str] = []
        for item in rows:
            kind = str(item.get("type") or "")
            if kind == "husnummer" and item.get("id"):
                ids.append(str(item["id"]))
                continue
            street = str(item.get("vejnavn") or "").strip()
            nr = str(item.get("postnr") or postcode or "").strip()
            if not street:
                continue
            params = {"vejnavn": street, "token": self.adressevaelger_token, "maksimum": "5"}
            if nr:
                params["postnummer"] = nr
            payload = self._get_json(f"{self.adressevaelger_url}/husnumre/soeg", params)
            fund = payload.get("fund") if isinstance(payload, dict) else None
            if not isinstance(fund, list):
                continue
            for hit in fund:
                if isinstance(hit, dict) and hit.get("type") == "husnummer" and hit.get("id"):
                    ids.append(str(hit["id"]))
                    break
            if len(ids) >= 8:
                break
        return ids

    def _graphql(self, url: str, query: str, variables: dict[str, Any]) -> dict[str, Any] | None:
        if not self.datafordeler_key:
            return None
        try:
            response = self._http.post(
                url,
                params={"apikey": self.datafordeler_key},
                json={"query": query, **({"variables": variables} if variables else {})},
                headers={"User-Agent": self.user_agent, "Accept": "application/json", "Content-Type": "application/json"},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            logger.info("GraphQL %s failed: %s", _redact(url), exc)
            return None
        if response.status_code >= 400:
            logger.info("GraphQL %s returned HTTP %s", _redact(url), response.status_code)
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    def _get_json(
        self,
        url: str,
        params: dict[str, str],
        *,
        headers: dict[str, str] | None = None,
        allow_http: tuple[int, ...] = (),
    ) -> dict[str, Any] | None:
        key = url + "?" + "&".join(f"{name}={params[name]}" for name in sorted(params) if name != "token")
        cached = self.cache.get(key)
        if isinstance(cached, dict):
            return cached
        try:
            response = self._http.get(
                url,
                params=params,
                headers=headers or {"User-Agent": self.user_agent, "Accept": "application/json"},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            logger.info("GET %s failed: %s", _redact(url), exc)
            return None
        if response.status_code in allow_http:
            return {"_http_status": response.status_code}
        if response.status_code >= 400:
            logger.info("GET %s returned HTTP %s", _redact(url), response.status_code)
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        if isinstance(payload, dict):
            self.cache.set(key, payload)
            return payload
        return None


def _hit_from_dagi(nodes: list[dict[str, Any]], retrieved: str, *, kind: str) -> GeoHit | None:
    boxes = []
    labels = []
    for node in nodes:
        wkt = ((node.get("geometri") or {}) if isinstance(node.get("geometri"), dict) else {}).get("wkt")
        box = _wkt_bbox(wkt)
        if box is None:
            continue
        boxes.append(box)
        nr = str(node.get("postnummer") or "").strip()
        name = str(node.get("navn") or "").strip()
        labels.append(" ".join(part for part in (nr, name) if part))
    if not boxes:
        return None
    west = min(box[0] for box in boxes)
    south = min(box[1] for box in boxes)
    east = max(box[2] for box in boxes)
    north = max(box[3] for box in boxes)
    return GeoHit(
        label=labels[0] if len(labels) == 1 else ", ".join(labels[:3]),
        west=west,
        south=south,
        east=east,
        north=north,
        source="Datafordeler DAGI GraphQL, DAGI_Postnummerinddeling",
        source_url=DAGI_GRAPHQL,
        retrieved_at=retrieved,
        kind=kind,
        note=None if len(labels) == 1 else "Several postcode polygons matched. The union box is used, then clipped to the area cap.",
    )


def _nodes(payload: dict[str, Any] | None, name: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    block = data.get(name) if isinstance(data, dict) else None
    nodes = block.get("nodes") if isinstance(block, dict) else None
    if not isinstance(nodes, list):
        return []
    return [item for item in nodes if isinstance(item, dict)]


def _wkt_bbox(wkt: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(wkt, str) or not wkt.strip():
        return None
    numbers = [float(item) for item in _WKT_NUMBERS.findall(wkt)]
    if len(numbers) < 4:
        return None
    xs = numbers[0::2]
    ys = numbers[1::2]
    if not xs or not ys:
        return None
    # DAGI WKT is EPSG:25832. Convert the envelope corners to WGS84.
    corners = [inverse(min(xs), min(ys)), inverse(max(xs), min(ys)), inverse(max(xs), max(ys)), inverse(min(xs), max(ys))]
    lons = [lon for lon, _lat in corners]
    lats = [lat for _lon, lat in corners]
    return min(lons), min(lats), max(lons), max(lats)


def _buffer_wkt(lon: float, lat: float, metres: float) -> str:
    from app.opportunity.geo import forward, point_buffer_bbox

    west, south, east, north = point_buffer_bbox(lon, lat, metres)
    sw = forward(west, south)
    ne = forward(east, north)
    minx, miny, maxx, maxy = min(sw[0], ne[0]), min(sw[1], ne[1]), max(sw[0], ne[0]), max(sw[1], ne[1])
    return f"POLYGON(({minx} {miny},{maxx} {miny},{maxx} {maxy},{minx} {maxy},{minx} {miny}))"


def _geometry_wkt(geometry: dict[str, Any] | None) -> str | None:
    from app.opportunity.geo import polygons_from_geojson

    polygons = polygons_from_geojson(geometry)
    if not polygons:
        return None
    parts = []
    for rings in polygons:
        ring_txt = []
        for ring in rings:
            if len(ring) < 4:
                continue
            ring_txt.append("(" + ",".join(f"{x} {y}" for x, y in ring) + ")")
        if ring_txt:
            parts.append("(" + ",".join(ring_txt) + ")")
    if not parts:
        return None
    if len(parts) == 1:
        return "POLYGON" + parts[0]
    return "MULTIPOLYGON(" + ",".join(parts) + ")"


def _wkt_point(wkt: Any) -> tuple[float, float] | None:
    if not isinstance(wkt, str):
        return None
    numbers = [float(item) for item in _WKT_NUMBERS.findall(wkt)]
    if len(numbers) < 2:
        return None
    return numbers[0], numbers[1]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _redact(url: str) -> str:
    return _SECRET.sub(r"\1=REDACTED", url)

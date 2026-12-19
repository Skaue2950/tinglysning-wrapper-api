"""Resolve a Deal-radar query to a bounded WGS84 window inside Denmark."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

from app.errors import InvalidRequest, NotFoundError
from app.opportunity.geo import (
    DENMARK_EAST,
    DENMARK_NORTH,
    DENMARK_SOUTH,
    DENMARK_WEST,
    bbox_area_m2,
    point_buffer_bbox,
)
from app.radar.geoaddr import GeoAddressClient, GeoHit
from app.radar.models import AreaResolution

_POSTCODE = re.compile(r"\b(\d{4})\b")


class AreaResolver:
    def __init__(self, geo: GeoAddressClient, boligsiden: Any, *, max_area_m2: float):
        self.geo = geo
        self.boligsiden = boligsiden
        self.max_area_m2 = max_area_m2

    def resolve(
        self,
        *,
        q: str | None,
        west: float | None,
        south: float | None,
        east: float | None,
        north: float | None,
    ) -> AreaResolution:
        retrieved = _now()
        bbox_values = (west, south, east, north)
        has_bbox = all(value is not None for value in bbox_values)
        partial = any(value is not None for value in bbox_values) and not has_bbox
        if partial:
            raise InvalidRequest("west, south, east and north must be supplied together.")
        if has_bbox:
            assert west is not None and south is not None and east is not None and north is not None
            self._validate(west, south, east, north)
            area = bbox_area_m2(west, south, east, north)
            return AreaResolution(
                query=q,
                kind="bbox",
                label=q or "Brugerdefineret kortudsnit",
                bbox={"west": west, "south": south, "east": east, "north": north, "crs": "EPSG:4326"},
                area_m2=round(area),
                source="request bounding box",
                retrieved_at=retrieved,
                confidence="reported",
            )
        text = " ".join((q or "").split())
        if not text:
            raise InvalidRequest("Supply q as a Danish postcode, place or street, or supply west, south, east and north.")
        hit, alternatives = self._lookup(text)
        if hit is not None:
            hit = self._with_land_points(hit, text)
        if hit is None:
            raise NotFoundError(
                f"Området {text!r} kunne ikke omsættes til et kortudsnit. "
                "DAWA lukkede 1. oktober 2026. Prøv et postnummer, et vejnavn, "
                "eller angiv west, south, east og north. "
                "Dataforsyningen og DAGI kræver DATAFORDELER_API_KEY eller DATAFORSYNINGEN_TOKEN, "
                "når Adressevælger ikke finder stedet."
            )
        west, south, east, north, clipped, original = self._bound(hit)
        self._validate(west, south, east, north)
        area = bbox_area_m2(west, south, east, north)
        note = hit.note
        if clipped:
            clip_note = (
                f"Det navngivne område er cirka {original:.0f} m², over grænsen på {self.max_area_m2:.0f} m². "
                "Scanningen bruger et afgrænset udsnit omkring bebygget land i området, ikke polygonens ydre midtpunkt."
            )
            note = " ".join(part for part in (note, clip_note) if part)
        return AreaResolution(
            query=text,
            kind=hit.kind if hit.kind in {"postcode", "place", "street"} else "place",  # type: ignore[arg-type]
            label=hit.label,
            bbox={"west": west, "south": south, "east": east, "north": north, "crs": "EPSG:4326"},
            area_m2=round(area),
            clipped=clipped,
            original_area_m2=round(original) if clipped else None,
            source=hit.source,
            source_url=hit.source_url,
            retrieved_at=hit.retrieved_at or retrieved,
            confidence=hit.confidence if hit.confidence in {"reported", "derived", "missing"} else "derived",  # type: ignore[arg-type]
            note=note,
            alternatives=alternatives,
        )

    def _lookup(self, text: str) -> tuple[GeoHit | None, list[str]]:
        postal = _POSTCODE.search(text)
        rest = _POSTCODE.sub(" ", text)
        rest = " ".join(rest.split())
        if postal and not rest:
            hit = self.geo.postcode(postal.group(1))
            if hit is None:
                hit = self._boligsiden_postcode(postal.group(1))
            return hit, []
        if postal and rest:
            if _looks_like_street(rest):
                street = self.geo.street(rest, postal.group(1))
                if street is not None:
                    return street, []
            hit = self.geo.postcode(postal.group(1)) or self._boligsiden_postcode(postal.group(1))
            if hit is not None:
                return hit, []
            place = self.geo.place_name(rest)
            return place, []
        if _looks_like_street(text):
            street = self.geo.street(text)
            if street is not None:
                return street, []
        place = self.geo.place_name(text)
        if place is not None:
            return place, []
        bolig = self._boligsiden_city(text)
        return bolig, []

    def _boligsiden_postcode(self, nr: str) -> GeoHit | None:
        return self._boligsiden_points({"zip_code": nr}, label=nr, kind="postcode")

    def _boligsiden_city(self, name: str) -> GeoHit | None:
        return self._boligsiden_points({"city": name}, label=name, kind="place")

    def _boligsiden_points(self, filters: dict[str, str], *, label: str, kind: str) -> GeoHit | None:
        search = getattr(self.boligsiden, "search_area", None)
        if search is None:
            return None
        try:
            payload = search(zip_code=filters.get("zip_code"), city=filters.get("city"), page=1, per_page=100)
        except Exception:
            return None
        rows = payload.get("addresses") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return None
        points = []
        city = None
        for row in rows:
            if not isinstance(row, dict):
                continue
            coords = row.get("coordinates") if isinstance(row.get("coordinates"), dict) else {}
            if coords.get("lat") is None or coords.get("lon") is None:
                continue
            kind_crs = str(coords.get("type") or "EPSG4326").upper().replace(":", "")
            if kind_crs != "EPSG4326":
                continue
            points.append((float(coords["lon"]), float(coords["lat"])))
            city = city or row.get("cityName")
        if not points:
            return None
        lons = [p[0] for p in points]
        lats = [p[1] for p in points]
        west, south, east, north = min(lons), min(lats), max(lons), max(lats)
        # A single page is a sample of the postcode, not the official polygon.
        if west == east or south == north:
            west, south, east, north = point_buffer_bbox((west + east) / 2, (south + north) / 2, 700)
        shown = f"{label} {city}".strip() if city and city not in label else label
        return GeoHit(
            label=shown,
            west=west,
            south=south,
            east=east,
            north=north,
            source="Boligsiden address search coordinates (sample of the named area)",
            source_url="https://api.boligsiden.dk/search/addresses",
            retrieved_at=_now(),
            confidence="derived",
            kind=kind,
            note=(
                "DAWA er lukket, og Dataforsyningen/DAGI returnerede ikke et polygon. "
                "Udsnittet er afledt af Boligsidens adressekoordinater i området og holdt inden for arealgrænsen."
            ),
            points=points,
        )

    def _with_land_points(self, hit: GeoHit, text: str) -> GeoHit:
        if hit.points:
            return hit
        postal = None
        match = _POSTCODE.search(text) or _POSTCODE.search(hit.label or "")
        if match:
            postal = match.group(1)
        sample = self._boligsiden_postcode(postal) if postal else self._boligsiden_city(text)
        if sample and sample.points:
            hit.points = list(sample.points)
            note = "Land centre uses Boligsiden address coordinates in the named area."
            hit.note = " ".join(part for part in (hit.note, note) if part)
        return hit

    def _bound(self, hit: GeoHit) -> tuple[float, float, float, float, bool, float]:
        west, south, east, north = hit.west, hit.south, hit.east, hit.north
        if not (west < east and south < north):
            raise InvalidRequest("The resolved area did not produce a usable bounding box.")
        original = bbox_area_m2(west, south, east, north)
        if original <= self.max_area_m2:
            return west, south, east, north, False, original
        lon, lat = _land_center(hit)
        # Square window whose projected area stays under the cap.
        side = math.sqrt(self.max_area_m2) * 0.92
        clipped = point_buffer_bbox(lon, lat, side / 2)
        return clipped[0], clipped[1], clipped[2], clipped[3], True, original

    def _validate(self, west: float, south: float, east: float, north: float) -> None:
        if not (west < east and south < north):
            raise InvalidRequest("west must be less than east, and south must be less than north.")
        if west < DENMARK_WEST or east > DENMARK_EAST or south < DENMARK_SOUTH or north > DENMARK_NORTH:
            raise InvalidRequest("The bounding box must lie inside Denmark (longitude 7.5–15.5, latitude 54.5–57.9).")
        area = bbox_area_m2(west, south, east, north)
        if area > self.max_area_m2:
            raise InvalidRequest(
                f"The bounding box is about {area:.0f} m². The maximum for one search is {self.max_area_m2:.0f} m²."
            )


def _land_center(hit: GeoHit) -> tuple[float, float]:
    points = [(lon, lat) for lon, lat in hit.points if lon is not None and lat is not None]
    if points:
        lons = sorted(lon for lon, _lat in points)
        lats = sorted(lat for _lon, lat in points)
        mid = len(points) // 2
        if len(points) % 2:
            return lons[mid], lats[mid]
        return (lons[mid - 1] + lons[mid]) / 2, (lats[mid - 1] + lats[mid]) / 2
    return (hit.west + hit.east) / 2, (hit.south + hit.north) / 2


def _looks_like_street(text: str) -> bool:
    folded = text.casefold()
    return any(token in folded for token in ("vej", "gade", "allé", "alle", "vænge", "straede", "stræde", "plads", "torv", "boulevard"))


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

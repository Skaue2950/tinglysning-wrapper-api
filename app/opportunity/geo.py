"""WGS84 helpers for EPSG:25832 (ETRS89 / UTM zone 32N).

Plandata stores plan geometry in this projection. Datafordeler's Matrikel
bounding-box examples use it too. The search API takes WGS84 degrees.
"""

from __future__ import annotations

import math
from typing import Any

_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)
_EP2 = _E2 / (1 - _E2)
_K0 = 0.9996
_LON0 = math.radians(9.0)
_FALSE_EASTING = 500_000.0

# Rough envelope of Denmark, including Bornholm. A search has to sit inside it.
DENMARK_WEST = 7.5
DENMARK_SOUTH = 54.5
DENMARK_EAST = 15.5
DENMARK_NORTH = 57.9


def forward(lon: float, lat: float) -> tuple[float, float]:
    """WGS84 degrees to EPSG:25832 metres."""
    lat_r = math.radians(lat)
    lon_r = math.radians(lon)
    sin_lat = math.sin(lat_r)
    cos_lat = math.cos(lat_r)
    tan_lat = math.tan(lat_r)
    n = _A / math.sqrt(1 - _E2 * sin_lat * sin_lat)
    t = tan_lat * tan_lat
    c = _EP2 * cos_lat * cos_lat
    aa = (lon_r - _LON0) * cos_lat
    m = _A * (
        (1 - _E2 / 4 - 3 * _E2**2 / 64 - 5 * _E2**3 / 256) * lat_r
        - (3 * _E2 / 8 + 3 * _E2**2 / 32 + 45 * _E2**3 / 1024) * math.sin(2 * lat_r)
        + (15 * _E2**2 / 256 + 45 * _E2**3 / 1024) * math.sin(4 * lat_r)
        - (35 * _E2**3 / 3072) * math.sin(6 * lat_r)
    )
    easting = _FALSE_EASTING + _K0 * n * (
        aa
        + (1 - t + c) * aa**3 / 6
        + (5 - 18 * t + t * t + 72 * c - 58 * _EP2) * aa**5 / 120
    )
    northing = _K0 * (
        m
        + n
        * tan_lat
        * (
            aa**2 / 2
            + (5 - t + 9 * c + 4 * c * c) * aa**4 / 24
            + (61 - 58 * t + t * t + 600 * c - 330 * _EP2) * aa**6 / 720
        )
    )
    return easting, northing


def inverse(easting: float, northing: float) -> tuple[float, float]:
    """EPSG:25832 metres to WGS84 degrees (longitude, latitude)."""
    x = easting - _FALSE_EASTING
    y = northing
    m = y / _K0
    mu = m / (_A * (1 - _E2 / 4 - 3 * _E2**2 / 64 - 5 * _E2**3 / 256))
    e1 = (1 - math.sqrt(1 - _E2)) / (1 + math.sqrt(1 - _E2))
    lat1 = (
        mu
        + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
        + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
        + (151 * e1**3 / 96) * math.sin(6 * mu)
        + (1097 * e1**4 / 512) * math.sin(8 * mu)
    )
    sin_lat = math.sin(lat1)
    cos_lat = math.cos(lat1)
    tan_lat = math.tan(lat1)
    n1 = _A / math.sqrt(1 - _E2 * sin_lat * sin_lat)
    t1 = tan_lat * tan_lat
    c1 = _EP2 * cos_lat * cos_lat
    r1 = _A * (1 - _E2) / (1 - _E2 * sin_lat * sin_lat) ** 1.5
    d = x / (n1 * _K0)
    lat = lat1 - (n1 * tan_lat / r1) * (
        d**2 / 2
        - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * _EP2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 252 * _EP2 - 3 * c1 * c1) * d**6 / 720
    )
    lon = _LON0 + (
        d
        - (1 + 2 * t1 + c1) * d**3 / 6
        + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * _EP2 + 24 * t1 * t1) * d**5 / 120
    ) / cos_lat
    return math.degrees(lon), math.degrees(lat)


def point_buffer_bbox(lon: float, lat: float, metres: float) -> tuple[float, float, float, float]:
    """WGS84 box around a point, returned as west, south, east, north."""
    delta_lat = metres / 111_320
    cosine = max(math.cos(math.radians(lat)), 0.2)
    delta_lon = metres / (111_320 * cosine)
    return lon - delta_lon, lat - delta_lat, lon + delta_lon, lat + delta_lat


def bbox_area_m2(west: float, south: float, east: float, north: float) -> float:
    """Area of a WGS84 rectangle after projection to EPSG:25832."""
    corners = [forward(west, south), forward(east, south), forward(east, north), forward(west, north)]
    return abs(_ring_area(corners + [corners[0]]))


def _looks_projected(x: float, y: float) -> bool:
    return abs(x) > 180 or abs(y) > 90


def to_projected(x: float, y: float) -> tuple[float, float]:
    if _looks_projected(x, y):
        return x, y
    return forward(x, y)


def to_lonlat(x: float, y: float) -> tuple[float, float]:
    if _looks_projected(x, y):
        return inverse(x, y)
    return x, y


def _ring_area(ring: list[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = ring[i]
        x2, y2 = ring[i + 1]
        total += x1 * y2 - x2 * y1
    return total / 2


def _close(ring: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not ring:
        return ring
    if ring[0] != ring[-1]:
        return [*ring, ring[0]]
    return ring


def _on_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> bool:
    cross = (px - ax) * (by - ay) - (py - ay) * (bx - ax)
    length = math.hypot(bx - ax, by - ay)
    if abs(cross) > max(1e-6, 1e-8 * length):
        return False
    dot = (px - ax) * (bx - ax) + (py - ay) * (by - ay)
    if dot < 0:
        return False
    return dot <= length * length


def point_in_ring(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    closed = _close(ring)
    for i in range(len(closed) - 1):
        if _on_segment(x, y, closed[i][0], closed[i][1], closed[i + 1][0], closed[i + 1][1]):
            return True
    inside = False
    j = len(closed) - 2
    for i in range(len(closed) - 1):
        xi, yi = closed[i]
        xj, yj = closed[j]
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def _project_ring(ring: list[Any]) -> list[tuple[float, float]]:
    projected = []
    for point in ring:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        projected.append(to_projected(float(point[0]), float(point[1])))
    return _close(projected)


def polygons_from_geojson(geometry: dict[str, Any] | None) -> list[list[list[tuple[float, float]]]]:
    """Return polygons as rings in EPSG:25832. The first ring is the exterior."""
    if not geometry or not isinstance(geometry, dict):
        return []
    kind = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if kind == "Polygon" and isinstance(coordinates, list):
        rings = [_project_ring(ring) for ring in coordinates if isinstance(ring, list)]
        return [rings] if rings and len(rings[0]) >= 4 else []
    if kind == "MultiPolygon" and isinstance(coordinates, list):
        polygons = []
        for polygon in coordinates:
            if not isinstance(polygon, list):
                continue
            rings = [_project_ring(ring) for ring in polygon if isinstance(ring, list)]
            if rings and len(rings[0]) >= 4:
                polygons.append(rings)
        return polygons
    return []


def point_in_polygons(x: float, y: float, polygons: list[list[list[tuple[float, float]]]]) -> bool:
    px, py = to_projected(x, y)
    for rings in polygons:
        if not rings or not point_in_ring(px, py, rings[0]):
            continue
        if any(point_in_ring(px, py, hole) and not _on_boundary(px, py, hole) for hole in rings[1:]):
            continue
        return True
    return False


def _on_boundary(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    closed = _close(ring)
    return any(
        _on_segment(x, y, closed[i][0], closed[i][1], closed[i + 1][0], closed[i + 1][1])
        for i in range(len(closed) - 1)
    )


def polygon_area_m2(polygons: list[list[list[tuple[float, float]]]]) -> float | None:
    if not polygons:
        return None
    total = 0.0
    for rings in polygons:
        total += abs(_ring_area(rings[0]))
        for hole in rings[1:]:
            total -= abs(_ring_area(hole))
    return total


def interior_point(polygons: list[list[list[tuple[float, float]]]]) -> tuple[float, float] | None:
    """A point inside the first polygon, returned as WGS84 longitude and latitude."""
    if not polygons or not polygons[0]:
        return None
    ring = polygons[0][0]
    unique = ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring
    if not unique:
        return None
    candidates = [_centroid(unique), _bbox_center(unique)]
    for i in range(len(unique)):
        nxt = unique[(i + 1) % len(unique)]
        candidates.append(((unique[i][0] + nxt[0]) / 2, (unique[i][1] + nxt[1]) / 2))
    for x, y in candidates:
        if point_in_polygons(x, y, polygons):
            return to_lonlat(x, y)
    return to_lonlat(*unique[0])


def geometry_inside_bbox(
    polygons: list[list[list[tuple[float, float]]]],
    west: float,
    south: float,
    east: float,
    north: float,
) -> bool:
    if not polygons:
        return False
    min_x, min_y = forward(west, south)
    max_x, max_y = forward(east, north)
    for rings in polygons:
        for x, y in rings[0]:
            if x < min_x or x > max_x or y < min_y or y > max_y:
                return False
    return True


def _centroid(points: list[tuple[float, float]]) -> tuple[float, float]:
    return sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points)


def _bbox_center(points: list[tuple[float, float]]) -> tuple[float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2

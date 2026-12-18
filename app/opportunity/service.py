"""Federated search. Public registers are queried for one window and then dropped.

Calculated scores live only in the response and in the short-lived process
cache of that response. Parcel and plan geometries are not written to a database.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from app.cache import TTLCache
from app.errors import InvalidRequest, UpstreamError
from app.opportunity.codes import GENERAL_USE, PERCENTAGE_BASIS, ZONE_STATUS, label
from app.opportunity.commercial import CommercialClient, CommercialPage
from app.opportunity.datafordeler import CadastrePage, DatafordelerClient, prop
from app.opportunity.geo import (
    DENMARK_EAST,
    DENMARK_NORTH,
    DENMARK_SOUTH,
    DENMARK_WEST,
    bbox_area_m2,
    forward,
    geometry_inside_bbox,
    interior_point,
    inverse,
    point_buffer_bbox,
    point_in_polygons,
    polygon_area_m2,
    polygons_from_geojson,
    to_lonlat,
    to_projected,
)
from app.opportunity.models import (
    CadastralParcel,
    Estimate,
    OpportunitySearchResponse,
    OpportunitySourcesResponse,
    PlanArea,
    PropertyOpportunity,
    SourceStatus,
    SourcedValue,
)
from app.opportunity.plandata import DOC_URL, LICENCE, FeaturePage, MapFeature, PlandataClient
from app.opportunity.scoring import BuildingRights, Subdivision, building_rights, subdivision

BFE_MISSING = (
    "Jordstykke_Gaeldende did not include BFEnummer, bfeNummer or samletFastEjendomBFEnummer. "
    "samletFastEjendomLokalId is a local identifier, not a BFE number, and is not copied here. "
    "SamletFastEjendom's published attribute list does not give a BFE field that can be joined from that local id."
)

DISCLAIMER = (
    "Building-rights and subdivision figures are estimates from the inputs shown on each row. "
    "They are not a determination of building rights and they are not permission to build or subdivide. "
    "A null value was not in the source response. It is not filled with a guess or with demonstration data."
)

USER_AGENT = "tinglysning-api/1.1 (public planning lookup)"


@dataclass
class PointSurvey:
    """One address point joined to the plans and parcels that contain it."""

    bbox: dict[str, float]
    retrieved_at: str
    sources: list[SourceStatus]
    plan_areas: list[PlanArea]
    properties: list[PropertyOpportunity]
    selected: PropertyOpportunity | None
    selection_note: str | None
    planning_status: str
    planning_detail: str | None
    parcel_status: str
    parcel_detail: str | None
    building_status: str
    building_detail: str | None


@dataclass(frozen=True)
class Settings:
    plandata_url: str
    timeout: float
    cache_ttl: float
    max_area_m2: float
    user_agent: str
    datafordeler_key: str | None
    mat_url: str
    mat_type: str
    bbr_url: str
    bbr_type: str
    commercial_url: str | None
    commercial_key: str | None
    commercial_name: str

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            plandata_url=os.environ.get("PLANDATA_WFS_URL", "https://geoserver.plandata.dk/geoserver/wfs"),
            timeout=float(os.environ.get("OPPORTUNITY_TIMEOUT", "30")),
            cache_ttl=float(os.environ.get("OPPORTUNITY_CACHE_TTL", os.environ.get("TINGLYSNING_CACHE_TTL", "600"))),
            max_area_m2=float(os.environ.get("OPPORTUNITY_MAX_AREA_M2", "4000000")),
            user_agent=os.environ.get("TINGLYSNING_USER_AGENT", USER_AGENT),
            datafordeler_key=os.environ.get("DATAFORDELER_API_KEY") or None,
            mat_url=os.environ.get(
                "DATAFORDELER_MAT_WFS_URL",
                "https://wfs.datafordeler.dk/MATRIKLEN2/MatGaeldendeOgForeloebigWFS/1.0.0/WFS",
            ),
            mat_type=os.environ.get("DATAFORDELER_MAT_TYPENAME", "mat:Jordstykke_Gaeldende"),
            bbr_url=os.environ.get("DATAFORDELER_BBR_WFS_URL", "https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS"),
            bbr_type=os.environ.get("DATAFORDELER_BBR_TYPENAME", "bygning_current"),
            commercial_url=os.environ.get("COMMERCIAL_PROVIDER_URL") or None,
            commercial_key=os.environ.get("COMMERCIAL_PROVIDER_API_KEY") or None,
            commercial_name=os.environ.get("COMMERCIAL_PROVIDER_NAME") or "commercial",
        )


class OpportunityService:
    def __init__(self, plandata: PlandataClient, cadastre: DatafordelerClient, commercial: CommercialClient, settings: Settings, cache: TTLCache | None = None):
        self.plandata = plandata
        self.cadastre = cadastre
        self.commercial = commercial
        self.settings = settings
        self.cache = cache if cache is not None else TTLCache(settings.cache_ttl, max_items=128)

    @classmethod
    def from_env(cls) -> OpportunityService:
        settings = Settings.from_env()
        return cls(
            PlandataClient(base_url=settings.plandata_url, timeout=settings.timeout, user_agent=settings.user_agent),
            DatafordelerClient(
                api_key=settings.datafordeler_key,
                mat_url=settings.mat_url,
                mat_type=settings.mat_type,
                bbr_url=settings.bbr_url,
                bbr_type=settings.bbr_type,
                timeout=settings.timeout,
                user_agent=settings.user_agent,
            ),
            CommercialClient(
                base_url=settings.commercial_url,
                api_key=settings.commercial_key,
                name=settings.commercial_name,
                timeout=settings.timeout,
                user_agent=settings.user_agent,
            ),
            settings,
        )

    def close(self) -> None:
        self.plandata.close()
        self.cadastre.close()
        self.commercial.close()

    def describe(self) -> OpportunitySourcesResponse:
        key = self.cadastre.configured
        return OpportunitySourcesResponse(
            disclaimer=DISCLAIMER,
            sources=[
                {
                    "id": "plandata_kommuneplanramme",
                    "configured": True,
                    "authentication": "none",
                    "documentation_url": DOC_URL,
                    "licence": LICENCE,
                    "called_by_search": True,
                },
                {
                    "id": "plandata_lokalplan",
                    "configured": True,
                    "authentication": "none",
                    "documentation_url": DOC_URL,
                    "licence": LICENCE,
                    "called_by_search": True,
                },
                {
                    "id": "plandata_zonekort",
                    "configured": True,
                    "authentication": "none",
                    "documentation_url": DOC_URL,
                    "licence": LICENCE,
                    "called_by_search": True,
                },
                {
                    "id": "datafordeler_matrikel",
                    "configured": key,
                    "authentication": "DATAFORDELER_API_KEY",
                    "documentation_url": "https://datafordeler.dk/dataoversigt/matriklen-mat/matriklen2-gaeldende-og-foreloebig-wfs/",
                    "licence": "CC BY 4.0, Geodatastyrelsen",
                    "called_by_search": key,
                },
                {
                    "id": "datafordeler_bbr",
                    "configured": key,
                    "authentication": "DATAFORDELER_API_KEY",
                    "documentation_url": "https://datafordeler.dk/dataoversigt/bygnings-og-boligregistret-bbr/bbr-wfs-entiteter/",
                    "licence": "Datafordeler BBR terms. Personal data may be included. CC BY was not stated on the service page.",
                    "called_by_search": key,
                },
                {
                    "id": "ejerfortegnelsen",
                    "configured": False,
                    "authentication": "OAuth after an approved data-access application. API keys are not accepted.",
                    "documentation_url": "https://datafordeler.dk/dataoversigt/ejerfortegnelsen-ejf/ejerfortegnelsen-graphql-skema/",
                    "licence": "Confidential register. Not queried.",
                    "called_by_search": False,
                },
                {
                    "id": "commercial",
                    "configured": self.commercial.configured,
                    "authentication": "COMMERCIAL_PROVIDER_URL and COMMERCIAL_PROVIDER_API_KEY",
                    "documentation_url": None,
                    "licence": "Set by the provider. Not required.",
                    "called_by_search": self.commercial.configured,
                },
            ],
        )

    def search(self, *, west: float, south: float, east: float, north: float, limit: int, opportunity: str, include_geometry: bool) -> OpportunitySearchResponse:
        self._validate(west, south, east, north)
        cache_key = f"{west:.5f},{south:.5f},{east:.5f},{north:.5f}|{limit}|{opportunity}|{include_geometry}|{self.cadastre.configured}|{self.commercial.configured}"
        cached = self.cache.get(cache_key)
        if isinstance(cached, dict):
            cached["cache_hit"] = True
            return OpportunitySearchResponse.model_validate(cached)

        observed = _now()
        sw = forward(west, south)
        ne = forward(east, north)
        projected = (min(sw[0], ne[0]), min(sw[1], ne[1]), max(sw[0], ne[0]), max(sw[1], ne[1]))
        frame_cql, local_cql = _attribute_filters(opportunity)
        parcel_limit = min(200, max(limit, 100))
        building_limit = 200

        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = {
                "frames": pool.submit(self._safe, self.plandata.municipal_frames, projected, limit, frame_cql),
                "local": pool.submit(self._safe, self.plandata.local_subareas, projected, limit, local_cql),
                "zones": pool.submit(self._safe, self.plandata.zones, projected, limit),
                "parcels": pool.submit(self.cadastre.parcels, projected, parcel_limit),
                "buildings": pool.submit(self.cadastre.buildings, projected, building_limit),
                "commercial": pool.submit(self.commercial.search, west, south, east, north, limit),
            }
            frames = jobs["frames"].result()
            local = jobs["local"].result()
            zones = jobs["zones"].result()
            parcels = jobs["parcels"].result()
            buildings = jobs["buildings"].result()
            commercial = jobs["commercial"].result()

        for page in (frames, local, zones):
            if isinstance(page, FeaturePage):
                _stamp(page, observed)
        sources = [
            _plan_status(frames, "plandata_kommuneplanramme"),
            _plan_status(local, "plandata_lokalplan"),
            _plan_status(zones, "plandata_zonekort"),
            _cadastre_status(parcels),
            _cadastre_status(buildings),
            _commercial_status(commercial),
        ]
        if sources and all(source.status == "error" for source in sources if source.id.startswith("plandata")):
            details = "; ".join(f"{source.id}: {source.detail}" for source in sources if source.id.startswith("plandata"))
            raise UpstreamError(f"Plandata.dk could not be queried. {details}")
        frame_features = frames.features if isinstance(frames, FeaturePage) else []
        local_features = local.features if isinstance(local, FeaturePage) else []
        zone_features = zones.features if isinstance(zones, FeaturePage) else []
        plan_areas = _select_plan_areas(opportunity, frame_features, local_features, zone_features, include_geometry)
        properties = _properties(
            parcels=parcels,
            buildings=buildings,
            commercial=commercial,
            frames=frame_features,
            local=local_features,
            zones=zone_features,
            west=west,
            south=south,
            east=east,
            north=north,
            limit=limit,
            opportunity=opportunity,
            include_geometry=include_geometry,
            observed=observed,
        )
        cadastre_ok = isinstance(parcels, CadastrePage) and parcels.status == "ok"
        commercial_ok = isinstance(commercial, CommercialPage) and commercial.status == "ok" and bool(properties)
        result_level = "property" if cadastre_ok or commercial_ok else "plan_area"
        response = OpportunitySearchResponse(
            query={
                "bbox": {"west": west, "south": south, "east": east, "north": north, "crs": "EPSG:4326"},
                "area_m2": round(bbox_area_m2(west, south, east, north)),
                "opportunity": opportunity,
                "limit": limit,
            },
            disclaimer=DISCLAIMER,
            result_level=result_level,
            cache_hit=False,
            attributions=_attributions(sources),
            sources=sources,
            plan_areas=plan_areas,
            properties=properties,
        )
        if any(source.status == "ok" and source.id.startswith("plandata") for source in sources):
            self.cache.set(cache_key, response.model_dump())
        return response

    def survey_point(
        self,
        lon: float,
        lat: float,
        *,
        bfe_numbers: list[int] | None = None,
        matrikelnumre: list[str] | None = None,
    ) -> PointSurvey:
        """Read the plans and the parcel that contain one WGS84 point.

        Matriklen is queried in a 200 m box so the address point can be matched
        to a parcel. BBR is then queried on that parcel's own box when the box
        stays under the area cap, because a building outside the first 200 m
        would otherwise be missing and the floor area would be left empty.
        A Plandata failure is returned on the survey. It does not raise.
        """
        west, south, east, north = point_buffer_bbox(lon, lat, 200)
        self._validate(west, south, east, north)
        observed = _now()
        projected = _projected_box(west, south, east, north)
        with ThreadPoolExecutor(max_workers=5) as pool:
            jobs = {
                "frames": pool.submit(self._safe, self.plandata.municipal_frames, projected, 30, None),
                "local": pool.submit(self._safe, self.plandata.local_subareas, projected, 30, None),
                "zones": pool.submit(self._safe, self.plandata.zones, projected, 30),
                "parcels": pool.submit(self.cadastre.parcels, projected, 80),
                "commercial": pool.submit(self.commercial.search, west, south, east, north, 20),
            }
            frames = jobs["frames"].result()
            local = jobs["local"].result()
            zones = jobs["zones"].result()
            parcels = jobs["parcels"].result()
            commercial = jobs["commercial"].result()
        for page in (frames, local, zones):
            if isinstance(page, FeaturePage):
                _stamp(page, observed)
        containing = _features_containing(parcels.features, lon, lat) if isinstance(parcels, CadastrePage) and parcels.status == "ok" else []
        building_box = projected
        building_window = (west, south, east, north)
        parcel_window_note = None
        # Score only the parcels that contain the address. A result limit must
        # not drop the matching parcel in favour of whichever features the WFS
        # returned first.
        parcel_page_for_score = parcels if isinstance(parcels, CadastrePage) else CadastrePage("datafordeler_matrikel", "error", "", "")
        if isinstance(parcels, CadastrePage) and parcels.status == "ok":
            parcel_page_for_score = CadastrePage(
                source_id=parcels.source_id,
                status=parcels.status,
                documentation_url=parcels.documentation_url,
                licence=parcels.licence,
                retrieved_at=parcels.retrieved_at,
                features=containing,
                matched=parcels.matched,
                truncated=parcels.truncated,
                detail=parcels.detail,
            )
        if containing:
            parcel_box = _features_projected_bbox(containing)
            if parcel_box is not None:
                expanded = (parcel_box[0] - 30, parcel_box[1] - 30, parcel_box[2] + 30, parcel_box[3] + 30)
                width = expanded[2] - expanded[0]
                height = expanded[3] - expanded[1]
                if width * height <= self.settings.max_area_m2:
                    building_box = expanded
                    building_window = _projected_box_to_lonlat(*expanded)
                else:
                    parcel_window_note = (
                        "The parcel box is above the area cap, so BBR was read only for the 200 m address buffer. "
                        "Floor area is not summed when the parcel continues outside that buffer."
                    )
        buildings = self.cadastre.buildings(building_box, 200)
        frame_features = frames.features if isinstance(frames, FeaturePage) else []
        local_features = local.features if isinstance(local, FeaturePage) else []
        zone_features = zones.features if isinstance(zones, FeaturePage) else []
        point = (lon, lat)
        plan_areas = [
            _plan_area(feature, False)
            for feature in (
                _containing(frame_features, point) + _containing(local_features, point) + _containing(zone_features, point)
            )
        ]
        properties = _properties(
            parcels=parcel_page_for_score,
            buildings=buildings,
            commercial=commercial,
            frames=frame_features,
            local=local_features,
            zones=zone_features,
            west=building_window[0],
            south=building_window[1],
            east=building_window[2],
            north=building_window[3],
            limit=max(len(containing), 1),
            opportunity="all",
            include_geometry=True,
            observed=observed,
        )
        selected, selection_note = _select_property(properties, lon, lat, bfe_numbers or [], matrikelnumre or [])
        if parcel_window_note and selected is not None and selected.existing_floor_area_m2.missing:
            selection_note = " ".join(part for part in (selection_note, parcel_window_note) if part)
        for item in properties:
            item.geometry = None
        for area in plan_areas:
            area.geometry = None
        plan_sources = [
            _plan_status(frames, "plandata_kommuneplanramme"),
            _plan_status(local, "plandata_lokalplan"),
            _plan_status(zones, "plandata_zonekort"),
        ]
        plan_errors = [source for source in plan_sources if source.status == "error"]
        if plan_sources and len(plan_errors) == len(plan_sources):
            planning_status = "error"
            planning_detail = "; ".join(f"{source.id}: {source.detail}" for source in plan_errors)
        elif plan_errors:
            planning_status = "ok"
            planning_detail = "Some plan layers failed. " + "; ".join(f"{source.id}: {source.detail}" for source in plan_errors)
        elif not plan_areas:
            planning_status = "ok"
            planning_detail = "No plan polygon in the address buffer contains this point."
        else:
            planning_status = "ok"
            planning_detail = None
        parcel_page = parcels if isinstance(parcels, CadastrePage) else CadastrePage("datafordeler_matrikel", "error", "", "", detail="Matriklen did not return a page.")
        if parcel_page.status == "ok" and selected is None:
            parcel_status = "not_found"
            parcel_detail = selection_note or "No parcel polygon contains the address point. A neighbouring parcel was not used."
        else:
            parcel_status = parcel_page.status
            parcel_detail = parcel_page.detail
        return PointSurvey(
            bbox={"west": west, "south": south, "east": east, "north": north, "crs": "EPSG:4326"},
            retrieved_at=observed,
            sources=[
                *plan_sources,
                _cadastre_status(parcel_page),
                _cadastre_status(buildings),
                _commercial_status(commercial),
            ],
            plan_areas=plan_areas,
            properties=properties,
            selected=selected,
            selection_note=selection_note,
            planning_status=planning_status,
            planning_detail=planning_detail,
            parcel_status=parcel_status,
            parcel_detail=parcel_detail,
            building_status=buildings.status,
            building_detail=buildings.detail,
        )

    def _validate(self, west: float, south: float, east: float, north: float) -> None:
        if not (west < east and south < north):
            raise InvalidRequest("west must be less than east, and south must be less than north.")
        if west < DENMARK_WEST or east > DENMARK_EAST or south < DENMARK_SOUTH or north > DENMARK_NORTH:
            raise InvalidRequest("The bounding box must lie inside Denmark (longitude 7.5–15.5, latitude 54.5–57.9).")
        area = bbox_area_m2(west, south, east, north)
        if area > self.settings.max_area_m2:
            raise InvalidRequest(
                f"The bounding box is about {area:.0f} m². The maximum for one search is {self.settings.max_area_m2:.0f} m²."
            )

    @staticmethod
    def _safe(fn, *args):
        try:
            return fn(*args)
        except UpstreamError as exc:
            return exc


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(page: FeaturePage, observed: str) -> None:
    if not page.retrieved_at:
        page.retrieved_at = observed
    for feature in page.features:
        if not feature.retrieved_at:
            feature.retrieved_at = page.retrieved_at


def _attribute_filters(opportunity: str) -> tuple[str | None, str | None]:
    if opportunity == "building_rights":
        return "bebygpct > 0", "bebygpct > 0"
    if opportunity == "subdivision":
        return None, "minuds > 0 OR udsbefor = true"
    return None, None


def _plan_status(page: FeaturePage | UpstreamError, source_id: str) -> SourceStatus:
    if isinstance(page, UpstreamError):
        return SourceStatus(id=source_id, status="error", documentation_url=DOC_URL, licence=LICENCE, detail=page.message)
    return SourceStatus(
        id=source_id,
        status="ok",
        documentation_url=page.documentation_url,
        licence=page.licence,
        feature_count=len(page.features),
        matched=page.matched,
        truncated=page.truncated,
        retrieved_at=page.retrieved_at or None,
    )


def _cadastre_status(page: CadastrePage) -> SourceStatus:
    return SourceStatus(
        id=page.source_id,
        status=page.status,  # type: ignore[arg-type]
        documentation_url=page.documentation_url,
        licence=page.licence,
        feature_count=len(page.features) if page.status == "ok" else None,
        matched=page.matched,
        truncated=page.truncated,
        retrieved_at=page.retrieved_at,
        detail=page.detail,
    )


def _commercial_status(page: CommercialPage) -> SourceStatus:
    return SourceStatus(
        id="commercial",
        status=page.status,  # type: ignore[arg-type]
        licence="Provider-specific. Optional.",
        feature_count=len(page.parcels) if page.status == "ok" else None,
        retrieved_at=page.retrieved_at,
        detail=page.detail,
    )


def _attributions(sources: list[SourceStatus]) -> list[str]:
    by_id = {source.id: source.status for source in sources}
    lines = []
    if any(by_id.get(name) == "ok" for name in ("plandata_kommuneplanramme", "plandata_lokalplan", "plandata_zonekort")):
        lines.append("Contains data from Plandata.dk. Municipal planning and Plan- og Landdistriktsstyrelsen layers are published as CC BY 4.0.")
    if by_id.get("datafordeler_matrikel") == "ok":
        lines.append("Indeholder data fra Geodatastyrelsen, Matriklen, CC BY 4.0.")
    if by_id.get("datafordeler_bbr") == "ok":
        lines.append("Contains data from Bygnings- og Boligregistret (BBR). This product is not endorsed by the register authority.")
    if by_id.get("commercial") == "ok":
        lines.append("Includes rows from the configured commercial provider, marked with that provider as source.")
    return lines


def _select_plan_areas(opportunity: str, frames: list[MapFeature], local: list[MapFeature], zones: list[MapFeature], include_geometry: bool) -> list[PlanArea]:
    chosen: list[MapFeature] = []
    if opportunity in {"all", "building_rights"}:
        chosen.extend(frames)
        chosen.extend(local)
    elif opportunity == "subdivision":
        chosen.extend(local)
    chosen.extend(zones)
    return [_plan_area(feature, include_geometry) for feature in chosen]


def _plan_area(feature: MapFeature, include_geometry: bool) -> PlanArea:
    props = feature.properties
    kind = _kind(feature.source_id)
    name = prop_value(props, "plannavn", "lp_plannavn", "zonestatus", "kommunenavn")
    plan_id = as_int(prop_value(props, "planid"))
    use_code = as_int(prop_value(props, "anvgen"))
    zone_code = as_int(prop_value(props, "fzone" if kind == "municipal_frame" else "zone"))
    zone_text = prop_value(props, "zonestatus")
    percentage = as_number(prop_value(props, "bebygpct"))
    basis = as_int(prop_value(props, "bebygpctaf"))
    minimum = as_number(prop_value(props, "minuds"))
    point = interior_point(feature.polygons)
    return PlanArea(
        id=feature.feature_id or str(plan_id or ""),
        kind=kind,
        name=_reported(name, feature, missing_reason="The feature has no plan name."),
        plan_id=_reported(plan_id, feature, missing_reason="The feature has no planid."),
        municipality_code=_reported(as_int(prop_value(props, "komnr")), feature, missing_reason="No municipality code on the feature."),
        use=_coded(use_code, GENERAL_USE, feature, "The feature has no general use code (anvgen).") if kind != "zone" else None,
        zone=_zone_value(zone_code, zone_text if isinstance(zone_text, str) else None, feature),
        building_percentage=_reported(percentage, feature, unit="percent", missing_reason="bebygpct is null on this feature.") if kind != "zone" else None,
        percentage_basis=_coded(basis, PERCENTAGE_BASIS, feature, "bebygpctaf is null on this feature.") if kind != "zone" else None,
        minimum_plot_m2=_reported(minimum, feature, unit="m2", missing_reason="minuds is null on this feature.") if kind == "local_plan_subarea" else None,
        subdivision_forbidden=_reported(as_bool(prop_value(props, "udsbefor")), feature, missing_reason="udsbefor is null on this feature.") if kind == "local_plan_subarea" else None,
        regulates_building_volume=_reported(_invert_bool(as_bool(prop_value(props, "iomfangreg"))), feature, missing_reason="iomfangreg is null on this feature.") if kind != "zone" else None,
        regulates_subdivision=_reported(_invert_bool(as_bool(prop_value(props, "iudstykreg"))), feature, missing_reason="iudstykreg is null on this feature.") if kind == "local_plan_subarea" else None,
        effective_date=_reported(_plan_date(prop_value(props, "datoikraft", "datoopdt")), feature, missing_reason="No effective date on this feature."),
        centroid=[round(point[0], 6), round(point[1], 6)] if point else None,
        geometry=_public_geometry(feature.polygons, feature.geometry) if include_geometry else None,
    )


def _kind(source_id: str) -> str:
    if source_id == "plandata_lokalplan":
        return "local_plan_subarea"
    if source_id == "plandata_zonekort":
        return "zone"
    return "municipal_frame"


def _properties(
    *,
    parcels: CadastrePage,
    buildings: CadastrePage,
    commercial: CommercialPage,
    frames: list[MapFeature],
    local: list[MapFeature],
    zones: list[MapFeature],
    west: float,
    south: float,
    east: float,
    north: float,
    limit: int,
    opportunity: str,
    include_geometry: bool,
    observed: str,
) -> list[PropertyOpportunity]:
    groups = _group_parcels(parcels, observed)
    _merge_commercial(groups, commercial, observed)
    if not groups:
        return []
    building_points = _building_points(buildings) if buildings.status == "ok" and not buildings.truncated else []
    rows = []
    for key, members in groups.items():
        row = _one_property(
            key,
            members,
            building_points=building_points,
            buildings=buildings,
            frames=frames,
            local=local,
            zones=zones,
            west=west,
            south=south,
            east=east,
            north=north,
            include_geometry=include_geometry,
        )
        if opportunity == "building_rights" and row.building_rights.potential is not True:
            continue
        if opportunity == "subdivision" and row.subdivision.potential is not True:
            continue
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


@dataclass
class _Member:
    feature_id: str
    bfe: int | None
    matrikelnummer: str | None
    ejerlav_code: str | None
    ejerlav_name: str | None
    area_m2: int | None
    faelleslod: bool | None
    polygons: list
    geometry: dict[str, Any] | None
    source: str
    source_url: str
    retrieved_at: str
    commercial: bool = False


def _group_parcels(page: CadastrePage, observed: str) -> dict[str, list[_Member]]:
    groups: dict[str, list[_Member]] = {}
    if page.status != "ok":
        return groups
    for feature in page.features:
        member = _member_from_cadastre(feature.properties, feature.geometry, feature.feature_id, feature.source, feature.source_url, feature.retrieved_at or page.retrieved_at or observed, commercial=False)
        if member is None:
            continue
        groups.setdefault(_group_key(member), []).append(member)
    return groups


def _merge_commercial(groups: dict[str, list[_Member]], page: CommercialPage, observed: str) -> None:
    if page.status != "ok":
        return
    for raw in page.parcels:
        geometry = raw.get("geometry") if isinstance(raw.get("geometry"), dict) else None
        member = _member_from_cadastre(
            raw,
            geometry,
            str(raw.get("id") or ""),
            page.name,
            page.source_url or "",
            page.retrieved_at or observed,
            commercial=True,
        )
        if member is None:
            centroid = raw.get("centroid")
            if isinstance(centroid, (list, tuple)) and len(centroid) >= 2:
                member = _Member(
                    feature_id=str(raw.get("id") or raw.get("bfe_nummer") or ""),
                    bfe=as_int(raw.get("bfe_nummer")),
                    matrikelnummer=_text(raw.get("matrikelnummer")),
                    ejerlav_code=_text(raw.get("ejerlav_code")),
                    ejerlav_name=_text(raw.get("ejerlav_name")),
                    area_m2=as_int(raw.get("plot_area_m2")),
                    faelleslod=as_bool(raw.get("faelleslod")),
                    polygons=[],
                    geometry=None,
                    source=page.name,
                    source_url=page.source_url or "",
                    retrieved_at=page.retrieved_at or observed,
                    commercial=True,
                )
                xy = to_projected(float(centroid[0]), float(centroid[1]))
                member.polygons = []
                member.feature_id = member.feature_id or "commercial"
                # Stash the centroid as a degenerate marker via geometry point for interior_point fallback.
                member.geometry = {"type": "Point", "coordinates": [float(centroid[0]), float(centroid[1])]}
                _ = xy
        if member is None or (member.bfe is None and member.matrikelnummer is None and not member.polygons and not (isinstance(member.geometry, dict) and member.geometry.get("type") == "Point")):
            continue
        key = _group_key(member)
        groups.setdefault(key, []).append(member)


def _member_from_cadastre(properties: dict[str, Any], geometry: dict[str, Any] | None, feature_id: str, source: str, source_url: str, retrieved_at: str, commercial: bool) -> _Member | None:
    bfe = as_int(prop(properties, "BFEnummer", "bfeNummer", "bfe_nummer", "samletFastEjendomBFEnummer", "SFEBFEnr"))
    matrikel = _text(prop(properties, "matrikelnummer"))
    area = as_int(prop(properties, "registreretAreal", "plot_area_m2"))
    polygons = polygons_from_geojson(geometry)
    if bfe is None and matrikel is None and not polygons:
        return None
    return _Member(
        feature_id=feature_id,
        bfe=bfe,
        matrikelnummer=matrikel,
        ejerlav_code=_text(prop(properties, "ejerlavskode", "ejerlav_code")),
        ejerlav_name=_text(prop(properties, "ejerlavsnavn", "ejerlav_name")),
        area_m2=area,
        faelleslod=as_bool(prop(properties, "faelleslod")),
        polygons=polygons,
        geometry=geometry,
        source=source,
        source_url=source_url,
        retrieved_at=retrieved_at,
        commercial=commercial,
    )


def _group_key(member: _Member) -> str:
    if member.bfe is not None:
        return f"bfe:{member.bfe}"
    if member.ejerlav_code and member.matrikelnummer:
        return f"matrikel:{member.ejerlav_code}:{member.matrikelnummer}"
    return f"feature:{member.source}:{member.feature_id}"


def _one_property(
    key: str,
    members: list[_Member],
    *,
    building_points: list[tuple[tuple[float, float], int | None, str | None, str, str, str]],
    buildings: CadastrePage,
    frames: list[MapFeature],
    local: list[MapFeature],
    zones: list[MapFeature],
    west: float,
    south: float,
    east: float,
    north: float,
    include_geometry: bool,
) -> PropertyOpportunity:
    public = [member for member in members if not member.commercial]
    commercial_members = [member for member in members if member.commercial]
    base = public or commercial_members
    source_member = base[0]
    polygons = [polygon for member in base for polygon in member.polygons]
    point = interior_point(polygons)
    if point is None:
        for member in base:
            if isinstance(member.geometry, dict) and member.geometry.get("type") == "Point":
                coords = member.geometry.get("coordinates")
                if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                    point = (float(coords[0]), float(coords[1]))
                    break
    areas = [member.area_m2 for member in base if member.area_m2 is not None]
    missing_area = any(member.area_m2 is None for member in base)
    plot_area = None if missing_area or not areas else sum(areas)
    bfe = next((member.bfe for member in base if member.bfe is not None), None)
    faelles = True if any(member.faelleslod is True for member in base) else (False if any(member.faelleslod is False for member in base) else None)
    road = any(isinstance(member.matrikelnummer, str) and member.matrikelnummer.lower().startswith("7000") for member in base)
    containing_frames = _containing(frames, point)
    containing_local = _containing(local, point)
    frame = _smallest(containing_frames)
    local_plan = _smallest(containing_local)
    zone_value, zone_label = _zone_for_point(zones, point)
    floor_area, floor_reason = _floor_area(polygons, building_points, buildings, west, south, east, north)
    percentage, basis_code, basis_label, percentage_reason = _percentage(frame, local_plan)
    minimum, forbidden, regulates_subdivision, minimum_reason = _subdivision_inputs(local_plan)
    overlap = ""
    if len(containing_frames) > 1 or len(containing_local) > 1:
        overlap = " When several plan polygons contain the point, the smallest polygon is the one whose attributes are used. That is a geometric choice, not a legal precedence rule."
    rights = building_rights(
        plot_area_m2=plot_area,
        existing_floor_m2=floor_area,
        percentage=percentage,
        basis_code=basis_code,
        basis_label=basis_label,
        floor_area_missing_reason=floor_reason,
        percentage_missing_reason=percentage_reason,
        zone_label=zone_label,
    )
    if overlap and rights.uncertainty:
        rights = BuildingRights(rights.potential, rights.confidence, rights.method, rights.uncertainty + overlap, rights.theoretical_max_floor_m2, rights.residual_floor_m2)
    split = subdivision(
        plot_area_m2=plot_area,
        minimum_plot_m2=minimum,
        forbidden=forbidden,
        regulates_subdivision=regulates_subdivision,
        zone_label=zone_label,
        faelleslod=faelles,
        road_parcel=road,
        minimum_missing_reason=minimum_reason,
    )
    if overlap and split.uncertainty:
        split = Subdivision(split.potential, split.confidence, split.method, split.uncertainty + overlap, split.minimum_plot_m2, split.plots_at_minimum)
    plot_source = source_member
    commercial_area = next((member.area_m2 for member in commercial_members if member.area_m2 is not None), None)
    commercial_source = commercial_members[0] if commercial_members else None
    return PropertyOpportunity(
        id=key,
        bfe_nummer=_from_member(bfe, plot_source, missing_reason=BFE_MISSING),
        plot_area_m2=_from_member(plot_area, plot_source, unit="m2", missing_reason="registreretAreal was missing on at least one joined parcel, so the areas were not summed.", confidence="derived" if plot_area is not None and len(base) > 1 else "reported"),
        existing_floor_area_m2=_floor_sourced(floor_area, floor_reason, buildings),
        cadastral_parcels=[_parcel(member) for member in base],
        municipal_frame=_plan_area(frame, include_geometry) if frame else None,
        other_municipal_frames=[item.feature_id for item in containing_frames if item is not frame],
        local_plan=_plan_area(local_plan, include_geometry) if local_plan else None,
        other_local_plans=[item.feature_id for item in containing_local if item is not local_plan],
        zone=zone_value,
        centroid=[round(point[0], 6), round(point[1], 6)] if point else None,
        geometry=_public_geometry(polygons, None) if include_geometry and polygons else None,
        building_rights=_estimate(rights.potential, rights.confidence, rights.method, rights.uncertainty, {
            "plot_area_m2": _from_member(plot_area, plot_source, unit="m2", missing_reason="Registered area is missing."),
            "existing_floor_area_m2": _floor_sourced(floor_area, floor_reason, buildings),
            "building_percentage": _percentage_sourced(percentage, percentage_reason, local_plan or frame),
            "percentage_basis": _basis_sourced(basis_code, basis_label, local_plan or frame),
        }, {
            "theoretical_max_floor_m2": rights.theoretical_max_floor_m2,
            "residual_floor_m2": rights.residual_floor_m2,
        }),
        subdivision=_estimate(split.potential, split.confidence, split.method, split.uncertainty, {
            "plot_area_m2": _from_member(plot_area, plot_source, unit="m2", missing_reason="Registered area is missing."),
            "minimum_plot_m2": _minimum_sourced(minimum, minimum_reason, local_plan),
            "subdivision_forbidden": _bool_sourced(forbidden, local_plan, "udsbefor is null."),
            "zone": zone_value,
        }, {"plots_at_published_minimum": split.plots_at_minimum}),
        commercial_plot_area_m2=_from_member(commercial_area, commercial_source, unit="m2", missing_reason="The commercial provider did not send plot_area_m2.") if commercial_source and public else None,
    )


def _containing(features: list[MapFeature], point: tuple[float, float] | None) -> list[MapFeature]:
    if point is None:
        return []
    return [feature for feature in features if feature.polygons and point_in_polygons(point[0], point[1], feature.polygons)]


def _smallest(features: list[MapFeature]) -> MapFeature | None:
    if not features:
        return None
    def area(feature: MapFeature) -> float:
        value = polygon_area_m2(feature.polygons)
        return value if value is not None else float("inf")
    return min(features, key=area)


def _zone_for_point(zones: list[MapFeature], point: tuple[float, float] | None) -> tuple[SourcedValue, str | None]:
    if point is None:
        return SourcedValue(value=None, source="Plandata.dk WFS theme_pdk_zonekort_v", source_url="https://geoserver.plandata.dk/geoserver/wfs", retrieved_at=_now(), confidence="missing", missing=True, missing_reason="The parcel has no geometry, so it cannot be placed in a zone."), None
    hits = _containing(zones, point)
    if not hits:
        return SourcedValue(value=None, source="Plandata.dk WFS theme_pdk_zonekort_v", source_url="https://geoserver.plandata.dk/geoserver/wfs", retrieved_at=_now(), confidence="missing", missing=True, missing_reason="No zone polygon contains this point."), None
    labels = []
    for feature in hits:
        text = prop_value(feature.properties, "zonestatus")
        code = as_int(prop_value(feature.properties, "zone"))
        labels.append(text if isinstance(text, str) and text else label(ZONE_STATUS, code))
    unique = {item for item in labels if item}
    feature = hits[0]
    if len(unique) != 1:
        return _reported(None, feature, missing_reason=f"More than one zone label contains this point: {sorted(unique) or labels}."), None
    chosen = next(iter(unique))
    code = as_int(prop_value(feature.properties, "zone"))
    return _reported({"code": code, "label": chosen}, feature, missing_reason="No zone label contains this point."), chosen


def _floor_area(polygons, building_points, buildings: CadastrePage, west, south, east, north) -> tuple[int | None, str | None]:
    if buildings.status == "credentials_required":
        return None, "BBR was not queried because DATAFORDELER_API_KEY is not set."
    if buildings.status != "ok":
        return None, buildings.detail or "BBR did not return buildings."
    if buildings.truncated:
        return None, "The BBR response was truncated, so existing floor area would be incomplete. It is left empty."
    if not polygons:
        return None, "The parcel has no polygon, so building points cannot be matched to it."
    if not geometry_inside_bbox(polygons, west, south, east, north):
        return None, "The parcel is not fully inside the search window, so buildings outside the window were not requested."
    inside = []
    for point, area, status, _source, _url, _when in building_points:
        if point_in_polygons(point[0], point[1], polygons):
            inside.append((area, status))
    if not inside:
        return 0, None
    existing_areas = []
    existing_missing_area = False
    for area, status in inside:
        kind = _building_status(status)
        if kind != "existing":
            continue
        if area is None:
            existing_missing_area = True
        else:
            existing_areas.append(area)
    if existing_missing_area:
        return None, (
            "An Opført or Gældende building inside the parcel has no byg038SamletBygningsareal. "
            "Floor area is not summed from a partial set and is not assumed to be zero."
        )
    if not existing_areas:
        return None, (
            "No building inside the parcel is Opført (6) or Gældende (7) with byg038SamletBygningsareal. "
            "Other lifecycle statuses are not counted, and floor area is not assumed to be zero."
        )
    return sum(existing_areas), None


def _building_points(page: CadastrePage):
    points = []
    for feature in page.features:
        point = _feature_point(feature.geometry, feature.properties)
        if point is None:
            continue
        area = as_int(prop(feature.properties, "byg038SamletBygningsareal"))
        status = prop(feature.properties, "status")
        status_text = str(status) if status is not None else None
        points.append((point, area, status_text, feature.source, feature.source_url, feature.retrieved_at or page.retrieved_at or ""))
    return points


def _feature_point(geometry: dict[str, Any] | None, properties: dict[str, Any]):
    if isinstance(geometry, dict) and geometry.get("type") == "Point":
        coords = geometry.get("coordinates")
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            return to_projected(float(coords[0]), float(coords[1]))
    raw = prop(properties, "byg404Koordinat")
    if isinstance(raw, dict) and raw.get("type") == "Point":
        coords = raw.get("coordinates")
        if isinstance(coords, (list, tuple)) and len(coords) >= 2:
            return to_projected(float(coords[0]), float(coords[1]))
    if isinstance(raw, (list, tuple)) and len(raw) >= 2 and not isinstance(raw[0], (list, tuple, dict)):
        return to_projected(float(raw[0]), float(raw[1]))
    if isinstance(raw, str):
        numbers = [float(item) for item in __import__("re").findall(r"-?\d+(?:\.\d+)?", raw)]
        if len(numbers) >= 2:
            return to_projected(numbers[0], numbers[1])
    polygons = polygons_from_geojson(geometry)
    if polygons:
        point = interior_point(polygons)
        if point is not None:
            return to_projected(point[0], point[1])
    return None


# BBR lifecycle on bygning_current. The WFS guide says _current also contains
# historical and shelved objects, and that status is the lifecycle to filter.
# D0180 lists 6 as Opført and 7 as Gældende. Both count as existing floor area.
# Any other known lifecycle is excluded. An unknown value is not treated as zero.
_EXISTING_BUILDING_STATUS = {"gældende", "gaeldende", "opført", "opfoert", "6", "7"}
_EXCLUDED_BUILDING_STATUS = {
    "1", "start",
    "2", "projekteret",
    "3", "under opførsel", "under opforsel", "under opførelse", "under opfoerelse",
    "4", "sagsgrund",
    "5", "oprettet",
    "8", "godkendt",
    "9", "afsluttet",
    "10", "historisk",
    "11", "fejlregistreret",
    "12", "midlertidig afsluttet",
    "13", "delvis afsluttet",
    "14", "henlagt",
    "19", "foreløbig", "foreloebig",
}


def _building_status(status: str | None) -> str:
    if status is None:
        return "missing"
    text = " ".join(status.strip().casefold().replace("(", " ").replace(")", " ").split())
    if text in _EXISTING_BUILDING_STATUS:
        return "existing"
    if text in _EXCLUDED_BUILDING_STATUS:
        return "excluded"
    head = text.split(" ", 1)[0].strip(".")
    if head in _EXISTING_BUILDING_STATUS:
        return "existing"
    if head in _EXCLUDED_BUILDING_STATUS:
        return "excluded"
    return "unknown"


def _percentage(frame: MapFeature | None, local_plan: MapFeature | None) -> tuple[float | None, int | None, str | None, str | None]:
    # A containing local plan is more specific than the municipal frame. If it
    # publishes no percentage, the frame percentage is not substituted.
    feature = local_plan or frame
    if feature is None:
        return None, None, None, "No municipal frame or local-plan subarea contains this point."
    percentage = as_number(prop_value(feature.properties, "bebygpct"))
    basis = as_int(prop_value(feature.properties, "bebygpctaf"))
    if percentage is not None:
        return percentage, basis, label(PERCENTAGE_BASIS, basis), None
    if as_bool(prop_value(feature.properties, "iomfangreg")) is True:
        return None, None, None, "The plan feature that contains this point says it does not regulate building volume (iomfangreg), and bebygpct is null."
    if local_plan is not None:
        return None, None, None, "The local-plan subarea that contains this point has no bebygpct. The municipal-frame percentage is not substituted."
    return None, None, None, "bebygpct is null on the municipal plan frame that contains this point."


def _subdivision_inputs(local_plan: MapFeature | None) -> tuple[float | None, bool | None, bool | None, str | None]:
    if local_plan is None:
        return None, None, None, "No local-plan subarea contains this point, so minuds and udsbefor are unknown."
    minimum = as_number(prop_value(local_plan.properties, "minuds"))
    forbidden = as_bool(prop_value(local_plan.properties, "udsbefor"))
    not_regulated_here = as_bool(prop_value(local_plan.properties, "iudstykreg"))
    reason = None
    if minimum is None:
        reason = "minuds is null on the local-plan subarea that contains this point."
    return minimum, forbidden, not_regulated_here, reason


def _percentage_sourced(percentage: float | None, reason: str | None, feature: MapFeature | None) -> SourcedValue:
    if feature is None:
        return SourcedValue(value=None, unit="percent", source="Plandata.dk", source_url="https://geoserver.plandata.dk/geoserver/wfs", retrieved_at=_now(), confidence="missing", missing=True, missing_reason=reason)
    return _reported(percentage, feature, unit="percent", missing_reason=reason or "bebygpct is null.")


def _basis_sourced(code: int | None, basis_label: str | None, feature: MapFeature | None) -> SourcedValue:
    value = None if code is None else {"code": code, "label": basis_label}
    if feature is None:
        return SourcedValue(value=None, source="Plandata.dk", source_url="https://geoserver.plandata.dk/geoserver/wfs", retrieved_at=_now(), confidence="missing", missing=True, missing_reason="No plan feature contains this point.")
    return _reported(value, feature, missing_reason="bebygpctaf is null.")


def _minimum_sourced(minimum: float | None, reason: str | None, feature: MapFeature | None) -> SourcedValue:
    if feature is None:
        return SourcedValue(value=None, unit="m2", source="Plandata.dk", source_url="https://geoserver.plandata.dk/geoserver/wfs", retrieved_at=_now(), confidence="missing", missing=True, missing_reason=reason)
    return _reported(minimum, feature, unit="m2", missing_reason=reason or "minuds is null.")


def _bool_sourced(value: bool | None, feature: MapFeature | None, reason: str) -> SourcedValue:
    if feature is None:
        return SourcedValue(value=None, source="Plandata.dk", source_url="https://geoserver.plandata.dk/geoserver/wfs", retrieved_at=_now(), confidence="missing", missing=True, missing_reason="No local-plan subarea contains this point.")
    return _reported(value, feature, missing_reason=reason)


def _floor_sourced(floor_area: int | None, reason: str | None, buildings: CadastrePage) -> SourcedValue:
    if floor_area is None:
        return SourcedValue(
            value=None,
            unit="m2",
            source="BBR WFS bygning_current, field byg038SamletBygningsareal",
            source_url=buildings.features[0].source_url if buildings.features else "https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS",
            retrieved_at=buildings.retrieved_at or _now(),
            confidence="missing",
            missing=True,
            missing_reason=reason,
        )
    return SourcedValue(
        value=floor_area,
        unit="m2",
        source="BBR WFS bygning_current, field byg038SamletBygningsareal, summed for status Opført or Gældende",
        source_url=buildings.features[0].source_url if buildings.features else "https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS",
        retrieved_at=buildings.retrieved_at or _now(),
        confidence="derived",
        missing=False,
    )


def _estimate(potential, confidence, method, uncertainty, inputs, results) -> Estimate:
    sourced_results = {}
    for name, value in results.items():
        if value is None:
            sourced_results[name] = SourcedValue(
                value=None,
                unit="m2",
                source="calculated from the inputs",
                retrieved_at=_now(),
                confidence="missing",
                missing=True,
                missing_reason=uncertainty,
            )
        else:
            sourced_results[name] = SourcedValue(
                value=round(value, 1) if isinstance(value, float) else value,
                unit="m2" if "m2" in name or "floor" in name or "plot" in name else None,
                source="calculated from the inputs",
                retrieved_at=_now(),
                confidence="derived",
                missing=False,
            )
    return Estimate(
        method=method,
        potential=potential,
        confidence=confidence,  # type: ignore[arg-type]
        uncertainty=uncertainty,
        inputs=inputs,
        results=sourced_results,
    )


def _parcel(member: _Member) -> CadastralParcel:
    return CadastralParcel(
        feature_id=member.feature_id or None,
        matrikelnummer=_from_member(member.matrikelnummer, member, missing_reason="matrikelnummer was not on the feature."),
        ejerlav_code=_from_member(member.ejerlav_code, member, missing_reason="ejerlavskode was not on the feature."),
        ejerlav_name=_from_member(member.ejerlav_name, member, missing_reason="ejerlavsnavn was not on the feature."),
        registered_area_m2=_from_member(member.area_m2, member, unit="m2", missing_reason="registreretAreal was not on the feature."),
        bfe_nummer=_from_member(member.bfe, member, missing_reason=BFE_MISSING),
        faelleslod=_from_member(member.faelleslod, member, missing_reason="faelleslod was not on the feature."),
    )


def _from_member(value, member: _Member | None, *, unit: str | None = None, missing_reason: str, confidence: str = "reported") -> SourcedValue:
    if member is None:
        return SourcedValue(value=None, unit=unit, source="not available", retrieved_at=_now(), confidence="missing", missing=True, missing_reason=missing_reason)
    if value is None:
        return SourcedValue(value=None, unit=unit, source=member.source, source_url=member.source_url or None, retrieved_at=member.retrieved_at, confidence="missing", missing=True, missing_reason=missing_reason)
    return SourcedValue(value=value, unit=unit, source=member.source, source_url=member.source_url or None, retrieved_at=member.retrieved_at, confidence=confidence, missing=False)  # type: ignore[arg-type]


def _reported(value, feature: MapFeature, *, unit: str | None = None, missing_reason: str) -> SourcedValue:
    if value is None:
        return SourcedValue(value=None, unit=unit, source=feature.source, source_url=feature.source_url, retrieved_at=feature.retrieved_at, confidence="missing", missing=True, missing_reason=missing_reason)
    return SourcedValue(value=value, unit=unit, source=feature.source, source_url=feature.source_url, retrieved_at=feature.retrieved_at, confidence="reported", missing=False)


def _coded(code: int | None, table: dict[int, str], feature: MapFeature, missing_reason: str) -> SourcedValue:
    if code is None:
        return _reported(None, feature, missing_reason=missing_reason)
    return _reported({"code": code, "label": label(table, code)}, feature, missing_reason=missing_reason)


def _zone_value(code: int | None, text: str | None, feature: MapFeature) -> SourcedValue:
    if code is None and not text:
        return _reported(None, feature, missing_reason="No zone code on this feature.")
    shown = text or label(ZONE_STATUS, code)
    return _reported({"code": code, "label": shown}, feature, missing_reason="No zone code on this feature.")


def _public_geometry(polygons, original: dict[str, Any] | None) -> dict[str, Any] | None:
    if polygons:
        coordinates = []
        for rings in polygons:
            coordinates.append([[[round(lon, 6), round(lat, 6)] for lon, lat in (to_lonlat(x, y) for x, y in ring)] for ring in rings])
        if len(coordinates) == 1:
            return {"type": "Polygon", "coordinates": coordinates[0]}
        return {"type": "MultiPolygon", "coordinates": coordinates}
    return original


def prop_value(properties: dict[str, Any], *names: str) -> Any:
    return prop(properties, *names)


def as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            number = float(value.strip().replace(" ", ""))
        except ValueError:
            return None
        return int(number) if number.is_integer() else None
    return None


def as_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(" ", ""))
        except ValueError:
            return None
    return None


def as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in {"true", "1", "ja"}:
            return True
        if text in {"false", "0", "nej"}:
            return False
    return None


def _invert_bool(value: bool | None) -> bool | None:
    if value is None:
        return None
    return not value


def _plan_date(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[0:4]}-{text[4:6]}-{text[6:8]}"
    return text


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _projected_box(west: float, south: float, east: float, north: float) -> tuple[float, float, float, float]:
    sw = forward(west, south)
    ne = forward(east, north)
    return (min(sw[0], ne[0]), min(sw[1], ne[1]), max(sw[0], ne[0]), max(sw[1], ne[1]))


def _projected_box_to_lonlat(minx: float, miny: float, maxx: float, maxy: float) -> tuple[float, float, float, float]:
    corners = [inverse(minx, miny), inverse(maxx, miny), inverse(maxx, maxy), inverse(minx, maxy)]
    lons = [lon for lon, _lat in corners]
    lats = [lat for _lon, lat in corners]
    return min(lons), min(lats), max(lons), max(lats)


def _features_containing(features: list, lon: float, lat: float) -> list:
    hits = []
    for feature in features:
        polygons = polygons_from_geojson(feature.geometry)
        if polygons and point_in_polygons(lon, lat, polygons):
            hits.append(feature)
    return hits


def _features_projected_bbox(features: list) -> tuple[float, float, float, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for feature in features:
        for rings in polygons_from_geojson(feature.geometry):
            for x, y in rings[0]:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return min(xs), min(ys), max(xs), max(ys)


def _property_contains(candidate: PropertyOpportunity, lon: float, lat: float) -> bool:
    if not candidate.geometry:
        return False
    polygons = polygons_from_geojson(candidate.geometry)
    return bool(polygons) and point_in_polygons(lon, lat, polygons)


def _select_property(
    properties: list[PropertyOpportunity],
    lon: float,
    lat: float,
    bfe_numbers: list[int],
    matrikelnumre: list[str],
) -> tuple[PropertyOpportunity | None, str | None]:
    pool = [item for item in properties if _property_contains(item, lon, lat)]
    if not pool:
        return None, "No parcel polygon contains the address point. A neighbouring parcel was not used."
    # A missing cadastre BFE is not a mismatch. Boligsiden's BFE is only used
    # when the parcel itself carries a BFE number.
    if bfe_numbers and any(item.bfe_nummer.value is not None for item in pool):
        matched = [item for item in pool if item.bfe_nummer.value in set(bfe_numbers)]
        if not matched:
            return None, "No parcel at the address point has the BFE number from Boligsiden. A neighbouring parcel was not used."
        pool = matched
    wanted = {item.casefold() for item in matrikelnumre if item}
    if wanted:
        matched = []
        for item in pool:
            numbers = {(parcel.matrikelnummer.value or "").casefold() for parcel in item.cadastral_parcels}
            if numbers & wanted:
                matched.append(item)
        if not matched:
            return None, "No parcel at the address point has the Tingbog matrikelnummer. A neighbouring parcel was not used."
        pool = matched
    if len(pool) == 1:
        return pool[0], None
    return None, "More than one parcel contains the address point, and the registers do not identify a single one."

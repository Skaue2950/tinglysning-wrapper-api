"""Response models for the geographic opportunity search.

A sourced value is a register fact. An estimate is arithmetic on those facts.
Neither one is filled in when the register did not provide an input.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class SourcedValue(BaseModel):
    value: Any = None
    unit: str | None = None
    source: str
    source_url: str | None = None
    retrieved_at: str
    confidence: Literal["reported", "derived", "missing"]
    missing: bool = False
    missing_reason: str | None = None


class Estimate(BaseModel):
    kind: Literal["estimate"] = "estimate"
    method: str
    potential: bool | None = Field(
        None,
        description="Arithmetic result of the published method. Null when an input is missing.",
    )
    confidence: Literal["low", "missing"]
    uncertainty: str
    not_an_official_determination: Literal[True] = True
    inputs: dict[str, SourcedValue]
    results: dict[str, SourcedValue]


class SourceStatus(BaseModel):
    id: str
    status: Literal["ok", "credentials_required", "not_configured", "error", "unauthorized", "not_called", "not_collected", "not_applicable"]
    documentation_url: str | None = None
    licence: str | None = None
    feature_count: int | None = None
    matched: int | None = None
    truncated: bool = False
    retrieved_at: str | None = None
    detail: str | None = None


class PlanArea(BaseModel):
    id: str
    kind: Literal["municipal_frame", "local_plan_subarea", "zone"]
    name: SourcedValue
    plan_id: SourcedValue
    municipality_code: SourcedValue | None = None
    use: SourcedValue | None = None
    zone: SourcedValue | None = None
    building_percentage: SourcedValue | None = None
    percentage_basis: SourcedValue | None = None
    minimum_plot_m2: SourcedValue | None = None
    subdivision_forbidden: SourcedValue | None = None
    regulates_building_volume: SourcedValue | None = None
    regulates_subdivision: SourcedValue | None = None
    effective_date: SourcedValue | None = None
    centroid: list[float] | None = Field(None, description="WGS84 longitude, latitude. Derived from the published geometry.")
    geometry: dict[str, Any] | None = None


class CadastralParcel(BaseModel):
    feature_id: str | None = None
    matrikelnummer: SourcedValue
    ejerlav_code: SourcedValue
    ejerlav_name: SourcedValue
    registered_area_m2: SourcedValue
    bfe_nummer: SourcedValue
    faelleslod: SourcedValue


class PropertyOpportunity(BaseModel):
    id: str
    bfe_nummer: SourcedValue
    plot_area_m2: SourcedValue
    existing_floor_area_m2: SourcedValue
    cadastral_parcels: list[CadastralParcel]
    municipal_frame: PlanArea | None = None
    other_municipal_frames: list[str] = Field(default_factory=list)
    local_plan: PlanArea | None = None
    other_local_plans: list[str] = Field(default_factory=list)
    zone: SourcedValue
    centroid: list[float] | None = None
    geometry: dict[str, Any] | None = None
    building_rights: Estimate
    subdivision: Estimate
    commercial_plot_area_m2: SourcedValue | None = None


class OpportunitySearchResponse(BaseModel):
    query: dict[str, Any]
    disclaimer: str
    result_level: Literal["plan_area", "property"]
    cache_hit: bool = False
    attributions: list[str]
    sources: list[SourceStatus]
    plan_areas: list[PlanArea]
    properties: list[PropertyOpportunity]


class OpportunitySourcesResponse(BaseModel):
    sources: list[dict[str, Any]]
    disclaimer: str

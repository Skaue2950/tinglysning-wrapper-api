"""Response models for Deal-radar.

A sourced value is a register fact. A deal signal is arithmetic on those facts.
Missing inputs stay null, with a reason. Nothing is filled with demonstration data.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.opportunity.models import SourceStatus, SourcedValue


class AreaResolution(BaseModel):
    query: str | None = None
    kind: Literal["bbox", "postcode", "place", "street"]
    label: str
    bbox: dict[str, Any]
    area_m2: int
    clipped: bool = False
    original_area_m2: int | None = None
    source: str
    source_url: str | None = None
    retrieved_at: str
    confidence: Literal["reported", "derived", "missing"]
    note: str | None = None
    alternatives: list[str] = Field(default_factory=list)


class DealSignal(BaseModel):
    id: str
    title: str
    tag: str | None = None
    score: float | None = Field(None, description="0–100 contribution. Null when an input is missing.")
    weight: float
    value: Any = None
    unit: str | None = None
    confidence: Literal["low", "missing", "reported", "derived"]
    method: str
    missing_reason: str | None = None
    inputs: dict[str, SourcedValue] = Field(default_factory=dict)


class DealScore(BaseModel):
    value: int | None = Field(None, description="Composite Deal Score 0–100. Null when no signal could be scored.")
    completeness: float = Field(description="Share of the score weights that had observed inputs, 0–1.")
    confidence: Literal["low", "medium", "high", "missing"]
    method: str
    available_signals: list[str] = Field(default_factory=list)
    missing_signals: list[str] = Field(default_factory=list)


class CompanySummary(BaseModel):
    name: str
    cvr_nummer: str | None = None
    status: str | None = None
    industry: str | None = None
    advertising_protected: bool | None = None
    source: str
    retrieved_at: str
    detail: str | None = None


class RadarDeal(BaseModel):
    rank: int
    id: str
    address: SourcedValue
    dossier_query: str | None = None
    bfe_nummer: SourcedValue
    matrikelnummer: SourcedValue
    plot_area_m2: SourcedValue
    existing_floor_area_m2: SourcedValue
    latest_sale_dkk: SourcedValue
    latest_sale_date: SourcedValue
    price_per_sqm: SourcedValue
    neighbourhood_m2_price: SourcedValue
    public_valuation_dkk: SourcedValue
    mortgage_principal_dkk: SourcedValue
    years_since_sale: SourcedValue
    owner_kind: SourcedValue
    owner_name: SourcedValue
    company: CompanySummary | None = None
    estimated_uplift_dkk: SourcedValue
    deal_score: DealScore
    tags: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    signals: list[DealSignal] = Field(default_factory=list)
    enriched: bool = False
    centroid: list[float] | None = None
    geometry: dict[str, Any] | None = None


class RadarScanResponse(BaseModel):
    query: dict[str, Any]
    retrieved_at: str
    cache_hit: bool = False
    disclaimer: str
    area: AreaResolution
    strategy: str
    limit: int
    enrich_top: int
    discovered: int
    shortlisted: int
    enriched: int
    attributions: list[str]
    sources: list[SourceStatus]
    deals: list[RadarDeal]
    plan_area_count: int = 0

"""Two-stage Deal-radar scan. Registers are queried on demand and not stored.

Stage 1 reuses the federated opportunity search. Stage 2 enriches only the
shortlisted properties, with bounded concurrency and the existing TTL caches.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from statistics import median
from typing import Any

from app.cache import TTLCache
from app.cvr import CvrClient, owner_kind
from app.dossier import _mortgage_sum
from app.errors import TinglysningError, UpstreamError
from app.opportunity.models import SourceStatus, SourcedValue
from app.opportunity.service import OpportunityService
from app.radar.area import AreaResolver
from app.radar.geoaddr import GeoAddressClient
from app.radar.models import CompanySummary, RadarDeal, RadarScanResponse
from app.radar.scoring import ScoreInputs, matches_strategy, score_deal, years_since
from app.sales import SalesService

DISCLAIMER = (
    "Deal-radar rangerer ejendomme ud fra offentlige registre i ét kortudsnit. "
    "Deal Score er et gennemsigtigt skøn, ikke en vurdering og ikke en tilladelse. "
    "En manglende værdi er ikke udfyldt og ikke erstattet af et eksempel. "
    "CVR slås kun op, når ejeren i tingbogen er et selskab. "
    "Opslag på sociale medier indgår ikke."
)

TINGBOG_SOURCE = "tinglysning.dk Tingbog"
TINGBOG_URL = "https://www.tinglysning.dk"
BOLIGSIDEN_URL = "https://api.boligsiden.dk"
DISCOVERY_LIMIT = 250
ENRICH_WORKERS = 4
COMP_SAMPLE = 5


class RadarService:
    def __init__(
        self,
        opportunity: OpportunityService,
        lookup: Any,
        sales: SalesService,
        cvr: CvrClient,
        resolver: AreaResolver,
        geo: GeoAddressClient,
        cache: TTLCache | None = None,
        *,
        timeout: float = 30.0,
    ):
        self.opportunity = opportunity
        self.lookup = lookup
        self.sales = sales
        self.cvr = cvr
        self.resolver = resolver
        self.geo = geo
        self.timeout = timeout
        ttl = float(os.environ.get("RADAR_CACHE_TTL", os.environ.get("OPPORTUNITY_CACHE_TTL", os.environ.get("TINGLYSNING_CACHE_TTL", "600"))))
        self.cache = cache if cache is not None else TTLCache(ttl, max_items=64)

    @classmethod
    def from_env(cls, opportunity: OpportunityService, lookup: Any, sales: SalesService) -> RadarService:
        geo = GeoAddressClient.from_env()
        max_area = opportunity.settings.max_area_m2
        resolver = AreaResolver(geo, sales.client, max_area_m2=max_area)
        return cls(opportunity, lookup, sales, CvrClient.from_env(), resolver, geo)

    def close(self) -> None:
        self.cvr.close()
        self.geo.close()

    def scan(
        self,
        *,
        q: str | None = None,
        west: float | None = None,
        south: float | None = None,
        east: float | None = None,
        north: float | None = None,
        strategy: str = "all",
        limit: int = 20,
        enrich_top: int = 8,
        include_geometry: bool = False,
    ) -> RadarScanResponse:
        area = self.resolver.resolve(q=q, west=west, south=south, east=east, north=north)
        cache_key = (
            f"{area.bbox['west']:.5f},{area.bbox['south']:.5f},{area.bbox['east']:.5f},{area.bbox['north']:.5f}"
            f"|{strategy}|{limit}|{enrich_top}|{int(include_geometry)}|{self.opportunity.cadastre.configured}"
        )
        cached = self.cache.get(cache_key)
        if isinstance(cached, dict):
            cached["cache_hit"] = True
            return RadarScanResponse.model_validate(cached)

        retrieved = _now()
        discovery_error = None
        try:
            discovery = self.opportunity.search(
                west=area.bbox["west"],
                south=area.bbox["south"],
                east=area.bbox["east"],
                north=area.bbox["north"],
                limit=DISCOVERY_LIMIT,
                opportunity=_discovery_opportunity(strategy),
                include_geometry=True,
            )
        except (UpstreamError, TinglysningError) as exc:
            discovery = None
            discovery_error = exc.message

        if discovery is not None:
            sources = list(discovery.sources)
        else:
            sources = [
                SourceStatus(id="plandata", status="error", detail=discovery_error or "Plandata was not queried."),
                SourceStatus(
                    id="datafordeler_matrikel",
                    status="ok" if self.opportunity.cadastre.configured else "credentials_required",
                    detail=None if self.opportunity.cadastre.configured else "Set DATAFORDELER_API_KEY. Matrikel is not queried without it.",
                ),
                SourceStatus(
                    id="datafordeler_bbr",
                    status="ok" if self.opportunity.cadastre.configured else "credentials_required",
                    detail=None if self.opportunity.cadastre.configured else "Set DATAFORDELER_API_KEY. BBR is not queried without it.",
                ),
            ]
        sources.append(
            SourceStatus(
                id="area_resolution",
                status="ok",
                documentation_url=area.source_url,
                retrieved_at=area.retrieved_at,
                detail=area.note or area.source,
            )
        )
        properties = list(discovery.properties) if discovery is not None else []
        ranked_stage1 = sorted(properties, key=_stage1_key, reverse=True)
        ranked_stage1 = _prefer_strategy(ranked_stage1, strategy)
        shortlist = ranked_stage1[: max(enrich_top, limit)]
        enrich_ids = {item.id for item in shortlist[:enrich_top]}
        postal = _postal_from_area(area, q)
        enriched_map: dict[str, dict[str, Any]] = {}
        if enrich_ids:
            with ThreadPoolExecutor(max_workers=ENRICH_WORKERS) as pool:
                jobs = {
                    pool.submit(self._enrich, item, retrieved, postal): item.id
                    for item in shortlist
                    if item.id in enrich_ids
                }
                for future in as_completed(jobs):
                    key = jobs[future]
                    try:
                        enriched_map[key] = future.result()
                    except Exception as exc:  # noqa: BLE001 - one property must not fail the scan
                        enriched_map[key] = {"error": str(exc), "retrieved_at": retrieved}

        deals: list[RadarDeal] = []
        for item in ranked_stage1:
            extra = enriched_map.get(item.id) or {}
            deal = _deal_from_property(item, extra, retrieved, include_geometry=include_geometry)
            if not matches_strategy(strategy, deal.signals, deal.tags):
                continue
            deals.append(deal)
        deals.sort(key=lambda row: (row.deal_score.value is not None, row.deal_score.value or -1, row.deal_score.completeness), reverse=True)
        deals = deals[:limit]
        for index, deal in enumerate(deals, start=1):
            deal.rank = index

        sources.extend(_enrichment_sources(enriched_map, retrieved, self.opportunity.cadastre.configured))
        response = RadarScanResponse(
            query={
                "q": q,
                "bbox": area.bbox,
                "strategy": strategy,
                "limit": limit,
                "enrich_top": enrich_top,
                "include_geometry": include_geometry,
            },
            retrieved_at=retrieved,
            disclaimer=DISCLAIMER,
            area=area,
            strategy=strategy,
            limit=limit,
            enrich_top=enrich_top,
            discovered=len(properties),
            shortlisted=len(shortlist),
            enriched=sum(1 for item in deals if item.enriched),
            attributions=_attributions(discovery, area),
            sources=sources,
            deals=deals,
            plan_area_count=len(discovery.plan_areas) if discovery is not None else 0,
        )
        if deals or (discovery is not None and discovery.sources):
            self.cache.set(cache_key, response.model_dump(mode="json"))
        return response

    def _enrich(self, prop: Any, retrieved: str, postal: str | None) -> dict[str, Any]:
        address = None
        address_source = None
        geo_hit = None
        if prop.centroid and len(prop.centroid) == 2:
            geo_hit = self.geo.reverse_parcel(
                float(prop.centroid[0]),
                float(prop.centroid[1]),
                geometry=prop.geometry if isinstance(getattr(prop, "geometry", None), dict) else None,
            )
            if geo_hit is not None:
                address = geo_hit.address
                address_source = geo_hit.source
        if address is None:
            address = _boligsiden_near(self.sales.client, prop, postal)
            if address:
                address_source = "Boligsiden address nearest the parcel centroid"
        result: dict[str, Any] = {
            "address": address,
            "address_source": address_source,
            "retrieved_at": retrieved,
            "tingbog": None,
            "sales": None,
            "cvr_called_for": [],
            "company": None,
            "neighbourhood_m2_price": None,
            "neighbourhood_sample": 0,
        }
        if not address:
            if self.geo.datafordeler_key:
                result["address_reason"] = (
                    "No official address was joined to the parcel. "
                    "DAR GraphQL reverse lookup and the Boligsiden coordinate sample did not return an address for this parcel."
                )
            else:
                result["address_reason"] = (
                    "No official address was joined to the parcel. "
                    "DAR reverse lookup needs DATAFORDELER_API_KEY, and Boligsiden had no nearby address in the sample."
                )
            return result
        ting = None
        try:
            ting = self.lookup.lookup_property(address)
            result["tingbog"] = ting.property
        except TinglysningError as exc:
            result["tingbog_error"] = exc.message
        sales = None
        payload = None
        try:
            record = self.sales.get_record(address)
            sales = record.response
            payload = record.payload
            result["sales"] = sales
            result["sales_payload"] = payload
        except TinglysningError as exc:
            result["sales_error"] = exc.message
        if ting is not None:
            owners = ting.property.owners
            kinds = [owner_kind(owner.name) for owner in owners]
            result["owner_kind"] = "company" if "company" in kinds else ("private_person" if kinds else None)
            result["owner_name"] = owners[0].name if owners else None
            company_owner = next((owner for owner in owners if owner_kind(owner.name) == "company"), None)
            if company_owner is not None:
                result["cvr_called_for"].append(company_owner.name)
                lookup = self.cvr.lookup_name(company_owner.name, retrieved_at=retrieved)
                if lookup.status == "ok" and isinstance(lookup.company, dict):
                    company = lookup.company
                    result["company"] = CompanySummary(
                        name=str(company.get("name") or company_owner.name),
                        cvr_nummer=None if company.get("vat") is None else str(company.get("vat")),
                        status="ophørt" if company.get("enddate") else ("konkursflag sat" if company.get("creditbankrupt") is True else "aktiv i svaret"),
                        industry=company.get("industrydesc"),
                        advertising_protected=company.get("protected") if isinstance(company.get("protected"), bool) else None,
                        source="CVR via CVR API (cvrapi.dk)",
                        retrieved_at=lookup.retrieved_at or retrieved,
                    )
                else:
                    result["company"] = CompanySummary(
                        name=company_owner.name,
                        source="CVR via CVR API (cvrapi.dk)",
                        retrieved_at=retrieved,
                        detail=lookup.detail,
                    )
            else:
                result["cvr_skipped"] = "No company owner in the public tingbog, so CVR was not queried."
        if sales is not None:
            price, sample = _neighbourhood_m2(self.sales, sales)
            result["neighbourhood_m2_price"] = price
            result["neighbourhood_sample"] = sample
        return result


def _discovery_opportunity(strategy: str) -> str:
    if strategy == "building_rights":
        return "building_rights"
    if strategy == "subdivision":
        return "subdivision"
    return "all"


def _prefer_strategy(properties: list[Any], strategy: str) -> list[Any]:
    if strategy == "building_rights":
        matched = [item for item in properties if item.building_rights.potential is True]
        return matched or properties
    if strategy == "subdivision":
        matched = [item for item in properties if item.subdivision.potential is True]
        return matched or properties
    scored = [item for item in properties if _has_observed_signal(item)]
    rest = [item for item in properties if not _has_observed_signal(item)]
    return scored + rest


def _has_observed_signal(prop: Any) -> bool:
    if prop.building_rights.potential is True or prop.subdivision.potential is True:
        return True
    floor = prop.existing_floor_area_m2
    return bool(floor and not floor.missing and floor.value is not None)


def _stage1_key(prop: Any) -> tuple:
    residual = None
    results = prop.building_rights.results if prop.building_rights else {}
    residual_value = results.get("residual_floor_m2")
    if residual_value is not None and not residual_value.missing:
        residual = residual_value.value
    rights = 1 if prop.building_rights.potential is True else 0
    split = 1 if prop.subdivision.potential is True else 0
    observed = 1 if _has_observed_signal(prop) else 0
    floor = prop.existing_floor_area_m2.value if prop.existing_floor_area_m2 and not prop.existing_floor_area_m2.missing else 0
    plot = prop.plot_area_m2.value if prop.plot_area_m2 and not prop.plot_area_m2.missing else 0
    return (observed, rights, split, float(residual or 0), float(floor or 0), float(plot or 0))


def _deal_from_property(prop: Any, extra: dict[str, Any], retrieved: str, *, include_geometry: bool) -> RadarDeal:
    ting = extra.get("tingbog")
    sales = extra.get("sales")
    residual = _result_number(prop.building_rights, "residual_floor_m2")
    theoretical = _result_number(prop.building_rights, "theoretical_max_floor_m2")
    plots = _result_number(prop.subdivision, "plots_at_published_minimum")
    principal, principal_reason = _mortgage_sum(ting)
    latest = sales.latest_sale if sales is not None else None
    valuation = None
    if ting is not None and ting.valuation and ting.valuation.property_value:
        valuation = ting.valuation.property_value.amount
    sale_date = latest.date if latest is not None else None
    acquisition = None
    if ting is not None:
        dates = [owner.acquisition_date for owner in ting.owners if owner.acquisition_date]
        acquisition = dates[0] if dates else None
    easements = None
    if ting is not None:
        easements = [f"{item.title or ''} {item.text or ''}".strip() for item in ting.easements]
    owner_kind_value = extra.get("owner_kind")
    neighbourhood = extra.get("neighbourhood_m2_price")
    inputs = ScoreInputs(
        residual_floor_m2=None if residual is None else float(residual),
        theoretical_floor_m2=None if theoretical is None else float(theoretical),
        building_rights_potential=prop.building_rights.potential,
        building_rights_reason=None if prop.building_rights.potential is not None else prop.building_rights.uncertainty,
        subdivision_potential=prop.subdivision.potential,
        plots_at_minimum=None if plots is None else float(plots),
        subdivision_reason=None if prop.subdivision.potential is not None else prop.subdivision.uncertainty,
        mortgage_principal_dkk=principal,
        mortgage_reason=principal_reason if ting is None or principal is None else None,
        latest_sale_dkk=latest.price_dkk if latest is not None else None,
        valuation_dkk=valuation,
        latest_sale_date=sale_date,
        acquisition_date=acquisition,
        owner_kind=owner_kind_value,
        owner_reason=extra.get("tingbog_error") or extra.get("address_reason"),
        easement_texts=easements,
        easement_reason=extra.get("tingbog_error") or extra.get("address_reason"),
        neighbourhood_m2_price=neighbourhood,
        retrieved_at=retrieved,
    )
    if extra.get("error"):
        inputs.owner_reason = extra["error"]
        inputs.easement_reason = extra["error"]
        inputs.mortgage_reason = extra["error"]
    deal_score, signals, tags, risks, uplift = score_deal(inputs)
    address_text = extra.get("address") or (ting.address if ting is not None else None) or (sales.address.address if sales is not None else None)
    matrikel = None
    if prop.cadastral_parcels:
        matrikel = prop.cadastral_parcels[0].matrikelnummer.value
    years = years_since(acquisition or sale_date)
    return RadarDeal(
        rank=0,
        id=prop.id,
        address=_sourced(address_text, extra.get("address_source") or "DAR / Boligsiden", retrieved, extra.get("address_reason") or "No address was joined to this parcel."),
        dossier_query=address_text,
        bfe_nummer=prop.bfe_nummer,
        matrikelnummer=_sourced(matrikel, "Matriklen", retrieved, "matrikelnummer was not on the parcel."),
        plot_area_m2=prop.plot_area_m2,
        existing_floor_area_m2=prop.existing_floor_area_m2,
        latest_sale_dkk=_sourced(latest.price_dkk if latest else None, "Boligsiden", retrieved, extra.get("sales_error") or "Boligsiden had no registered sale.", unit="DKK", url=BOLIGSIDEN_URL),
        latest_sale_date=_sourced(sale_date, "Boligsiden", retrieved, extra.get("sales_error") or "Boligsiden had no registered sale date.", url=BOLIGSIDEN_URL),
        price_per_sqm=_sourced(latest.price_per_sqm if latest else None, "Boligsiden", retrieved, "Boligsiden had no m² price on the latest sale.", unit="DKK/m2", url=BOLIGSIDEN_URL),
        neighbourhood_m2_price=_sourced(neighbourhood, "Boligsiden neighbourhood sample", retrieved, "No neighbourhood m² sales were available.", unit="DKK/m2", url=BOLIGSIDEN_URL),
        public_valuation_dkk=_sourced(valuation, TINGBOG_SOURCE, retrieved, extra.get("tingbog_error") or "The public assessment had no ejendomsværdi.", unit="DKK", url=TINGBOG_URL),
        mortgage_principal_dkk=_sourced(principal, TINGBOG_SOURCE, retrieved, principal_reason or extra.get("tingbog_error") or "Tinglyst gæld blev ikke summeret.", unit="DKK", url=TINGBOG_URL),
        years_since_sale=_sourced(years, "Boligsiden / Tingbog", retrieved, "No sale or deed date was available.", unit="years"),
        owner_kind=_sourced(owner_kind_value, TINGBOG_SOURCE, retrieved, extra.get("tingbog_error") or extra.get("address_reason") or "Owner type is unknown.", url=TINGBOG_URL),
        owner_name=_sourced(extra.get("owner_name"), TINGBOG_SOURCE, retrieved, extra.get("tingbog_error") or "Tingbogen had no owner name.", url=TINGBOG_URL),
        company=extra.get("company"),
        estimated_uplift_dkk=_sourced(
            uplift,
            "residual floor area × neighbourhood median m² price",
            retrieved,
            "Uplift needs unused floor area and a neighbourhood m² price.",
            unit="DKK",
            confidence="derived" if uplift is not None else "missing",
        ),
        deal_score=deal_score,
        tags=tags,
        risks=risks,
        signals=signals,
        enriched=bool(extra) and extra.get("error") is None,
        centroid=prop.centroid,
        geometry=prop.geometry if include_geometry else None,
    )


def _result_number(estimate: Any, name: str) -> float | int | None:
    item = estimate.results.get(name) if estimate and estimate.results else None
    if item is None or item.missing:
        return None
    return item.value


def _sourced(
    value: Any,
    source: str,
    retrieved: str,
    reason: str,
    *,
    unit: str | None = None,
    url: str | None = None,
    confidence: str = "reported",
) -> SourcedValue:
    if value is None or value == "":
        return SourcedValue(value=None, unit=unit, source=source, source_url=url, retrieved_at=retrieved, confidence="missing", missing=True, missing_reason=reason)
    return SourcedValue(value=value, unit=unit, source=source, source_url=url, retrieved_at=retrieved, confidence=confidence, missing=False)  # type: ignore[arg-type]


def _boligsiden_near(client: Any, prop: Any, postal: str | None) -> str | None:
    search = getattr(client, "search_area", None)
    if search is None or not prop.centroid or not postal:
        return None
    try:
        payload = search(zip_code=postal, page=1, per_page=100)
    except Exception:
        return None
    rows = payload.get("addresses") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None
    lon, lat = float(prop.centroid[0]), float(prop.centroid[1])
    best = None
    best_dist = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        coords = row.get("coordinates") if isinstance(row.get("coordinates"), dict) else {}
        if coords.get("lat") is None or coords.get("lon") is None:
            continue
        dist = (float(coords["lon"]) - lon) ** 2 + (float(coords["lat"]) - lat) ** 2
        if best is None or dist < best_dist:
            best = row
            best_dist = dist
    if best is None or best_dist is None or best_dist > 0.0008:
        return None
    road = best.get("roadName")
    house = best.get("houseNumber")
    zip_code = best.get("zipCode")
    city = best.get("cityName")
    if not road or not house or not zip_code:
        return None
    city_bit = f" {city}" if city else ""
    return f"{road} {house}, {zip_code}{city_bit}"


def _postal_from_area(area: Any, q: str | None) -> str | None:
    import re

    for text in (q, getattr(area, "query", None), getattr(area, "label", None)):
        if not text:
            continue
        match = re.search(r"\b(\d{4})\b", str(text))
        if match:
            return match.group(1)
    return None


def _neighbourhood_m2(sales: SalesService, current: Any) -> tuple[float | None, int]:
    street = None
    postal = current.address.postal_code
    address = current.address.address or ""
    if current.address.address:
        street = address.split(",")[0]
        # drop house number
        parts = street.rsplit(" ", 1)
        if len(parts) == 2 and any(ch.isdigit() for ch in parts[1]):
            street = parts[0]
    if not street:
        return None, 0
    try:
        payload = sales.client.search_addresses(roads=street, zip_code=postal, page=1, per_page=20)
    except TinglysningError:
        return None, 0
    rows = payload.get("addresses") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None, 0
    prices: list[float] = []
    current_id = current.address.address_id
    for row in rows:
        if not isinstance(row, dict):
            continue
        address_id = row.get("addressID")
        if not address_id or address_id == current_id:
            continue
        try:
            detail = sales.client.get_address(str(address_id))
        except TinglysningError:
            continue
        price = _latest_m2(detail)
        if price is not None:
            prices.append(price)
        if len(prices) >= COMP_SAMPLE:
            break
    if not prices:
        return None, 0
    return float(median(prices)), len(prices)


def _latest_m2(payload: dict[str, Any]) -> float | None:
    registrations = payload.get("registrations")
    if not isinstance(registrations, list):
        return None
    dated = [item for item in registrations if isinstance(item, dict) and item.get("date")]
    dated.sort(key=lambda item: str(item.get("date")), reverse=True)
    for item in dated:
        if item.get("type") not in (None, "normal", "family"):
            continue
        per = item.get("perAreaPrice")
        if isinstance(per, (int, float)) and per > 0:
            return float(per)
        amount = item.get("amount")
        area = item.get("area") or item.get("livingArea")
        if isinstance(amount, (int, float)) and isinstance(area, (int, float)) and area:
            return float(amount) / float(area)
    return None


def _enrichment_sources(enriched: dict[str, dict[str, Any]], retrieved: str, cadastre_configured: bool) -> list[SourceStatus]:
    rows = []
    ting_ok = any(item.get("tingbog") is not None for item in enriched.values())
    sales_ok = any(item.get("sales") is not None for item in enriched.values())
    cvr_called = any(item.get("cvr_called_for") for item in enriched.values())
    rows.append(SourceStatus(id="tingbog", status="ok" if ting_ok else ("not_called" if not enriched else "error"), retrieved_at=retrieved if ting_ok else None, detail=None if ting_ok else "Tingbogen was not joined for the shortlisted parcels."))
    rows.append(SourceStatus(id="boligsiden", status="ok" if sales_ok else ("not_called" if not enriched else "error"), retrieved_at=retrieved if sales_ok else None, detail=None if sales_ok else "Boligsiden was not joined for the shortlisted parcels."))
    if cvr_called:
        rows.append(SourceStatus(id="cvr", status="ok", retrieved_at=retrieved, detail="CVR was queried only for company owners."))
    else:
        rows.append(SourceStatus(id="cvr", status="not_applicable", retrieved_at=retrieved, detail="No company owner in the public tingbog, so CVR was not queried."))
    rows.append(SourceStatus(id="social_media", status="not_collected", retrieved_at=None, detail="Social-media profiles are not collected."))
    if not cadastre_configured:
        rows.append(SourceStatus(id="deal_discovery", status="credentials_required", detail="Matriklen and BBR require DATAFORDELER_API_KEY. Plan areas can still be returned, but property deals are not invented."))
    return rows


def _attributions(discovery: Any, area: Any) -> list[str]:
    lines = []
    if discovery is not None:
        lines.extend(discovery.attributions)
    if area.source:
        lines.append(f"Area resolved from {area.source}.")
    lines.append("Deal-radar does not collect social-media profiles.")
    return lines


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

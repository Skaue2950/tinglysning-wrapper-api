"""Ejendomsdossier: one address across the registers this API already calls.

The dossier queries the public tingbog, Boligsiden, Plandata and, when a
Datafordeler key is set, Matriklen and BBR. Company owners are looked up in
the public CVR API. Private owners are not. Social-media profiles are not
collected. Ejerfortegnelsen is not queried.

Every figure is either a value the source returned or arithmetic on those
values. A missing input stays missing.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.cache import TTLCache
from app.cvr import CVR_DOC, CVR_SOURCE, CVR_TERMS, CvrClient, CvrLookup, owner_kind
from app.errors import AmbiguousAddress, NotFoundError, TinglysningError
from app.models import LookupResponse, PropertyRecord, SalesResponse
from app.opportunity.models import PlanArea, PropertyOpportunity, SourcedValue
from app.opportunity.service import PointSurvey
from app.sales import SalesRecord

DISCLAIMER = (
    "Registerkryds samler offentlige opslag for én adresse. "
    "Byggeret og udstykning er skøn, ikke tilladelser. "
    "En manglende værdi er ikke udfyldt og ikke erstattet af et eksempel. "
    "Ejerfortegnelsen er ikke slået op. "
    "Opslag på sociale medier indgår ikke. "
    "CVR slås kun op, når ejeren i tingbogen er et selskab. En privatperson slås ikke op."
)

TINGBOG_SOURCE = "tinglysning.dk Tingbog"
TINGBOG_URL = "https://www.tinglysning.dk"
BOLIGSIDEN_URL = "https://api.boligsiden.dk"
_EASEMENT_STEMS = ("bebygg", "benytt", "byggelin", "færds", "faerds")


class DossierSource(BaseModel):
    id: str
    status: str
    detail: str | None = None
    retrieved_at: str | None = None


class Signal(BaseModel):
    id: str
    title: str
    summary: str
    value: Any = None
    unit: str | None = None
    confidence: Literal["low", "missing", "reported"]
    method: str
    not_an_official_determination: Literal[True] = True
    inputs: dict[str, SourcedValue] = Field(default_factory=dict)


class TingbogSection(BaseModel):
    status: str
    detail: str | None = None
    retrieved_at: str | None = None
    match_type: str | None = None
    matched_address: str | None = None
    property: PropertyRecord | None = None


class SalesSection(BaseModel):
    status: str
    detail: str | None = None
    retrieved_at: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    response: SalesResponse | None = None
    coordinates: SourcedValue | None = None
    bfe_numbers: SourcedValue | None = None
    property_number: SourcedValue | None = None
    building_areas: list[SourcedValue] = Field(default_factory=list)


class PlanningSection(BaseModel):
    status: str
    detail: str | None = None
    retrieved_at: str | None = None
    plan_areas: list[PlanArea] = Field(default_factory=list)


class CadastreSection(BaseModel):
    status: str
    detail: str | None = None
    retrieved_at: str | None = None
    property: PropertyOpportunity | None = None


class CvrParticipant(BaseModel):
    name: str
    kind: Literal["company", "person"]


class OtherCompany(BaseModel):
    name: str
    cvr_nummer: str | None = None
    relation: str


class CvrCandidate(BaseModel):
    cvr_nummer: str
    name: str


class CvrCard(BaseModel):
    cvr_nummer: SourcedValue
    name: SourcedValue
    status: SourcedValue
    address: SourcedValue
    industry: SourcedValue
    advertising_protected: SourcedValue
    participants: list[CvrParticipant] = Field(default_factory=list)
    participants_note: str
    other_companies: list[OtherCompany] = Field(default_factory=list)
    other_companies_note: str
    source: str
    source_url: str
    terms_url: str
    retrieved_at: str


class OwnerCard(BaseModel):
    name: SourcedValue
    share: SourcedValue
    kind: Literal["company", "private_person"]
    cvr_status: Literal["ok", "not_applicable", "not_found", "ambiguous", "unavailable", "error", "rate_limited"]
    cvr_detail: str | None = None
    cvr_candidates: list[CvrCandidate] = Field(default_factory=list)
    cvr: CvrCard | None = None


class DossierResponse(BaseModel):
    query: str
    retrieved_at: str
    cache_hit: bool = False
    disclaimer: str
    address: str | None = None
    owners: list[OwnerCard] = Field(default_factory=list)
    tingbog: TingbogSection
    sales: SalesSection
    planning: PlanningSection
    cadastre: CadastreSection
    signals: list[Signal] = Field(default_factory=list)
    sources: list[DossierSource] = Field(default_factory=list)


class DossierService:
    def __init__(self, lookup: Any, sales: Any, opportunity: Any, cvr: CvrClient, cache: TTLCache | None = None):
        self.lookup = lookup
        self.sales = sales
        self.opportunity = opportunity
        self.cvr = cvr
        self.cache = cache if cache is not None else TTLCache(600, max_items=64)

    def close(self) -> None:
        self.cvr.close()

    def build(self, query: str, *, include_raw: bool = False) -> DossierResponse:
        text = " ".join(query.split())
        cache_key = f"{text}|{int(include_raw)}"
        cached = self.cache.get(cache_key)
        if isinstance(cached, dict):
            cached["cache_hit"] = True
            return DossierResponse.model_validate(cached)

        retrieved_at = _now()
        with ThreadPoolExecutor(max_workers=2) as pool:
            ting_future = pool.submit(self._tingbog, text, include_raw)
            sales_future = pool.submit(self._sales, text, include_raw)
            ting, ting_error = ting_future.result()
            sales_record, sales_error = sales_future.result()
        if isinstance(ting_error, AmbiguousAddress):
            raise ting_error
        if isinstance(ting_error, NotFoundError) and isinstance(sales_error, NotFoundError):
            raise NotFoundError(ting_error.message)

        prop = ting.property if ting is not None else None
        payload = sales_record.payload if sales_record is not None else None
        coordinates = _coordinates(payload, retrieved_at)
        bfe_numbers = _bfe_list(payload)
        matrikelnumre = [unit.matrikelnummer for unit in (prop.cadastral_units if prop else []) if unit.matrikelnummer]

        with ThreadPoolExecutor(max_workers=2) as pool:
            geo_future = None
            if coordinates is not None and coordinates.value:
                lon, lat = coordinates.value
                geo_future = pool.submit(self._survey, float(lon), float(lat), bfe_numbers, matrikelnumre)
            owner_future = pool.submit(self._owners, prop, retrieved_at)
            survey = geo_future.result() if geo_future is not None else None
            owners = owner_future.result()

        ting_section = _ting_section(ting, ting_error, retrieved_at)
        sales_section = _sales_section(sales_record, sales_error, payload, retrieved_at, coordinates)
        planning, cadastre = _geo_sections(survey, coordinates, retrieved_at)
        signals = _signals(prop, sales_section, cadastre.property, retrieved_at)
        sources = _sources(ting_section, sales_section, planning, cadastre, survey, owners, retrieved_at)
        address = None
        if prop and prop.address:
            address = prop.address
        elif sales_section.response is not None:
            address = sales_section.response.address.address
        response = DossierResponse(
            query=text,
            retrieved_at=retrieved_at,
            disclaimer=DISCLAIMER,
            address=address,
            owners=owners,
            tingbog=ting_section,
            sales=sales_section,
            planning=planning,
            cadastre=cadastre,
            signals=signals,
            sources=sources,
        )
        if ting_section.status == "ok" or sales_section.status == "ok":
            self.cache.set(cache_key, response.model_dump(mode="json"))
        return response

    def _tingbog(self, query: str, include_raw: bool) -> tuple[LookupResponse | None, TinglysningError | None]:
        try:
            return self.lookup.lookup_property(query, include_raw=include_raw), None
        except TinglysningError as exc:
            return None, exc

    def _sales(self, query: str, include_raw: bool) -> tuple[SalesRecord | None, TinglysningError | None]:
        try:
            return self.sales.get_record(query, include_raw=include_raw), None
        except TinglysningError as exc:
            return None, exc

    def _survey(self, lon: float, lat: float, bfe_numbers: list[int], matrikelnumre: list[str]) -> PointSurvey | TinglysningError:
        try:
            return self.opportunity.survey_point(lon, lat, bfe_numbers=bfe_numbers, matrikelnumre=matrikelnumre)
        except TinglysningError as exc:
            return exc

    def _owners(self, prop: PropertyRecord | None, retrieved_at: str) -> list[OwnerCard]:
        if prop is None:
            return []
        cards = []
        for owner in prop.owners:
            name = _text_value(owner.name, TINGBOG_SOURCE, TINGBOG_URL, retrieved_at, "Tingbogen havde ikke et ejernavn.")
            share = _text_value(owner.share, TINGBOG_SOURCE, TINGBOG_URL, retrieved_at, "Tingbogen havde ikke en ejerandel.")
            if owner_kind(owner.name) != "company":
                cards.append(
                    OwnerCard(
                        name=name,
                        share=share,
                        kind="private_person",
                        cvr_status="not_applicable",
                        cvr_detail=(
                            "Ejerens navn er ikke et selskab. CVR er ikke slået op, "
                            "og der er ikke søgt efter personens øvrige forhold."
                        ),
                    )
                )
                continue
            lookup = self.cvr.lookup_name(owner.name, retrieved_at=retrieved_at)
            cards.append(_company_owner(name, share, lookup, retrieved_at))
        return cards


def _company_owner(name: SourcedValue, share: SourcedValue, lookup: CvrLookup, retrieved_at: str) -> OwnerCard:
    status = lookup.status if lookup.status in {"ok", "not_found", "ambiguous", "unavailable", "error", "rate_limited"} else "error"
    candidates = [CvrCandidate(cvr_nummer=item.get("cvr_nummer") or "", name=item.get("name") or "") for item in lookup.candidates]
    card = OwnerCard(
        name=name,
        share=share,
        kind="company",
        cvr_status=status,  # type: ignore[arg-type]
        cvr_detail=lookup.detail,
        cvr_candidates=candidates,
    )
    if lookup.status == "ok" and isinstance(lookup.company, dict):
        card.cvr = _cvr_card(lookup.company, lookup.retrieved_at or retrieved_at)
    return card


def _cvr_card(company: dict[str, Any], retrieved_at: str) -> CvrCard:
    participants, participants_note = _participants(company.get("owners"))
    other = [
        OtherCompany(
            name=item.name,
            cvr_nummer=None,
            relation="Nævnt som ejer i CVR-svaret. Det er ikke en ejendom, og nummeret er ikke slået op.",
        )
        for item in participants
        if item.kind == "company"
    ]
    if company.get("owners") is None:
        other_note = (
            "CVR-svaret havde ingen ejerliste (owners er null), så der er ingen andre virksomheder at vise. "
            "Produktionsenheder er ikke andre selskaber og er udeladt. Der er ikke lavet flere CVR-opslag."
        )
    elif not other:
        other_note = (
            "CVR-svaret nævnte ingen andre selskaber som ejere. "
            "Produktionsenheder (P-numre) er ikke andre selskaber og er udeladt. Der er ikke lavet flere CVR-opslag."
        )
    else:
        other_note = (
            "Andre virksomheder er selskabsnavne, som kilden har skrevet som ejere af dette selskab. "
            "De er ikke andre ejendomme. CVR-nummeret på de ejere fulgte ikke med svaret og er ikke slået op. "
            "Ejerfortegnelsen er ikke slået op."
        )
    return CvrCard(
        cvr_nummer=_text_value(
            None if company.get("vat") is None else str(company.get("vat")),
            CVR_SOURCE,
            CVR_DOC,
            retrieved_at,
            "CVR-svaret havde ikke et CVR-nummer.",
        ),
        name=_text_value(company.get("name"), CVR_SOURCE, CVR_DOC, retrieved_at, "CVR-svaret havde ikke et navn."),
        status=_cvr_status_value(company, retrieved_at),
        address=_text_value(_address_text(company), CVR_SOURCE, CVR_DOC, retrieved_at, "CVR-svaret havde ikke en adresse."),
        industry=_industry_value(company, retrieved_at),
        advertising_protected=_bool_value(company.get("protected"), retrieved_at),
        participants=participants,
        participants_note=participants_note,
        other_companies=other,
        other_companies_note=other_note,
        source=CVR_SOURCE,
        source_url=CVR_DOC,
        terms_url=CVR_TERMS,
        retrieved_at=retrieved_at,
    )


def _participants(owners: Any) -> tuple[list[CvrParticipant], str]:
    if owners is None:
        return [], "CVR-svaret havde ingen ejerliste (owners er null)."
    if not isinstance(owners, list):
        return [], "CVR-svarets ejerliste havde et uventet format og er ikke vist."
    participants = []
    for item in owners:
        if isinstance(item, str):
            owner_name = item.strip()
        elif isinstance(item, dict):
            owner_name = str(item.get("name") or "").strip()
        else:
            continue
        if not owner_name:
            continue
        kind: Literal["company", "person"] = "company" if owner_kind(owner_name) == "company" else "person"
        participants.append(CvrParticipant(name=owner_name, kind=kind))
    if not participants:
        return [], "CVR-svarets ejerliste var tom."
    return participants, "Deltagerne er kun de navne, CVR-svaret selv indeholdt. De er ikke slået op videre."


def _cvr_status_value(company: dict[str, Any], retrieved_at: str) -> SourcedValue:
    end = company.get("enddate")
    bankrupt = company.get("creditbankrupt")
    if end:
        return SourcedValue(value={"label": "ophørt", "enddate": end}, source=CVR_SOURCE, source_url=CVR_DOC, retrieved_at=retrieved_at, confidence="derived", missing=False)
    if bankrupt is True:
        return SourcedValue(value={"label": "konkursflag sat"}, source=CVR_SOURCE, source_url=CVR_DOC, retrieved_at=retrieved_at, confidence="reported", missing=False)
    if end is None and bankrupt is False:
        return SourcedValue(
            value={"label": "ingen ophørsdato og intet konkursflag i svaret"},
            source=CVR_SOURCE,
            source_url=CVR_DOC,
            retrieved_at=retrieved_at,
            confidence="reported",
            missing=False,
        )
    return SourcedValue(
        value=None,
        source=CVR_SOURCE,
        source_url=CVR_DOC,
        retrieved_at=retrieved_at,
        confidence="missing",
        missing=True,
        missing_reason="CVR-svaret havde hverken ophørsdato eller konkursflag.",
    )


def _industry_value(company: dict[str, Any], retrieved_at: str) -> SourcedValue:
    label = company.get("industrydesc")
    code = company.get("industrycode")
    if label or code is not None:
        return SourcedValue(
            value={"code": code, "label": label},
            source=CVR_SOURCE,
            source_url=CVR_DOC,
            retrieved_at=retrieved_at,
            confidence="reported",
            missing=False,
        )
    return SourcedValue(
        value=None,
        source=CVR_SOURCE,
        source_url=CVR_DOC,
        retrieved_at=retrieved_at,
        confidence="missing",
        missing=True,
        missing_reason="CVR-svaret havde ingen branche.",
    )


def _bool_value(value: Any, retrieved_at: str) -> SourcedValue:
    if isinstance(value, bool):
        return SourcedValue(value=value, source=CVR_SOURCE, source_url=CVR_DOC, retrieved_at=retrieved_at, confidence="reported", missing=False)
    return SourcedValue(
        value=None,
        source=CVR_SOURCE,
        source_url=CVR_DOC,
        retrieved_at=retrieved_at,
        confidence="missing",
        missing=True,
        missing_reason="CVR-svaret havde ikke feltet protected.",
    )


def _address_text(company: dict[str, Any]) -> str | None:
    parts = [company.get("address"), company.get("zipcode"), company.get("city")]
    text = " ".join(str(part).strip() for part in parts if part)
    cityname = company.get("cityname")
    if cityname and str(cityname).strip() and str(cityname).strip() != str(company.get("city") or "").strip():
        text = f"{text}, {str(cityname).strip()}".strip(", ")
    return text or None


def _ting_section(ting: LookupResponse | None, error: TinglysningError | None, retrieved_at: str) -> TingbogSection:
    if ting is not None:
        return TingbogSection(
            status="ok",
            retrieved_at=retrieved_at,
            match_type=ting.match_type,
            matched_address=ting.matched_address,
            property=ting.property,
        )
    return TingbogSection(status=_error_status(error), detail=None if error is None else error.message, retrieved_at=retrieved_at)


def _sales_section(
    record: SalesRecord | None,
    error: TinglysningError | None,
    payload: dict[str, Any] | None,
    retrieved_at: str,
    coordinates: SourcedValue | None,
) -> SalesSection:
    if record is None:
        candidates = error.candidates if isinstance(error, AmbiguousAddress) else []
        return SalesSection(
            status=_error_status(error),
            detail=None if error is None else error.message,
            retrieved_at=retrieved_at,
            candidates=candidates,
        )
    return SalesSection(
        status="ok",
        retrieved_at=retrieved_at,
        response=record.response,
        coordinates=coordinates,
        bfe_numbers=_bfe_value(payload or {}, retrieved_at),
        property_number=_property_number(payload or {}, retrieved_at),
        building_areas=_building_areas(payload or {}, retrieved_at),
    )


def _geo_sections(
    survey: PointSurvey | TinglysningError | None,
    coordinates: SourcedValue | None,
    retrieved_at: str,
) -> tuple[PlanningSection, CadastreSection]:
    if isinstance(survey, TinglysningError):
        detail = survey.message
        return (
            PlanningSection(status="error", detail=detail, retrieved_at=retrieved_at),
            CadastreSection(status="error", detail=detail, retrieved_at=retrieved_at),
        )
    if survey is None:
        reason = "Boligsiden did not return EPSG:4326 coordinates, so Plandata, Matriklen and BBR were not queried for this address."
        if coordinates is not None and coordinates.missing:
            reason = coordinates.missing_reason or reason
        return (
            PlanningSection(status="not_called", detail=reason, retrieved_at=retrieved_at),
            CadastreSection(status="not_called", detail=reason, retrieved_at=retrieved_at),
        )
    planning = PlanningSection(
        status=survey.planning_status,
        detail=survey.planning_detail,
        retrieved_at=survey.retrieved_at,
        plan_areas=survey.plan_areas,
    )
    if survey.parcel_status == "ok":
        cadastre_detail = survey.selection_note or survey.parcel_detail
    else:
        cadastre_detail = survey.parcel_detail or survey.selection_note
    cadastre = CadastreSection(
        status=survey.parcel_status,
        detail=cadastre_detail,
        retrieved_at=survey.retrieved_at,
        property=survey.selected,
    )
    return planning, cadastre


def _signals(
    prop: PropertyRecord | None,
    sales_section: SalesSection,
    parcel: PropertyOpportunity | None,
    retrieved_at: str,
) -> list[Signal]:
    sales = sales_section.response
    return [
        _encumbrance(prop, sales, retrieved_at),
        _valuation_gap(prop, sales, retrieved_at),
        _identity(prop, sales_section, parcel, retrieved_at),
        _floor_gap(sales, parcel, retrieved_at),
        _easements(prop, retrieved_at),
        _rights_signal(parcel),
        _subdivision_signal(parcel),
    ]


def _encumbrance(prop: PropertyRecord | None, sales: SalesResponse | None, retrieved_at: str) -> Signal:
    method = (
        "ratio = sum of DKK mortgage principals in the public tingbog / latest Boligsiden sale price. "
        "The sum is skipped when any principal is missing or not in DKK. This is not a credit decision."
    )
    principal, principal_reason = _mortgage_sum(prop)
    price = sales.latest_sale.price_dkk if sales and sales.latest_sale else None
    inputs = {
        "mortgage_principal_dkk": _number(principal, "DKK", TINGBOG_SOURCE, TINGBOG_URL, retrieved_at, principal_reason or "No mortgage sum."),
        "latest_sale_dkk": _number(price, "DKK", "Boligsiden", BOLIGSIDEN_URL, retrieved_at, "Boligsiden has no registered sale."),
    }
    if principal is None or price in (None, 0):
        return Signal(
            id="encumbrance_cover",
            title="Hæftelser i forhold til seneste handel",
            summary=principal_reason or "Seneste salgspris mangler, så forholdet er ikke beregnet.",
            confidence="missing",
            method=method,
            inputs=inputs,
        )
    ratio = round(principal / price, 4)
    return Signal(
        id="encumbrance_cover",
        title="Hæftelser i forhold til seneste handel",
        summary=f"Summen af hovedstole i den offentlige tingbog er {ratio:.4f} af den seneste registrerede handelspris. Det er ikke en kreditvurdering.",
        value={"mortgage_principal_dkk": principal, "latest_sale_dkk": price, "ratio": ratio},
        confidence="low",
        method=method,
        inputs=inputs,
    )


def _valuation_gap(prop: PropertyRecord | None, sales: SalesResponse | None, retrieved_at: str) -> Signal:
    method = "ratio = latest Boligsiden sale price / public tingbog ejendomsværdi. This is not a market value."
    amount = None
    date = None
    reason = "Tingbogen blev ikke hentet."
    if prop and prop.valuation and prop.valuation.property_value and prop.valuation.property_value.amount is not None:
        amount = prop.valuation.property_value.amount
        date = prop.valuation.valuation_date
        reason = None
    elif prop:
        reason = "Den offentlige vurdering havde ingen ejendomsværdi."
    price = sales.latest_sale.price_dkk if sales and sales.latest_sale else None
    inputs = {
        "valuation_dkk": _number(amount, "DKK", TINGBOG_SOURCE, TINGBOG_URL, retrieved_at, reason or "No valuation."),
        "latest_sale_dkk": _number(price, "DKK", "Boligsiden", BOLIGSIDEN_URL, retrieved_at, "Boligsiden has no registered sale."),
    }
    if amount in (None, 0) or price is None:
        return Signal(
            id="sale_versus_valuation",
            title="Seneste handel i forhold til offentlig vurdering",
            summary=reason or "Seneste salgspris mangler, så forholdet er ikke beregnet.",
            confidence="missing",
            method=method,
            inputs=inputs,
        )
    ratio = round(price / float(amount), 4)
    return Signal(
        id="sale_versus_valuation",
        title="Seneste handel i forhold til offentlig vurdering",
        summary="Forholdet mellem den seneste registrerede handelspris og ejendomsværdien i tingbogen. Det er ikke en handelsværdi.",
        value={"valuation_dkk": amount, "valuation_date": date, "latest_sale_dkk": price, "ratio": ratio},
        confidence="low",
        method=method,
        inputs=inputs,
    )


def _identity(prop: PropertyRecord | None, sales_section: SalesSection, parcel: PropertyOpportunity | None, retrieved_at: str) -> Signal:
    method = (
        "Compare ejendomsnummer, matrikelnummer and BFE only where two sources both returned a value. "
        "A missing source is not treated as a mismatch, and a neighbour is not substituted."
    )
    comparisons: list[dict[str, Any]] = []
    ting_property_number = prop.ejendomsnummer if prop else None
    bolig_property_number = sales_section.property_number.value if sales_section.property_number and not sales_section.property_number.missing else None
    if ting_property_number and bolig_property_number:
        same = str(ting_property_number) == str(bolig_property_number)
        comparisons.append({
            "name": "ejendomsnummer",
            "tingbog": str(ting_property_number),
            "boligsiden": str(bolig_property_number),
            "result": "match" if same else "mismatch",
        })
    comparisons.extend(_matrikel_comparison(prop, parcel))
    bolig_bfe = sales_section.bfe_numbers.value if sales_section.bfe_numbers and isinstance(sales_section.bfe_numbers.value, list) else []
    parcel_bfe = parcel.bfe_nummer.value if parcel and not parcel.bfe_nummer.missing else None
    if bolig_bfe and parcel_bfe is not None:
        comparisons.append({
            "name": "bfe_nummer",
            "boligsiden": bolig_bfe,
            "matrikel": parcel_bfe,
            "result": "match" if parcel_bfe in bolig_bfe else "mismatch",
        })
    result = _comparison_result(comparisons)
    summary = {
        "match": "De tal, begge kilder havde, er ens.",
        "mismatch": "Mindst ét tal, som begge kilder havde, er forskelligt. Ingen af tallene er rettet.",
        None: "Der var ikke to kilder med samme tal at sammenligne.",
    }[result]
    return Signal(
        id="register_identity",
        title="Om registrene peger på samme ejendom",
        summary=summary,
        value={"result": result, "comparisons": comparisons} if comparisons else None,
        confidence="low" if result else "missing",
        method=method,
        inputs={
            "ejendomsnummer": _text_value(ting_property_number, TINGBOG_SOURCE, TINGBOG_URL, retrieved_at, "Tingbogen havde ikke et ejendomsnummer."),
            "boligsiden_property_number": sales_section.property_number or _text_value(None, "Boligsiden", BOLIGSIDEN_URL, retrieved_at, "Boligsiden blev ikke hentet."),
        },
    )


def _floor_gap(sales: SalesResponse | None, parcel: PropertyOpportunity | None, retrieved_at: str) -> Signal:
    method = (
        "difference = BBR byg038SamletBygningsareal minus Boligsiden living area. "
        "The two areas are different measures. Boligsiden's area is not copied into the BBR field."
    )
    living = sales.address.living_area_m2 if sales else None
    bbr = parcel.existing_floor_area_m2.value if parcel else None
    bbr_reason = parcel.existing_floor_area_m2.missing_reason if parcel else "Matriklen/BBR was not joined to this address."
    inputs = {
        "boligsiden_living_area_m2": _number(living, "m2", "Boligsiden", BOLIGSIDEN_URL, retrieved_at, "Boligsiden had no living area."),
        "bbr_floor_area_m2": _number(bbr, "m2", "BBR byg038SamletBygningsareal", "https://wfs.datafordeler.dk/BBR/BBR_WFS/1.0.0/WFS", retrieved_at, bbr_reason or "BBR floor area is missing."),
    }
    if living is None or bbr is None:
        return Signal(
            id="floor_area_gap",
            title="Boligsidens areal og BBR's etageareal",
            summary="Forskellen beregnes kun, når begge arealer findes. Boligsidens tal bruges ikke som BBR.",
            confidence="missing",
            method=method,
            inputs=inputs,
        )
    difference = round(float(bbr) - float(living), 1)
    return Signal(
        id="floor_area_gap",
        title="Boligsidens areal og BBR's etageareal",
        summary="Forskellen mellem BBR byg038 og Boligsidens boligareal. Det er to forskellige mål, ikke en rettelse.",
        value={"boligsiden_living_area_m2": living, "bbr_floor_area_m2": bbr, "difference_m2": difference},
        unit="m2",
        confidence="low",
        method=method,
        inputs=inputs,
    )


def _easements(prop: PropertyRecord | None, retrieved_at: str) -> Signal:
    method = (
        "Titles and summary texts from the public tingbog are scanned for bebyggelse, benyttelse, byggelinje and færdselsret. "
        "A hit is a text match, not a reading of the easement and not a planning decision."
    )
    if prop is None:
        return Signal(
            id="easement_text",
            title="Servitutter om bebyggelse eller benyttelse",
            summary="Tingbogen blev ikke hentet, så servitutterne er ikke læst.",
            confidence="missing",
            method=method,
        )
    hits = []
    for item in prop.easements:
        blob = f"{item.title or ''} {item.text or ''}".casefold()
        if any(stem in blob for stem in _EASEMENT_STEMS):
            hits.append(item.title or item.text or "Servitut")
    return Signal(
        id="easement_text",
        title="Servitutter om bebyggelse eller benyttelse",
        summary="Tekstmatch i den offentlige tingbog. Det er ikke en juridisk fortolkning.",
        value=hits,
        confidence="reported",
        method=method,
        inputs={
            "easement_count": SourcedValue(
                value=len(prop.easements),
                source=TINGBOG_SOURCE,
                source_url=TINGBOG_URL,
                retrieved_at=retrieved_at,
                confidence="reported",
                missing=False,
            )
        },
    )


def _rights_signal(parcel: PropertyOpportunity | None) -> Signal:
    if parcel is None:
        return Signal(
            id="building_rights",
            title="Skøn over uudnyttet etageareal",
            summary="Der er ikke knyttet en matrikel til adresseprikken, så skønnet er ikke beregnet.",
            confidence="missing",
            method="Same estimate as /api/opportunities/search. It is not a building permit.",
        )
    estimate = parcel.building_rights
    theoretical = estimate.results.get("theoretical_max_floor_m2")
    residual = estimate.results.get("residual_floor_m2")
    value = None
    if estimate.potential is not None:
        value = {
            "potential": estimate.potential,
            "theoretical_max_floor_m2": None if theoretical is None else theoretical.value,
            "residual_floor_m2": None if residual is None else residual.value,
        }
    return Signal(
        id="building_rights",
        title="Skøn over uudnyttet etageareal",
        summary=estimate.uncertainty,
        value=value,
        unit="m2",
        confidence="low" if estimate.potential is not None else "missing",
        method=estimate.method,
        inputs=estimate.inputs,
    )


def _subdivision_signal(parcel: PropertyOpportunity | None) -> Signal:
    if parcel is None:
        return Signal(
            id="subdivision",
            title="Skøn over udstykning",
            summary="Der er ikke knyttet en matrikel til adresseprikken, så skønnet er ikke beregnet.",
            confidence="missing",
            method="Same estimate as /api/opportunities/search. It is not permission to subdivide.",
        )
    estimate = parcel.subdivision
    plots = estimate.results.get("plots_at_published_minimum")
    value = None
    if estimate.potential is not None:
        value = {"potential": estimate.potential, "plots_at_published_minimum": None if plots is None else plots.value}
    return Signal(
        id="subdivision",
        title="Skøn over udstykning",
        summary=estimate.uncertainty,
        value=value,
        confidence="low" if estimate.potential is not None else "missing",
        method=estimate.method,
        inputs=estimate.inputs,
    )


def _sources(ting: TingbogSection, sales: SalesSection, planning: PlanningSection, cadastre: CadastreSection, survey: Any, owners: list[OwnerCard], retrieved_at: str) -> list[DossierSource]:
    rows = [
        DossierSource(id="tingbog", status=ting.status, detail=ting.detail, retrieved_at=ting.retrieved_at),
        DossierSource(id="boligsiden", status=sales.status, detail=sales.detail, retrieved_at=sales.retrieved_at),
        DossierSource(id="plandata", status=planning.status, detail=planning.detail, retrieved_at=planning.retrieved_at),
        DossierSource(id="datafordeler_matrikel", status=cadastre.status, detail=cadastre.detail, retrieved_at=cadastre.retrieved_at),
    ]
    building_status = "not_called"
    building_detail = cadastre.detail
    if isinstance(survey, PointSurvey):
        building_status = survey.building_status
        building_detail = survey.building_detail
    rows.append(DossierSource(id="datafordeler_bbr", status=building_status, detail=building_detail, retrieved_at=retrieved_at if isinstance(survey, PointSurvey) else None))
    if any(owner.kind == "company" for owner in owners):
        company = next(owner for owner in owners if owner.kind == "company")
        rows.append(DossierSource(id="cvr", status=company.cvr_status, detail=company.cvr_detail, retrieved_at=retrieved_at))
    else:
        rows.append(DossierSource(id="cvr", status="not_applicable", detail="No company owner in the public tingbog, so CVR was not queried.", retrieved_at=retrieved_at))
    rows.append(DossierSource(id="social_media", status="not_collected", detail="Social-media profiles are not collected.", retrieved_at=None))
    return rows


def _coordinates(payload: dict[str, Any] | None, retrieved_at: str) -> SourcedValue | None:
    if payload is None:
        return None
    raw = payload.get("coordinates")
    if not isinstance(raw, dict) or raw.get("lat") is None or raw.get("lon") is None:
        return SourcedValue(
            value=None,
            source="Boligsiden address.coordinates",
            source_url=BOLIGSIDEN_URL,
            retrieved_at=retrieved_at,
            confidence="missing",
            missing=True,
            missing_reason="Boligsiden did not return coordinates for this address.",
        )
    kind = str(raw.get("type") or "EPSG4326").upper().replace(":", "")
    if kind != "EPSG4326":
        return SourcedValue(
            value=None,
            source="Boligsiden address.coordinates",
            source_url=BOLIGSIDEN_URL,
            retrieved_at=retrieved_at,
            confidence="missing",
            missing=True,
            missing_reason=f"Boligsiden coordinates were {raw.get('type')}, not EPSG:4326. They were not converted.",
        )
    return SourcedValue(
        value=[float(raw["lon"]), float(raw["lat"])],
        source="Boligsiden address.coordinates",
        source_url=BOLIGSIDEN_URL,
        retrieved_at=retrieved_at,
        confidence="reported",
        missing=False,
    )


def _bfe_list(payload: dict[str, Any] | None) -> list[int]:
    if not payload or not isinstance(payload.get("bfeNumbers"), list):
        return []
    numbers = []
    for item in payload["bfeNumbers"]:
        if isinstance(item, bool) or item is None:
            continue
        try:
            numbers.append(int(item))
        except (TypeError, ValueError):
            continue
    return numbers


def _bfe_value(payload: dict[str, Any], retrieved_at: str) -> SourcedValue:
    if "bfeNumbers" not in payload:
        return SourcedValue(value=None, source="Boligsiden address.bfeNumbers", source_url=BOLIGSIDEN_URL, retrieved_at=retrieved_at, confidence="missing", missing=True, missing_reason="Boligsiden did not include bfeNumbers.")
    return SourcedValue(value=_bfe_list(payload), source="Boligsiden address.bfeNumbers", source_url=BOLIGSIDEN_URL, retrieved_at=retrieved_at, confidence="reported", missing=False)


def _property_number(payload: dict[str, Any], retrieved_at: str) -> SourcedValue:
    value = payload.get("propertyNumber")
    if value is None:
        return SourcedValue(value=None, source="Boligsiden address.propertyNumber", source_url=BOLIGSIDEN_URL, retrieved_at=retrieved_at, confidence="missing", missing=True, missing_reason="Boligsiden did not include propertyNumber.")
    return SourcedValue(value=str(value), source="Boligsiden address.propertyNumber", source_url=BOLIGSIDEN_URL, retrieved_at=retrieved_at, confidence="reported", missing=False)


def _building_areas(payload: dict[str, Any], retrieved_at: str) -> list[SourcedValue]:
    buildings = payload.get("buildings")
    if not isinstance(buildings, list):
        return [
            SourcedValue(
                value=None,
                unit="m2",
                source="Boligsiden address.buildings",
                source_url=BOLIGSIDEN_URL,
                retrieved_at=retrieved_at,
                confidence="missing",
                missing=True,
                missing_reason="Boligsiden did not include a buildings list. This is not a BBR area.",
            )
        ]
    rows = []
    for item in buildings:
        if not isinstance(item, dict):
            continue
        total = item.get("totalArea")
        housing = item.get("housingArea")
        present = total is not None or housing is not None
        rows.append(
            SourcedValue(
                value={"building_number": item.get("buildingNumber"), "total_area_m2": total, "housing_area_m2": housing},
                unit="m2",
                source="Boligsiden address.buildings",
                source_url=BOLIGSIDEN_URL,
                retrieved_at=retrieved_at,
                confidence="reported" if present else "missing",
                missing=not present,
                missing_reason=None if present else "The Boligsiden building had neither totalArea nor housingArea.",
            )
        )
    return rows


def _mortgage_sum(prop: PropertyRecord | None) -> tuple[int | None, str | None]:
    if prop is None:
        return None, "Tingbogen blev ikke hentet."
    total = 0
    for mortgage in prop.mortgages:
        principal = mortgage.principal
        if principal is None or principal.amount is None:
            return None, "Mindst én hæftelse har ingen hovedstol, så summen er ikke beregnet."
        if principal.currency not in (None, "DKK"):
            return None, "En hæftelse er ikke i DKK, så summen er ikke beregnet."
        total += int(principal.amount) if float(principal.amount).is_integer() else int(round(float(principal.amount)))
    return total, None


def _matrikel_comparison(prop: PropertyRecord | None, parcel: PropertyOpportunity | None) -> list[dict[str, Any]]:
    if prop is None or parcel is None:
        return []
    left = {unit.matrikelnummer.casefold() for unit in prop.cadastral_units if unit.matrikelnummer}
    right = {str(item.matrikelnummer.value).casefold() for item in parcel.cadastral_parcels if item.matrikelnummer.value}
    if not left or not right:
        return []
    return [{
        "name": "matrikelnummer",
        "tingbog": sorted(left),
        "matrikel": sorted(right),
        "result": "match" if left & right else "mismatch",
    }]


def _comparison_result(comparisons: list[dict[str, Any]]) -> str | None:
    if not comparisons:
        return None
    if any(item.get("result") == "mismatch" for item in comparisons):
        return "mismatch"
    return "match"


def _error_status(error: TinglysningError | None) -> str:
    if error is None:
        return "error"
    if isinstance(error, NotFoundError):
        return "not_found"
    if isinstance(error, AmbiguousAddress):
        return "ambiguous"
    return error.code


def _text_value(value: Any, source: str, url: str, retrieved_at: str, reason: str) -> SourcedValue:
    if value is None or value == "":
        return SourcedValue(value=None, source=source, source_url=url, retrieved_at=retrieved_at, confidence="missing", missing=True, missing_reason=reason)
    return SourcedValue(value=value, source=source, source_url=url, retrieved_at=retrieved_at, confidence="reported", missing=False)


def _number(value: Any, unit: str, source: str, url: str, retrieved_at: str, reason: str) -> SourcedValue:
    if value is None:
        return SourcedValue(value=None, unit=unit, source=source, source_url=url, retrieved_at=retrieved_at, confidence="missing", missing=True, missing_reason=reason)
    return SourcedValue(value=value, unit=unit, source=source, source_url=url, retrieved_at=retrieved_at, confidence="reported", missing=False)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

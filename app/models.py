"""Public response models.

Field names are English. Danish register terms are kept where they are the
identifier a caller already has (``uuid``, ``matrikelnummer``, ``ejendomsnummer``)
and are named again in the OpenAPI descriptions.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_serializer


class Money(BaseModel):
    amount: int | float | None = Field(None, description="Numeric amount. Whole kroner stay integers.")
    currency: str | None = Field(None, description="ISO currency code when the upstream text includes one.")
    text: str | None = Field(None, description="Amount as returned by tinglysning.dk, such as '55.000 DKK'.")


class CadastralUnit(BaseModel):
    matrikelnummer: str | None = Field(None, description="Cadastral parcel number (matrikelnummer).")
    ejerlav_code: str | None = Field(None, description="Ejerlav / landsejerlav code.")
    ejerlav_name: str | None = Field(None, description="Ejerlav / landsejerlav name.")


class Owner(BaseModel):
    name: str
    share: str | None = Field(None, description="Ownership share (ejerandel), such as '1/1'.")
    acquisition_date: str | None = Field(
        None,
        description="Adkomstdato (YYYY-MM-DD). The public unauthenticated book does not include this.",
    )
    purchase_price: Money | None = Field(
        None,
        description="Købesum. The public unauthenticated book does not include this.",
    )


class Mortgage(BaseModel):
    uuid: str | None = None
    type: str | None = Field(None, description="Hæftelsestype, such as Realkreditpantebrev or Ejerpantebrev.")
    principal: Money | None = Field(None, description="Hovedstol.")
    creditors: list[str] = Field(default_factory=list, description="Kreditorer.")
    interest_rate_percent: float | None = Field(None, description="Nominal interest rate in percent (rente).")
    interest_type: str | None = Field(None, description="fast or variabel, when the upstream record has it.")
    date: str | None = Field(None, description="Document date (YYYY-MM-DD), taken from the dato-løbenummer.")
    priority: int | str | None = Field(None, description="Prioritetsstilling.")
    document_id: str | None = Field(None, description="Dato-løbenummer (alias), such as '08.04.1976-10318-14'.")
    version: str | None = None


class Easement(BaseModel):
    uuid: str | None = None
    title: str | None = Field(None, description="Short servitut title. The public book uses the summary text.")
    type: str | None = Field(None, description="Servituttype.")
    date: str | None = Field(None, description="Document date (YYYY-MM-DD), taken from the dato-løbenummer.")
    priority: int | str | None = Field(None, description="Prioritetsstilling.")
    entitled_party: str | None = Field(
        None,
        description="Påtaleberettiget. The public unauthenticated book does not include this.",
    )
    text: str | None = Field(None, description="Servitut summary text.")
    document_id: str | None = Field(None, description="Dato-løbenummer (alias).")
    version: str | None = None


class Valuation(BaseModel):
    property_value: Money | None = Field(None, description="Ejendomsværdi from the public assessment.")
    land_value: Money | None = Field(None, description="Grundværdi from the public assessment.")
    valuation_date: str | None = Field(None, description="Vurderingsdato (YYYY-MM-DD).")
    ejendomsnummer: str | None = Field(None, description="Municipal property number carried on the assessment.")
    municipality: str | None = None


class PropertyRecord(BaseModel):
    """Normalised Tingbogen entry from ``ejendomsoeg/henttingbog``."""

    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={"description": "Public unauthenticated tingbog."},
    )

    # ``register`` is a BaseModel metaclass method, so the JSON key is an alias.
    register_id: str = Field(default="tingbog", alias="register", description="Register id: tingbog.")
    uuid: str
    address: str | None = None
    property_type: str | None = Field(None, description="Ejendomstype, such as Parcel or Ejerlejlighed.")
    ejendomsnummer: str | None = Field(None, description="Municipal ejendomsnummer, when the assessment includes it.")
    bfe_nummer: str | None = Field(
        None,
        description="BFE / hovednoteringsnummer. Not part of the public unauthenticated book.",
    )
    municipality: str | None = None
    area_m2: int | float | None = Field(None, description="Area in square metres, when the upstream payload has it.")
    cadastral_units: list[CadastralUnit] = Field(default_factory=list, description="Matrikel rows.")
    owners: list[Owner] = Field(default_factory=list, description="Adkomsthavere (ejere).")
    mortgages: list[Mortgage] = Field(default_factory=list, description="Hæftelser.")
    easements: list[Easement] = Field(default_factory=list, description="Servitutter.")
    valuation: Valuation | None = Field(None, description="Offentlig vurdering.")
    raw: dict[str, Any] | None = Field(None, description="Upstream JSON. Present only when raw=true.")


class Notice(BaseModel):
    document_id: str | None = Field(None, description="Dato-løbenummer (alias).")
    type: str | None = Field(None, description="Dokumenttype.")
    priority: int | str | None = None
    decision_date: str | None = Field(None, description="Afgørelsesdato (YYYY-MM-DD).")
    additional_text: str | None = Field(None, description="Tillægstekst.")
    disposers: list[str] = Field(default_factory=list, description="Disponenter.")
    debtors: list[str] = Field(default_factory=list, description="Debitorer.")


class ShareRecord(BaseModel):
    """Normalised Andelsboligbogen entry from ``andelsoeg/hentandelsboligbog``."""

    model_config = ConfigDict(populate_by_name=True)

    register_id: str = Field(default="andelsboligbog", alias="register", description="Register id: andelsboligbog.")
    uuid: str
    address: str | None = None
    municipality_code: str | None = Field(None, description="Kommunekode.")
    street_code: str | None = Field(None, description="Vejkode.")
    mortgages: list[Mortgage] = Field(default_factory=list, description="Hæftelser on the share.")
    notices: list[Notice] = Field(default_factory=list, description="Meddelelser.")
    raw: dict[str, Any] | None = None


class AddressCandidate(BaseModel):
    text: str = Field(description="Formatted address from tinglysning.dk autocomplete.")
    street: str | None = None
    house_number: str | None = None
    floor: str | None = None
    door: str | None = None
    postal_code: str | None = None
    city: str | None = None


class SearchHit(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    uuid: str
    address: str | None = None
    register_id: str = Field(alias="register", description="tingbog or andelsboligbog.")


class SearchResponse(BaseModel):
    query: str
    ambiguous: bool = Field(description="True when the address is not specific enough to search the register.")
    resolved_address: str | None = None
    candidates: list[AddressCandidate] = Field(default_factory=list)
    candidate_count: int = 0
    results: list[SearchHit] = Field(default_factory=list)


class LookupResponse(BaseModel):
    query: str
    match_type: str = Field(description="unique, exact, or best. 'best' means the top autocomplete hit was used.")
    matched_address: str | None = None
    alternatives: list[AddressCandidate] = Field(
        default_factory=list,
        description="Other autocomplete hits that were not fetched.",
    )
    other_properties: list[SearchHit] = Field(
        default_factory=list,
        description="Other register rows for the same resolved address.",
    )
    property: PropertyRecord


class ShareLookupResponse(BaseModel):
    query: str
    match_type: str
    matched_address: str | None = None
    alternatives: list[AddressCandidate] = Field(default_factory=list)
    other_shares: list[SearchHit] = Field(default_factory=list)
    share: ShareRecord


class Sale(BaseModel):
    date: str = Field(description="Registration date (YYYY-MM-DD).")
    price_dkk: int = Field(description="Registered trade price in kroner.")
    price_per_sqm: int | float | None = Field(
        None,
        description="Kroner per square metre. Null when Boligsiden did not send an area.",
    )
    sale_type: str | None = Field(
        None,
        description="Trade type as returned by Boligsiden, such as normal, family, auction, or other.",
    )


class ActiveListing(BaseModel):
    """Current Boligsiden listing. Only ``is_for_sale`` is set when the address is not on the market."""

    is_for_sale: bool
    price_dkk: int | None = Field(None, description="Asking price in kroner when the address is for sale.")
    days_on_market: int | None = Field(None, description="Current days on market for the open listing.")
    url: str | None = Field(None, description="Public Boligsiden page for the listing.")

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        if not self.is_for_sale:
            return {"is_for_sale": False}
        return handler(self)


class SalesAddress(BaseModel):
    address: str = Field(description="Formatted address.")
    postal_code: str | None = None
    city: str | None = None
    municipality: str | None = None
    property_type: str | None = Field(None, description="Boligsiden address type, such as villa or condo.")
    living_area_m2: int | float | None = Field(None, description="Living area in square metres, when Boligsiden has it.")
    address_id: str | None = Field(None, description="Boligsiden addressID.")
    case_id: str | None = Field(None, description="Open Boligsiden caseID, when the address is for sale.")
    url: str | None = Field(None, description="Public Boligsiden address page.")


class SalesResponse(BaseModel):
    query: str
    address: SalesAddress
    sales: list[Sale] = Field(default_factory=list, description="Registered trades, newest first.")
    latest_sale: Sale | None = Field(None, description="Most recent registered trade, or null.")
    active_listing: ActiveListing
    raw: dict[str, Any] | None = Field(None, description="Upstream Boligsiden address JSON. Present only when raw=true.")

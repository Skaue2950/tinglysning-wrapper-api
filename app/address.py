"""Turn a free-form Danish address into one upstream search.

Autocomplete (``/tinglysning/unsecrest/address/autocomplete``) does not need
ALTCHA. Property and share search does, so this module decides whether one
upstream search is enough before a token is solved.

* one suggestion, or a suggestion whose text matches the query: search that address
* a query with no house number whose suggestions share one street and postal code:
  search the street (postnummer + vejnavn only)
* otherwise the query is ambiguous
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.models import AddressCandidate

CANDIDATE_LIMIT = 25
_HOUSE_NUMBER = re.compile(r"\d")


@dataclass
class Resolution:
    mode: str
    address: AddressCandidate | None = None
    street_name: str | None = None
    postal_code: str | None = None
    candidates: list[AddressCandidate] = field(default_factory=list)

    @property
    def visible_candidates(self) -> list[AddressCandidate]:
        return self.candidates[:CANDIDATE_LIMIT]


def squash(value: str) -> str:
    return " ".join(value.casefold().split())


def candidate_from_upstream(item: dict) -> AddressCandidate | None:
    if not isinstance(item, dict):
        return None
    adresse = item.get("adresse") if isinstance(item.get("adresse"), dict) else {}
    text = str(item.get("tekst") or "").strip()
    street = _blank(adresse.get("vejnavn"))
    postal_code = _blank(adresse.get("postnummer"))
    if not text and not street:
        return None
    return AddressCandidate(
        text=text or _format_address(adresse),
        street=street,
        house_number=_blank(adresse.get("husnummer")),
        floor=_blank(adresse.get("etage")),
        door=_blank(adresse.get("doer")),
        postal_code=postal_code,
        city=_blank(adresse.get("postdistrikt")),
    )


def resolve_address(query: str, candidates: list[AddressCandidate]) -> Resolution:
    if not candidates:
        return Resolution(mode="none")

    exact = [item for item in candidates if squash(item.text) == squash(query)]
    if len(candidates) == 1:
        return Resolution(mode="unique", address=candidates[0], candidates=candidates)
    if len(exact) == 1:
        return Resolution(mode="exact", address=exact[0], candidates=candidates)

    streets = {(item.postal_code, item.street) for item in candidates if item.postal_code and item.street}
    if len(streets) == 1 and not _HOUSE_NUMBER.search(query):
        postal_code, street = next(iter(streets))
        return Resolution(
            mode="street",
            street_name=street,
            postal_code=postal_code,
            candidates=candidates,
        )
    return Resolution(mode="ambiguous", address=candidates[0], candidates=candidates)


def _blank(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _format_address(adresse: dict) -> str:
    street = " ".join(
        part
        for part in (
            _blank(adresse.get("vejnavn")),
            _blank(adresse.get("husnummer")),
        )
        if part
    )
    city = " ".join(
        part
        for part in (
            _blank(adresse.get("postnummer")),
            _blank(adresse.get("postdistrikt")),
        )
        if part
    )
    return ", ".join(part for part in (street, city) if part)

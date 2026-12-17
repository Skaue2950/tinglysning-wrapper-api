"""Address resolution plus one register read.

Search refuses to guess when several different houses match. Lookup of a full
address uses the unique or exact suggestion. When several houses remain and the
query contains a number, lookup takes the top autocomplete hit and reports the
rest as alternatives. A street name with no number is a search, not a lookup:
lookup answers 409 and points at ``/api/search``.
"""

from __future__ import annotations

import uuid
from typing import Any

from app.address import candidate_from_upstream, resolve_address, squash
from app.errors import AmbiguousAddress, NotFoundError, UpstreamError
from app.models import (
    AddressCandidate,
    LookupResponse,
    PropertyRecord,
    SearchHit,
    SearchResponse,
    ShareLookupResponse,
    ShareRecord,
)
from app.normalize import normalize_property, normalize_share, search_hits


class LookupService:
    def __init__(self, client: Any):
        self.client = client

    def search_properties(self, query: str) -> SearchResponse:
        return self._search(query, register="tingbog", search=self.client.search_ejendom)

    def search_shares(self, query: str) -> SearchResponse:
        return self._search(query, register="andelsboligbog", search=self.client.search_andel)

    def lookup_property(self, query: str, *, include_raw: bool = False) -> LookupResponse:
        text = query.strip()
        if _is_uuid(text):
            raw = self.client.get_tingbog(text)
            return LookupResponse(
                query=text,
                match_type="uuid",
                matched_address=raw.get("adresse"),
                property=PropertyRecord.model_validate(normalize_property(raw, include_raw=include_raw)),
            )

        resolution = self._resolution(text)
        if resolution.mode == "street":
            raise AmbiguousAddress(
                "This query matches a whole street. Add a house number, or use /api/search to list the properties.",
                [item.model_dump() for item in resolution.visible_candidates],
            )
        if resolution.mode == "none" or resolution.address is None:
            raise NotFoundError(f"No address matched {text!r}")

        address = resolution.address
        if not address.postal_code or not address.street:
            raise UpstreamError("Address suggestion was missing a street or postal code")
        raw_hits = self.client.search_ejendom(
            postnummer=address.postal_code,
            vejnavn=address.street,
            husnummer=address.house_number,
            etage=address.floor,
            sidedoer=address.door,
        )
        hits = [SearchHit.model_validate(item) for item in search_hits(raw_hits, register="tingbog")]
        chosen, others = _pick(hits, address.text)
        if chosen is None:
            raise NotFoundError(f"No tingbog entry for {address.text}")
        book = self.client.get_tingbog(chosen.uuid)
        return LookupResponse(
            query=text,
            match_type="best" if resolution.mode == "ambiguous" else resolution.mode,
            matched_address=address.text,
            alternatives=_alternatives(resolution.visible_candidates, address),
            other_properties=others,
            property=PropertyRecord.model_validate(normalize_property(book, include_raw=include_raw)),
        )

    def lookup_share(self, query: str, *, include_raw: bool = False) -> ShareLookupResponse:
        text = query.strip()
        if _is_uuid(text):
            raw = self.client.get_andelsbog(text)
            return ShareLookupResponse(
                query=text,
                match_type="uuid",
                matched_address=raw.get("adresse"),
                share=ShareRecord.model_validate(normalize_share(raw, include_raw=include_raw)),
            )

        resolution = self._resolution(text)
        if resolution.mode == "street":
            raise AmbiguousAddress(
                "This query matches a whole street. Add a house number, or use /api/andel/search to list the shares.",
                [item.model_dump() for item in resolution.visible_candidates],
            )
        if resolution.mode == "none" or resolution.address is None:
            raise NotFoundError(f"No address matched {text!r}")

        address = resolution.address
        if not address.postal_code or not address.street:
            raise UpstreamError("Address suggestion was missing a street or postal code")
        raw_hits = self.client.search_andel(
            postnummer=address.postal_code,
            vejnavn=address.street,
            husnummer=address.house_number,
            etage=address.floor,
            sidedoer=address.door,
        )
        hits = [SearchHit.model_validate(item) for item in search_hits(raw_hits, register="andelsboligbog")]
        chosen, others = _pick(hits, address.text)
        if chosen is None:
            raise NotFoundError(f"No andelsboligbog entry for {address.text}")
        book = self.client.get_andelsbog(chosen.uuid)
        return ShareLookupResponse(
            query=text,
            match_type="best" if resolution.mode == "ambiguous" else resolution.mode,
            matched_address=address.text,
            alternatives=_alternatives(resolution.visible_candidates, address),
            other_shares=others,
            share=ShareRecord.model_validate(normalize_share(book, include_raw=include_raw)),
        )

    def get_property(self, property_uuid: str, *, include_raw: bool = False) -> PropertyRecord:
        raw = self.client.get_tingbog(property_uuid)
        return PropertyRecord.model_validate(normalize_property(raw, include_raw=include_raw))

    def get_share(self, share_uuid: str, *, include_raw: bool = False) -> ShareRecord:
        raw = self.client.get_andelsbog(share_uuid)
        return ShareRecord.model_validate(normalize_share(raw, include_raw=include_raw))

    def _search(self, query: str, *, register: str, search: Any) -> SearchResponse:
        text = query.strip()
        resolution = self._resolution(text)
        if resolution.mode == "none":
            raise NotFoundError(f"No address matched {text!r}")
        if resolution.mode == "ambiguous":
            return SearchResponse(
                query=text,
                ambiguous=True,
                candidates=resolution.visible_candidates,
                candidate_count=len(resolution.candidates),
            )
        if resolution.mode == "street":
            raw = search(postnummer=resolution.postal_code, vejnavn=resolution.street_name)
            resolved = f"{resolution.street_name}, {resolution.postal_code}"
        else:
            address = resolution.address
            if address is None or not address.postal_code or not address.street:
                raise UpstreamError("Address suggestion was missing a street or postal code")
            raw = search(
                postnummer=address.postal_code,
                vejnavn=address.street,
                husnummer=address.house_number,
                etage=address.floor,
                sidedoer=address.door,
            )
            resolved = address.text
        hits = [SearchHit.model_validate(item) for item in search_hits(raw, register=register)]
        return SearchResponse(
            query=text,
            ambiguous=False,
            resolved_address=resolved,
            candidates=resolution.visible_candidates if resolution.mode != "street" else [],
            candidate_count=len(resolution.candidates),
            results=hits,
        )

    def _resolution(self, query: str):
        payload = self.client.autocomplete(query)
        addresses = payload.get("addresses") if isinstance(payload, dict) else None
        candidates: list[AddressCandidate] = []
        for item in addresses or []:
            candidate = candidate_from_upstream(item)
            if candidate and candidate.postal_code and candidate.street:
                candidates.append(candidate)
        return resolve_address(query, candidates)


def _pick(hits: list[SearchHit], wanted: str) -> tuple[SearchHit | None, list[SearchHit]]:
    if not hits:
        return None, []
    wanted_text = squash(wanted)
    exact = [hit for hit in hits if hit.address and squash(hit.address) == wanted_text]
    chosen = exact[0] if exact else hits[0]
    others = [hit for hit in hits if hit.uuid != chosen.uuid]
    return chosen, others


def _alternatives(candidates: list[AddressCandidate], chosen: AddressCandidate) -> list[AddressCandidate]:
    return [item for item in candidates if item.text != chosen.text]


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True

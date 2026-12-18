"""Resolve a free-form Danish address to Boligsiden's registered trades.

``/search/addresses`` filters by street (``roads``) and optional postal code
or city. It does not filter by house number, so that part of the query is
applied to the returned rows. A street with more than one property, and a
house with more than one unit, is ambiguous until the query names the missing
part. One remaining row is the match.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.errors import AmbiguousAddress, NotFoundError, UpstreamError
from app.models import ActiveListing, Sale, SalesAddress, SalesResponse

CANDIDATE_LIMIT = 25
PAGE_SIZE = 100
MAX_PAGES = 10
ADDRESS_SITE = "https://www.boligsiden.dk/adresse/{slug}"

_POSTAL = re.compile(r"\b(\d{4})\b")
_HOUSE_AT_END = re.compile(r"^(?P<street>.+?)\s+(?P<house>\d+\s*[A-Za-zÆØÅæøå]?)$")
_WORD_FLOOR = {
    "st": "0",
    "stuen": "0",
    "kl": "-1",
    "kld": "-1",
    "kaelder": "-1",
    "kælder": "-1",
}
_DOORS = {"tv", "th", "mf"}
_IGNORED_TAIL = {"sal"}


@dataclass
class ParsedQuery:
    raw: str
    street: str | None = None
    house: str | None = None
    floor: str | None = None
    door: str | None = None
    postal_code: str | None = None
    city: str | None = None


@dataclass
class Selection:
    match: dict[str, Any] | None = None
    matches: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SalesRecord:
    """Normalised sales plus the upstream address object they were read from."""

    response: SalesResponse
    payload: dict[str, Any]


class SalesService:
    def __init__(self, client: Any):
        self.client = client

    def get_sales(self, query: str, *, include_raw: bool = False) -> SalesResponse:
        return self.get_record(query, include_raw=include_raw).response

    def get_record(self, query: str, *, include_raw: bool = False) -> SalesRecord:
        text = query.strip()
        if _is_uuid(text):
            detail = self.client.get_address(text)
            return SalesRecord(build_sales_response(text, detail, include_raw=include_raw), detail)

        parsed = parse_address_query(text)
        if not parsed.street:
            raise NotFoundError(f"No address matched {text!r}")

        rows, _total_hits, truncated = self._collect(parsed)
        selection = select_matches(parsed, rows)
        # A single hit inside a truncated street can hide another unit on a later page.
        unique_is_complete = selection.match is not None and not (truncated and parsed.floor is None)
        if unique_is_complete and selection.match is not None:
            address_id = selection.match.get("addressID")
            if not address_id:
                raise UpstreamError("Boligsiden address was missing an addressID")
            detail = self.client.get_address(str(address_id))
            return SalesRecord(build_sales_response(text, detail, include_raw=include_raw), detail)
        if len(selection.matches) > 1 or (truncated and selection.matches):
            count = len(selection.matches)
            raise AmbiguousAddress(_ambiguous_message(count), _candidates(selection.matches))
        if truncated:
            raise AmbiguousAddress(
                "Boligsiden returned more addresses than this lookup will scan. Add a postal code, floor, or door.",
                _candidates(rows),
            )
        raise NotFoundError(f"No address matched {text!r}")

    def _collect(self, parsed: ParsedQuery) -> tuple[list[dict[str, Any]], int, bool]:
        rows: list[dict[str, Any]] = []
        total = 0
        # A street-only query is ambiguous as soon as two properties come back,
        # so the first page is enough. A house number may sit on a later page.
        page_limit = 1 if not parsed.house else MAX_PAGES
        for page in range(1, page_limit + 1):
            payload = self.client.search_addresses(
                roads=parsed.street or "",
                zip_code=parsed.postal_code,
                city=parsed.city if not parsed.postal_code else None,
                page=page,
                per_page=PAGE_SIZE,
            )
            if not isinstance(payload, dict):
                raise UpstreamError("api.boligsiden.dk returned an unexpected search payload")
            batch = payload.get("addresses")
            # A search with no hits returns ``addresses: null``, not an empty list.
            if batch is None:
                batch = []
            if not isinstance(batch, list):
                raise UpstreamError("api.boligsiden.dk search did not return addresses")
            rows.extend(item for item in batch if isinstance(item, dict))
            total = _total(payload, len(rows))
            if len(rows) >= total or not batch:
                return rows, total, False
        return rows, total, len(rows) < total


def parse_address_query(query: str) -> ParsedQuery:
    """Split a free-form Danish address into the parts Boligsiden can match."""

    raw = " ".join(query.replace(";", ",").split())
    parsed = ParsedQuery(raw=raw)
    postal = _POSTAL.search(raw)
    body = raw
    if postal:
        parsed.postal_code = postal.group(1)
        after = raw[postal.end() :].strip(" ,")
        body = raw[: postal.start()].strip(" ,")
        if after:
            parsed.city = after

    parts = [part.strip() for part in body.split(",") if part.strip()]
    if not parts:
        return parsed

    street, house, floor, door = _split_street_part(parts[0])
    parsed.street = street or None
    parsed.house = house
    parsed.floor = floor
    parsed.door = door

    city_bits: list[str] = []
    for part in parts[1:]:
        floor_part, door_part, recognised = _floor_door_fragment(part)
        if recognised:
            if floor_part and parsed.floor is None:
                parsed.floor = floor_part
            if door_part and parsed.door is None:
                parsed.door = door_part
        else:
            city_bits.append(part)
    if city_bits and not parsed.city:
        parsed.city = " ".join(city_bits)
    if parsed.street and not re.search(r"[A-Za-zÆØÅæøå]", parsed.street):
        parsed.street = None
    return parsed


def select_matches(parsed: ParsedQuery, addresses: list[dict[str, Any]]) -> Selection:
    rows = [item for item in addresses if isinstance(item, dict)]
    rows = _filter_road(parsed, rows)
    if parsed.postal_code:
        postal_rows = [item for item in rows if _postal(item) == parsed.postal_code]
        if postal_rows:
            rows = postal_rows
    if parsed.city:
        city_rows = [item for item in rows if _city_matches(item, parsed.city)]
        if city_rows:
            rows = city_rows
    if parsed.house:
        rows = [item for item in rows if _houses_equal(item.get("houseNumber"), parsed.house)]
    if parsed.floor is not None:
        wanted_floor = _norm_floor(parsed.floor)
        rows = [item for item in rows if _norm_floor(item.get("floor")) == wanted_floor]
    if parsed.door is not None:
        wanted_door = _norm_door(parsed.door)
        rows = [item for item in rows if _norm_door(item.get("door")) == wanted_door]
    if len(rows) == 1:
        return Selection(match=rows[0], matches=rows)
    return Selection(matches=rows)


def build_sales_response(query: str, address: dict[str, Any], *, include_raw: bool = False) -> SalesResponse:
    if not isinstance(address, dict):
        raise UpstreamError("api.boligsiden.dk returned an unexpected address payload")
    case = _open_case(address)
    url = _address_url(address)
    sales = normalize_sales(address.get("registrations"))
    listing = _listing(address, case, url)
    fields: dict[str, Any] = {
        "query": query,
        "address": _sales_address(address, case, url),
        "sales": sales,
        "latest_sale": sales[0] if sales else None,
        "active_listing": listing,
    }
    if include_raw:
        fields["raw"] = address
    return SalesResponse.model_validate(fields)


def normalize_sales(registrations: Any) -> list[Sale]:
    if not isinstance(registrations, list):
        return []
    sales: list[Sale] = []
    for item in registrations:
        sale = _sale(item)
        if sale is not None:
            sales.append(sale)
    sales.sort(key=lambda sale: sale.date, reverse=True)
    return sales


def _sale(item: Any) -> Sale | None:
    if not isinstance(item, dict):
        return None
    date = _iso_date(item.get("date"))
    price = _kroner(item.get("amount"))
    if date is None or price is None:
        return None
    sale_type = item.get("type")
    return Sale(
        date=date,
        price_dkk=price,
        price_per_sqm=_price_per_sqm(item, price),
        sale_type=str(sale_type) if sale_type not in (None, "") else None,
    )


def _price_per_sqm(item: dict[str, Any], price: int) -> int | float | None:
    per_area = item.get("perAreaPrice")
    if isinstance(per_area, (int, float)) and not isinstance(per_area, bool):
        return _number(float(per_area))
    for key in ("area", "livingArea"):
        area = item.get(key)
        if isinstance(area, (int, float)) and not isinstance(area, bool) and area:
            return _number(price / float(area))
    return None


def _sales_address(address: dict[str, Any], case: dict[str, Any] | None, url: str | None) -> SalesAddress:
    municipality = address.get("municipality")
    municipality_name = municipality.get("name") if isinstance(municipality, dict) else None
    fields: dict[str, Any] = {
        "address": _format_address(address),
        "postal_code": _postal(address),
        "city": _city(address),
        "municipality": str(municipality_name) if municipality_name else None,
        "property_type": address.get("addressType") or None,
        "address_id": str(address["addressID"]) if address.get("addressID") else None,
        "url": url,
    }
    living = address.get("livingArea")
    if isinstance(living, (int, float)) and not isinstance(living, bool):
        fields["living_area_m2"] = _number(float(living))
    if case and case.get("caseID"):
        fields["case_id"] = str(case["caseID"])
    return SalesAddress.model_validate(fields)


def _listing(address: dict[str, Any], case: dict[str, Any] | None, url: str | None) -> ActiveListing:
    if not address.get("isOnMarket"):
        return ActiveListing(is_for_sale=False)
    price = None
    if case is not None:
        price = _kroner(case.get("priceCash"))
    if price is None:
        price = _kroner(address.get("casePrice"))
    days = _days_on_market(case) if case else None
    return ActiveListing(is_for_sale=True, price_dkk=price, days_on_market=days, url=url)


def _open_case(address: dict[str, Any]) -> dict[str, Any] | None:
    cases = address.get("cases")
    if not isinstance(cases, list):
        return None
    usable = [item for item in cases if isinstance(item, dict)]
    for item in usable:
        if item.get("status") in (None, "open", "active"):
            return item
    return usable[0] if usable else None


def _days_on_market(case: dict[str, Any]) -> int | None:
    value = case.get("daysOnMarket")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, dict):
        current = value.get("current")
        current_days = current.get("days") if isinstance(current, dict) else None
        if isinstance(current_days, (int, float)) and not isinstance(current_days, bool):
            return int(current_days)
        nested_days = value.get("days")
        if isinstance(nested_days, (int, float)) and not isinstance(nested_days, bool):
            return int(nested_days)
    listed = case.get("daysListed")
    listed_days = listed.get("days") if isinstance(listed, dict) else None
    if isinstance(listed_days, (int, float)) and not isinstance(listed_days, bool):
        return int(listed_days)
    return None


def _format_address(address: dict[str, Any]) -> str:
    road = address.get("roadName")
    if not road and isinstance(address.get("road"), dict):
        road = address["road"].get("name")
    number = str(address.get("houseNumber") or "").strip()
    head = " ".join(part for part in (str(road or "").strip(), number) if part)
    extras = [str(address[key]) for key in ("floor", "door") if address.get(key) not in (None, "")]
    locality = " ".join(part for part in (_postal(address) or "", _city(address) or "") if part)
    pieces = [head]
    if extras:
        pieces.append(" ".join(extras))
    if locality:
        pieces.append(locality)
    return ", ".join(piece for piece in pieces if piece)


def _address_url(address: dict[str, Any]) -> str | None:
    slug = address.get("slug") or address.get("slugAddress")
    if not slug:
        return None
    return ADDRESS_SITE.format(slug=slug)


def _filter_road(parsed: ParsedQuery, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    wanted = _fold(parsed.street or "")
    if not wanted:
        return []
    exact = [item for item in rows if _fold(_road(item)) == wanted]
    if exact:
        return exact
    partial = []
    for item in rows:
        name = _fold(_road(item))
        if name and (wanted in name or name in wanted):
            partial.append(item)
    return partial


def _split_street_part(text: str) -> tuple[str, str | None, str | None, str | None]:
    tokens = text.split()
    floor: str | None = None
    door: str | None = None
    if tokens and _token_key(tokens[-1]) in _IGNORED_TAIL:
        tokens.pop()
    if tokens and _is_door_token(tokens[-1]):
        door = _norm_door(tokens.pop())
    if tokens and _is_explicit_floor(tokens[-1], door_was_peeled=door is not None):
        floor = _norm_floor(tokens.pop())
    street_text = " ".join(tokens).strip()
    match = _HOUSE_AT_END.match(street_text)
    if not match or not re.search(r"[A-Za-zÆØÅæøå]", match.group("street")):
        return street_text, None, floor, door
    house = re.sub(r"\s+", "", match.group("house"))
    return match.group("street").strip(), house, floor, door


def _floor_door_fragment(fragment: str) -> tuple[str | None, str | None, bool]:
    tokens = fragment.replace(".", " ").split()
    tokens = [token for token in tokens if _token_key(token) not in _IGNORED_TAIL]
    if not tokens:
        return None, None, False
    if len(tokens) == 1 and _is_floor_word(tokens[0]):
        return _norm_floor(tokens[0]), None, True
    if len(tokens) == 1 and _is_door_token(tokens[0]):
        return None, _norm_door(tokens[0]), True
    if len(tokens) == 2 and _is_floor_word(tokens[0]) and _is_door_token(tokens[1]):
        return _norm_floor(tokens[0]), _norm_door(tokens[1]), True
    if len(tokens) == 1 and tokens[0].isdigit():
        return _norm_floor(tokens[0]), None, True
    return None, None, False


def _is_explicit_floor(token: str, *, door_was_peeled: bool) -> bool:
    if _is_floor_word(token) and not token.rstrip(".").isdigit():
        return True
    if "." in token and _is_floor_word(token):
        return True
    return door_was_peeled and _is_floor_word(token)


def _is_floor_word(token: str) -> bool:
    key = _token_key(token)
    if key in _WORD_FLOOR:
        return True
    bare = token.strip().rstrip(".")
    return bare.isdigit()


def _is_door_token(token: str) -> bool:
    return _token_key(token) in _DOORS


def _token_key(token: str) -> str:
    return _fold(token).rstrip(".")


def _norm_floor(value: Any) -> str | None:
    if value is None:
        return None
    key = _token_key(str(value))
    if not key:
        return None
    if key in _WORD_FLOOR:
        return _WORD_FLOOR[key]
    if key.isdigit() or (key.startswith("-") and key[1:].isdigit()):
        return str(int(key))
    return key


def _norm_door(value: Any) -> str | None:
    if value is None:
        return None
    key = _token_key(str(value))
    return key or None


def _houses_equal(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    a = _fold(re.sub(r"\s+", "", str(left)))
    b = _fold(re.sub(r"\s+", "", str(right)))
    if a == b:
        return True
    if a.isdigit() and b.isdigit():
        return int(a) == int(b)
    return False


def _road(address: dict[str, Any]) -> str:
    road = address.get("roadName")
    if road:
        return str(road)
    nested = address.get("road")
    if isinstance(nested, dict) and nested.get("name"):
        return str(nested["name"])
    return ""


def _postal(address: dict[str, Any]) -> str | None:
    value = address.get("zipCode")
    if value in (None, ""):
        nested = address.get("zip")
        if isinstance(nested, dict):
            value = nested.get("zipCode")
    if value in (None, ""):
        return None
    return str(value)


def _city(address: dict[str, Any]) -> str | None:
    value = address.get("cityName")
    if not value and isinstance(address.get("city"), dict):
        value = address["city"].get("name")
    if not value:
        return None
    text = str(value).strip()
    return text or None


def _city_matches(address: dict[str, Any], city: str) -> bool:
    name = _fold(_city(address) or "")
    wanted = _fold(city)
    if not name or not wanted:
        return False
    return wanted == name or wanted in name or name in wanted


def _candidates(rows: list[dict[str, Any]]) -> list[dict[str, str | None]]:
    candidates = []
    for item in rows[:CANDIDATE_LIMIT]:
        candidates.append(
            {
                "text": _format_address(item),
                "address_id": str(item["addressID"]) if item.get("addressID") else None,
                "postal_code": _postal(item),
                "city": _city(item),
            }
        )
    return candidates


def _ambiguous_message(count: int) -> str:
    if count == 1:
        return "This query matches more than one property. Add a house number, floor, or door."
    return f"This query matches {count} properties. Add a house number, floor, or door."


def _total(payload: dict[str, Any], fallback: int) -> int:
    raw = payload.get("totalHits")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    return int(raw)


def _kroner(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(round(value))


def _number(value: float) -> int | float:
    if value.is_integer():
        return int(value)
    return round(value, 2)


def _iso_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) < 10 or text[4] != "-" or text[7] != "-":
        return None
    day = text[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    return day


def _fold(value: str) -> str:
    text = " ".join(value.casefold().split())
    return text.replace("æ", "ae").replace("ø", "oe").replace("å", "aa")


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True

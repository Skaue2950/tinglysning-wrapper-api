"""Turn a public tinglysning.dk payload into the API models.

The unauthenticated book is a summary. Fields the live payload does not carry
(BFE, area, adkomstdato, købesum, påtaleberettiget) stay null, and are filled
when a future payload includes a recognised key.
"""

from __future__ import annotations

from typing import Any

from app.parsing import as_list, as_names, clean_text, date_from_alias, first, parse_date, parse_money, parse_priority, parse_rate


def normalize_property(raw: dict[str, Any], *, include_raw: bool = False) -> dict[str, Any]:
    vurdering = raw.get("vurdering") if isinstance(raw.get("vurdering"), dict) else {}
    ejendomsnummer = clean_text(first(vurdering, "ejendomsnummer", "ejendomsNummer"))
    if ejendomsnummer is None:
        ejendomsnummer = clean_text(first(raw, "ejendomsnummer", "ejendomsNummer"))
    bfe = clean_text(first(raw, "bfeNummer", "bfe", "hovednoteringsnummer", "bfenummer"))
    area = first(raw, "areal", "area", "grundareal", "bygningsareal")
    area_m2 = _area(area)

    record: dict[str, Any] = {
        "register": "tingbog",
        "uuid": str(raw.get("uuid") or ""),
        "address": clean_text(raw.get("adresse")),
        "property_type": clean_text(first(raw, "ejendomstype", "ejendomsType")),
        "ejendomsnummer": ejendomsnummer,
        "bfe_nummer": bfe,
        "municipality": clean_text(first(vurdering, "kommune") or first(raw, "kommune")),
        "area_m2": area_m2,
        "cadastral_units": [_cadastral(item) for item in as_list(raw.get("matrikler")) if isinstance(item, dict)],
        "owners": [_owner(item) for item in as_list(raw.get("ejere")) if isinstance(item, dict)],
        "mortgages": [_mortgage(item) for item in as_list(raw.get("haeftelser")) if isinstance(item, dict)],
        "easements": [_easement(item) for item in as_list(raw.get("servitutter")) if isinstance(item, dict)],
        "valuation": _valuation(vurdering) if vurdering else None,
    }
    if include_raw:
        record["raw"] = raw
    return record


def normalize_share(raw: dict[str, Any], *, include_raw: bool = False) -> dict[str, Any]:
    kommune_vej = raw.get("kommuneVej") if isinstance(raw.get("kommuneVej"), dict) else {}
    record: dict[str, Any] = {
        "register": "andelsboligbog",
        "uuid": str(raw.get("uuid") or ""),
        "address": clean_text(raw.get("adresse")),
        "municipality_code": clean_text(first(kommune_vej, "kommuneKode", "kommunekode")),
        "street_code": clean_text(first(kommune_vej, "vejKode", "vejkode")),
        "mortgages": [_mortgage(item) for item in as_list(raw.get("haeftelser")) if isinstance(item, dict)],
        "notices": [_notice(item) for item in as_list(raw.get("meddelelser")) if isinstance(item, dict)],
    }
    if include_raw:
        record["raw"] = raw
    return record


def search_hits(raw: dict[str, Any], *, register: str) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for item in as_list(raw.get("items")):
        if not isinstance(item, dict) or not item.get("uuid"):
            continue
        hits.append(
            {
                "uuid": str(item["uuid"]),
                "address": clean_text(item.get("adresse")),
                "register": _register_name(item.get("bog"), register),
            }
        )
    return hits


def _cadastral(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "matrikelnummer": clean_text(first(item, "matrikelnummer", "matrikelNummer")),
        "ejerlav_code": clean_text(first(item, "landsejerlavkode", "landsejerlavKode", "ejerlavskode")),
        "ejerlav_name": clean_text(first(item, "landsejerlavnavn", "landsejerlavNavn", "ejerlavsnavn")),
    }


def _owner(item: dict[str, Any]) -> dict[str, Any]:
    price = parse_money(first(item, "koebesum", "købesum", "koebesumBeloeb", "purchasePrice"), default_currency="DKK")
    return {
        "name": clean_text(first(item, "navn", "name")) or "",
        "share": clean_text(first(item, "andel", "ejerandel", "share")),
        "acquisition_date": parse_date(first(item, "adkomstdato", "adkomstDato", "dato")),
        "purchase_price": price,
    }


def _mortgage(item: dict[str, Any]) -> dict[str, Any]:
    alias = clean_text(first(item, "alias", "datoloebenummer", "datoLoebenummer"))
    creditors = as_names(first(item, "kreditorer", "kreditor"))
    return {
        "uuid": clean_text(item.get("uuid")),
        "type": clean_text(first(item, "haeftelsestype", "type", "dokumenttype")),
        "principal": parse_money(first(item, "hovedstol", "principal"), default_currency="DKK"),
        "creditors": creditors,
        "interest_rate_percent": parse_rate(first(item, "rente", "rentesats")),
        "interest_type": clean_text(first(item, "fastvariabel", "rentetype")),
        "date": parse_date(first(item, "dato", "tinglysningsdato")) or date_from_alias(alias),
        "priority": parse_priority(first(item, "prioritet", "prioritetsstilling")),
        "document_id": alias,
        "version": clean_text(item.get("version")),
    }


def _easement(item: dict[str, Any]) -> dict[str, Any]:
    alias = clean_text(first(item, "alias", "datoloebenummer"))
    text = clean_text(first(item, "tekst", "summary", "beskrivelse"))
    entitled = first(item, "paataleberettiget", "påtaleberettiget", "paataleberettigede")
    entitled_text = None
    if isinstance(entitled, list):
        names = as_names(entitled)
        entitled_text = ", ".join(names) if names else None
    else:
        entitled_text = clean_text(entitled)
    return {
        "uuid": clean_text(item.get("uuid")),
        "title": clean_text(first(item, "titel", "title")) or text,
        "type": clean_text(first(item, "servituttype", "type", "dokumenttype")),
        "date": parse_date(first(item, "dato", "tinglysningsdato")) or date_from_alias(alias),
        "priority": parse_priority(first(item, "prioritet")),
        "entitled_party": entitled_text,
        "text": text,
        "document_id": alias,
        "version": clean_text(item.get("version")),
    }


def _valuation(vurdering: dict[str, Any]) -> dict[str, Any]:
    return {
        "property_value": parse_money(
            first(vurdering, "ejendomsvaerdi", "ejendomsværdi", "ejendomsVaerdi"),
            default_currency="DKK",
        ),
        "land_value": parse_money(first(vurdering, "grundvaerdi", "grundværdi", "grundVaerdi"), default_currency="DKK"),
        "valuation_date": parse_date(first(vurdering, "vurderingsdato", "vurderingsDato")),
        "ejendomsnummer": clean_text(first(vurdering, "ejendomsnummer")),
        "municipality": clean_text(vurdering.get("kommune")),
    }


def _notice(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "document_id": clean_text(first(item, "alias", "datoloebenummer")),
        "type": clean_text(first(item, "dokumenttype", "type")),
        "priority": parse_priority(item.get("prioritet")),
        "decision_date": parse_date(first(item, "afgoerelsesdato", "afgørelsesdato")),
        "additional_text": clean_text(first(item, "tillaegstekst", "tillægstekst")),
        "disposers": as_names(item.get("disponenter")),
        "debtors": as_names(item.get("debitorer")),
    }


def _register_name(value: Any, default: str) -> str:
    text = clean_text(value)
    if not text:
        return default
    key = text.casefold()
    if key in {"tingbog", "andelsboligbog"}:
        return key
    return text


def _area(value: Any) -> int | float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if float(value).is_integer() else float(value)
    parsed = parse_money(value)
    if parsed and isinstance(parsed.get("amount"), (int, float)):
        return parsed["amount"]
    return None

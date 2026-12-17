"""Parse the loosely typed strings in a public tingbog payload.

Amounts such as ``55.000 DKK`` and ``5.218.000 DKK`` use Danish thousands
separators. Interest rates use a dot (``1.5``) or, occasionally, a comma.
Document ids (``alias``) start with ``dd.mm.yyyy`` when a date is known.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

_MONEY = re.compile(
    r"^\s*(?P<num>\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)\s*(?P<cur>[A-Za-z]{3})?\s*$"
)
_ALIAS_DATE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})\b")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def json_number(amount: Decimal) -> int | float:
    if amount == amount.to_integral_value():
        return int(amount)
    return float(amount)


def parse_money(value: Any, *, default_currency: str | None = None) -> dict[str, Any] | None:
    """Return ``{amount, currency, text}`` or ``None`` when ``value`` is empty."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        amount = Decimal(str(value))
        currency = default_currency
        text = f"{json_number(amount)} {currency}".strip() if currency else str(json_number(amount))
        return {"amount": json_number(amount), "currency": currency, "text": text}
    if isinstance(value, dict):
        amount = value.get("amount", value.get("beloeb", value.get("beløb")))
        currency = value.get("currency") or value.get("valuta") or default_currency
        parsed = parse_money(amount, default_currency=currency)
        if parsed is None:
            return None
        if value.get("text"):
            parsed["text"] = str(value["text"])
        return parsed

    text = str(value).strip()
    if not text:
        return None
    match = _MONEY.match(text)
    if not match:
        return {"amount": None, "currency": default_currency, "text": text}
    number = match.group("num").replace(".", "").replace(",", ".")
    try:
        amount = Decimal(number)
    except InvalidOperation:
        return {"amount": None, "currency": default_currency, "text": text}
    currency = match.group("cur") or default_currency
    return {"amount": json_number(amount), "currency": currency, "text": text}


def parse_rate(value: Any) -> float | None:
    """Interest rate in percent. ``0`` is kept; blank means unknown."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().rstrip("%").strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_priority(value: Any) -> int | str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    return text


def parse_date(value: Any) -> str | None:
    """Return an ISO date (``YYYY-MM-DD``) or ``None``."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Milliseconds or seconds since epoch. Ignore implausible years.
        seconds = float(value)
        if seconds > 10_000_000_000:
            seconds /= 1000
        try:
            return datetime.fromtimestamp(seconds, timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    iso = _ISO_DATE.match(text)
    if iso:
        return _safe_date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    alias = _ALIAS_DATE.match(text)
    if alias:
        return _safe_date(int(alias.group(3)), int(alias.group(2)), int(alias.group(1)))
    return None


def date_from_alias(alias: Any) -> str | None:
    if not isinstance(alias, str):
        return None
    return parse_date(alias.strip())


def _safe_date(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def as_names(value: Any) -> list[str]:
    names: list[str] = []
    for item in as_list(value):
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(first(item, "navn", "name") or "").strip()
        else:
            text = str(item).strip()
        if text:
            names.append(text)
    return names


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None

"""Transparent Deal Score from observed register signals.

Each signal is 0–100 when its inputs exist, otherwise null with a reason.
The composite score is the weighted average of the signals that could be
computed. Missing signals are not filled with zeros or demonstration values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from app.opportunity.models import SourcedValue
from app.radar.models import DealScore, DealSignal

WEIGHTS = {
    "building_rights": 25.0,
    "subdivision": 15.0,
    "low_debt": 20.0,
    "long_tenure": 15.0,
    "company_owned": 10.0,
    "risk": 15.0,
}

SCORE_METHOD = (
    "Deal Score is the weighted average of the signals that had observed inputs. "
    "Weights: unused building rights 25, subdivision 15, low registered debt 20, "
    "long tenure 15, company ownership 10, risk/watch 15. "
    "A missing signal is left out of both the numerator and the denominator. "
    "The score is an estimate, not a valuation and not a permission to build or buy."
)

_RISK_RULES = (
    ("fredning", "Fredning nævnt i servitut", 40),
    ("tilbagekøb", "Tilbagekøbsret nævnt i servitut", 30),
    ("tilbagekob", "Tilbagekøbsret nævnt i servitut", 30),
    ("forkøbsret", "Forkøbsret nævnt i servitut", 25),
    ("forkobsret", "Forkøbsret nævnt i servitut", 25),
    ("strandbeskytt", "Strandbeskyttelse nævnt i servitut", 25),
    ("byggelin", "Byggelinje nævnt i servitut", 15),
    ("bebygg", "Bebyggelseservitut", 8),
)


@dataclass
class ScoreInputs:
    residual_floor_m2: float | None = None
    theoretical_floor_m2: float | None = None
    building_rights_potential: bool | None = None
    building_rights_reason: str | None = None
    subdivision_potential: bool | None = None
    plots_at_minimum: float | None = None
    subdivision_reason: str | None = None
    mortgage_principal_dkk: int | None = None
    mortgage_reason: str | None = None
    latest_sale_dkk: int | None = None
    valuation_dkk: int | float | None = None
    latest_sale_date: str | None = None
    acquisition_date: str | None = None
    owner_kind: str | None = None
    owner_reason: str | None = None
    easement_texts: list[str] | None = None
    easement_reason: str | None = None
    neighbourhood_m2_price: float | None = None
    retrieved_at: str = ""
    sources: dict[str, SourcedValue] | None = None


def score_deal(inputs: ScoreInputs) -> tuple[DealScore, list[DealSignal], list[str], list[str], float | None]:
    retrieved = inputs.retrieved_at or _now()
    signals = [
        _building_rights(inputs, retrieved),
        _subdivision(inputs, retrieved),
        _low_debt(inputs, retrieved),
        _tenure(inputs, retrieved),
        _company(inputs, retrieved),
        _risk(inputs, retrieved),
    ]
    available = [signal for signal in signals if signal.score is not None]
    missing = [signal.id for signal in signals if signal.score is None]
    total_weight = sum(WEIGHTS.values())
    used_weight = sum(signal.weight for signal in available)
    completeness = round(used_weight / total_weight, 4) if total_weight else 0.0
    if not available:
        deal = DealScore(
            value=None,
            completeness=0.0,
            confidence="missing",
            method=SCORE_METHOD,
            available_signals=[],
            missing_signals=missing,
        )
    else:
        raw = sum(float(signal.score) * signal.weight for signal in available) / used_weight
        value = int(round(max(0.0, min(100.0, raw))))
        if completeness >= 0.75:
            confidence: str = "high"
        elif completeness >= 0.4:
            confidence = "medium"
        else:
            confidence = "low"
        deal = DealScore(
            value=value,
            completeness=completeness,
            confidence=confidence,  # type: ignore[arg-type]
            method=SCORE_METHOD,
            available_signals=[signal.id for signal in available],
            missing_signals=missing,
        )
    tags = [signal.tag for signal in signals if signal.tag and signal.score is not None]
    risks = []
    risk = next(signal for signal in signals if signal.id == "risk")
    if isinstance(risk.value, dict):
        risks = list(risk.value.get("flags") or [])
    uplift = None
    if inputs.residual_floor_m2 is not None and inputs.residual_floor_m2 > 0 and inputs.neighbourhood_m2_price:
        uplift = round(float(inputs.residual_floor_m2) * float(inputs.neighbourhood_m2_price))
    return deal, signals, [tag for tag in tags if tag], risks, uplift


def years_since(value: str | None, *, today: date | None = None) -> float | None:
    parsed = _parse_date(value)
    if parsed is None:
        return None
    current = today or datetime.now(timezone.utc).date()
    return round((current - parsed).days / 365.25, 2)


def _building_rights(inputs: ScoreInputs, retrieved: str) -> DealSignal:
    method = (
        "Score grows with unused floor area: residual / theoretical maximum, capped at 100. "
        "A non-positive residual scores 12. Missing BBR area, plot area or plan percentage leaves the signal null."
    )
    sourced = inputs.sources or {}
    field_inputs = {
        "residual_floor_m2": sourced.get("residual_floor_m2") or _missing("m2", retrieved, inputs.building_rights_reason or "Residual floor area was not calculated."),
        "theoretical_max_floor_m2": sourced.get("theoretical_max_floor_m2") or _missing("m2", retrieved, "Theoretical floor area was not calculated."),
    }
    if inputs.building_rights_potential is None or inputs.residual_floor_m2 is None or not inputs.theoretical_floor_m2:
        return DealSignal(
            id="building_rights",
            title="Uudnyttet byggeret",
            score=None,
            weight=WEIGHTS["building_rights"],
            confidence="missing",
            method=method,
            missing_reason=inputs.building_rights_reason or "Byggeret kunne ikke beregnes, fordi et input manglede.",
            inputs=field_inputs,
        )
    if inputs.building_rights_potential and inputs.residual_floor_m2 > 0:
        ratio = min(1.0, float(inputs.residual_floor_m2) / float(inputs.theoretical_floor_m2))
        score = round(40 + 60 * ratio, 1)
        tag = "Uudnyttet byggeret"
    else:
        score = 12.0
        tag = None
    return DealSignal(
        id="building_rights",
        title="Uudnyttet byggeret",
        tag=tag,
        score=score,
        weight=WEIGHTS["building_rights"],
        value={"residual_floor_m2": inputs.residual_floor_m2, "theoretical_max_floor_m2": inputs.theoretical_floor_m2, "potential": inputs.building_rights_potential},
        unit="m2",
        confidence="low",
        method=method,
        inputs=field_inputs,
    )


def _subdivision(inputs: ScoreInputs, retrieved: str) -> DealSignal:
    method = (
        "A positive subdivision estimate scores 82. A published ban or a plot below twice the minimum scores 18. "
        "Landzone, missing minuds or missing parcel area leaves the signal null."
    )
    sourced = inputs.sources or {}
    field_inputs = {
        "plots_at_published_minimum": sourced.get("plots_at_published_minimum") or _missing(None, retrieved, inputs.subdivision_reason or "Subdivision was not estimated."),
    }
    if inputs.subdivision_potential is None:
        return DealSignal(
            id="subdivision",
            title="Udstykningspotentiale",
            score=None,
            weight=WEIGHTS["subdivision"],
            confidence="missing",
            method=method,
            missing_reason=inputs.subdivision_reason or "Udstykning kunne ikke vurderes.",
            inputs=field_inputs,
        )
    score = 82.0 if inputs.subdivision_potential else 18.0
    return DealSignal(
        id="subdivision",
        title="Udstykningspotentiale",
        tag="Udstykningspotentiale" if inputs.subdivision_potential else None,
        score=score,
        weight=WEIGHTS["subdivision"],
        value={"potential": inputs.subdivision_potential, "plots_at_published_minimum": inputs.plots_at_minimum},
        confidence="low",
        method=method,
        inputs=field_inputs,
    )


def _low_debt(inputs: ScoreInputs, retrieved: str) -> DealSignal:
    method = (
        "ratio = registered mortgage principals / latest Boligsiden sale, or / public valuation when no sale exists. "
        "Score = 100 × (1 − ratio), clamped to 0–100. This is not a credit decision."
    )
    sourced = inputs.sources or {}
    value_base = inputs.latest_sale_dkk if inputs.latest_sale_dkk not in (None, 0) else inputs.valuation_dkk
    basis = "latest_sale" if inputs.latest_sale_dkk not in (None, 0) else "public_valuation"
    field_inputs = {
        "mortgage_principal_dkk": sourced.get("mortgage_principal_dkk") or _number(inputs.mortgage_principal_dkk, "DKK", retrieved, inputs.mortgage_reason or "Tinglyst gæld blev ikke hentet."),
        "value_basis_dkk": sourced.get("latest_sale_dkk" if basis == "latest_sale" else "valuation_dkk")
        or _number(value_base, "DKK", retrieved, "Hverken seneste handel eller offentlig vurdering var tilgængelig."),
    }
    if inputs.mortgage_principal_dkk is None or value_base in (None, 0):
        reason = inputs.mortgage_reason or "Tinglyst gæld eller værdibasis mangler, så gældssignalet er ikke beregnet."
        return DealSignal(
            id="low_debt",
            title="Lav tinglyst gæld",
            score=None,
            weight=WEIGHTS["low_debt"],
            confidence="missing",
            method=method,
            missing_reason=reason,
            inputs=field_inputs,
        )
    ratio = float(inputs.mortgage_principal_dkk) / float(value_base)
    score = round(max(0.0, min(100.0, 100.0 * (1.0 - ratio))), 1)
    tag = "Lav tinglyst gæld" if ratio <= 0.4 else None
    return DealSignal(
        id="low_debt",
        title="Lav tinglyst gæld",
        tag=tag,
        score=score,
        weight=WEIGHTS["low_debt"],
        value={"mortgage_principal_dkk": inputs.mortgage_principal_dkk, "basis": basis, "basis_dkk": value_base, "ratio": round(ratio, 4)},
        confidence="low",
        method=method,
        inputs=field_inputs,
    )


def _tenure(inputs: ScoreInputs, retrieved: str) -> DealSignal:
    method = (
        "Years since the tingbog acquisition date, or since the latest Boligsiden sale when the public book has no adkomstdato. "
        "Score = min(100, years / 20 × 100). This is an off-market signal, not proof that the owner will sell."
    )
    stamp = inputs.acquisition_date or inputs.latest_sale_date
    years = years_since(stamp)
    sourced = inputs.sources or {}
    field_inputs = {
        "acquisition_date": sourced.get("acquisition_date") or _text(inputs.acquisition_date, retrieved, "The public tingbog did not include adkomstdato."),
        "latest_sale_date": sourced.get("latest_sale_date") or _text(inputs.latest_sale_date, retrieved, "Boligsiden had no registered sale date."),
    }
    if years is None:
        return DealSignal(
            id="long_tenure",
            title="Lang ejertid",
            score=None,
            weight=WEIGHTS["long_tenure"],
            confidence="missing",
            method=method,
            missing_reason="Hverken adkomstdato eller seneste handelsdato var tilgængelig.",
            inputs=field_inputs,
        )
    score = round(min(100.0, max(0.0, years / 20.0 * 100.0)), 1)
    tag = "Lang ejertid" if years >= 10 else None
    return DealSignal(
        id="long_tenure",
        title="Lang ejertid",
        tag=tag,
        score=score,
        weight=WEIGHTS["long_tenure"],
        value={"years": years, "from": "acquisition_date" if inputs.acquisition_date else "latest_sale_date", "date": stamp},
        unit="years",
        confidence="low",
        method=method,
        inputs=field_inputs,
    )


def _company(inputs: ScoreInputs, retrieved: str) -> DealSignal:
    method = (
        "A company owner in the public tingbog scores 78. A private owner scores 28. "
        "CVR is queried only for a company name. A private person is not searched."
    )
    sourced = inputs.sources or {}
    field_inputs = {
        "owner_kind": sourced.get("owner_kind") or _text(inputs.owner_kind, retrieved, inputs.owner_reason or "Ejerforhold blev ikke hentet."),
    }
    if inputs.owner_kind not in {"company", "private_person"}:
        return DealSignal(
            id="company_owned",
            title="Selskabsejet ejendom",
            score=None,
            weight=WEIGHTS["company_owned"],
            confidence="missing",
            method=method,
            missing_reason=inputs.owner_reason or "Tingbogen blev ikke hentet, så ejertype er ukendt.",
            inputs=field_inputs,
        )
    company = inputs.owner_kind == "company"
    return DealSignal(
        id="company_owned",
        title="Selskabsejet ejendom",
        tag="Selskabsejet" if company else None,
        score=78.0 if company else 28.0,
        weight=WEIGHTS["company_owned"],
        value={"owner_kind": inputs.owner_kind},
        confidence="reported",
        method=method,
        inputs=field_inputs,
    )


def _risk(inputs: ScoreInputs, retrieved: str) -> DealSignal:
    method = (
        "Easement titles from the public tingbog are scanned for fredning, tilbagekøb, forkøbsret, "
        "strandbeskyttelse, byggelinje and bebyggelse. A hit lowers the watch score. This is a text match, not a legal reading."
    )
    sourced = inputs.sources or {}
    field_inputs = {
        "easement_count": sourced.get("easement_count") or _number(
            None if inputs.easement_texts is None else len(inputs.easement_texts),
            None,
            retrieved,
            inputs.easement_reason or "Servitutter blev ikke hentet.",
        ),
    }
    if inputs.easement_texts is None:
        return DealSignal(
            id="risk",
            title="Risiko og servitutter",
            score=None,
            weight=WEIGHTS["risk"],
            confidence="missing",
            method=method,
            missing_reason=inputs.easement_reason or "Tingbogen blev ikke hentet, så servitutter er ikke læst.",
            inputs=field_inputs,
        )
    flags = []
    penalty = 0
    blob = " ".join(inputs.easement_texts).casefold()
    seen = set()
    for stem, label, cost in _RISK_RULES:
        if stem in blob and label not in seen:
            flags.append(label)
            penalty += cost
            seen.add(label)
    score = float(max(0, 100 - penalty))
    tag = "Servitut-obs" if flags else None
    return DealSignal(
        id="risk",
        title="Risiko og servitutter",
        tag=tag,
        score=score,
        weight=WEIGHTS["risk"],
        value={"flags": flags, "easement_count": len(inputs.easement_texts)},
        confidence="reported",
        method=method,
        inputs=field_inputs,
    )


def matches_strategy(strategy: str, signals: list[DealSignal], tags: list[str]) -> bool:
    if strategy == "all":
        return True
    by_id = {signal.id: signal for signal in signals}
    if strategy == "building_rights":
        signal = by_id.get("building_rights")
        return bool(signal and isinstance(signal.value, dict) and signal.value.get("potential") is True)
    if strategy == "subdivision":
        signal = by_id.get("subdivision")
        return bool(signal and isinstance(signal.value, dict) and signal.value.get("potential") is True)
    if strategy == "low_debt":
        signal = by_id.get("low_debt")
        return bool(signal and isinstance(signal.value, dict) and (signal.value.get("ratio") or 1) <= 0.4)
    if strategy == "long_tenure":
        signal = by_id.get("long_tenure")
        return bool(signal and isinstance(signal.value, dict) and (signal.value.get("years") or 0) >= 10)
    if strategy == "company_owned":
        return "Selskabsejet" in tags
    return True


def _missing(unit: str | None, retrieved: str, reason: str) -> SourcedValue:
    return SourcedValue(value=None, unit=unit, source="not available", retrieved_at=retrieved, confidence="missing", missing=True, missing_reason=reason)


def _number(value: Any, unit: str | None, retrieved: str, reason: str) -> SourcedValue:
    if value is None:
        return _missing(unit, retrieved, reason)
    return SourcedValue(value=value, unit=unit, source="calculated from the inputs", retrieved_at=retrieved, confidence="derived", missing=False)


def _text(value: Any, retrieved: str, reason: str) -> SourcedValue:
    if value is None or value == "":
        return _missing(None, retrieved, reason)
    return SourcedValue(value=value, source="register", retrieved_at=retrieved, confidence="reported", missing=False)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    text = str(value)[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

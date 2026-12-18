"""Arithmetic estimates. They are not planning decisions.

Building percentage in a municipal frame or local plan is a published figure
for a whole frame, a property, a plot or a parcel. Only the last three can be
applied to one cadastral property. BBR's byg038SamletBygningsareal excludes
basement and roof floor, and a plan's own floor-area definition can differ.
Subdivision uses the published minimum new plot size and the registered
parcel area. It ignores shape, access, the existing building and easements.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.opportunity.codes import PER_PROPERTY_BASIS


@dataclass(frozen=True)
class BuildingRights:
    potential: bool | None
    confidence: str
    method: str
    uncertainty: str
    theoretical_max_floor_m2: float | None
    residual_floor_m2: float | None


@dataclass(frozen=True)
class Subdivision:
    potential: bool | None
    confidence: str
    method: str
    uncertainty: str
    minimum_plot_m2: float | None
    plots_at_minimum: float | None


def building_rights(
    *,
    plot_area_m2: float | None,
    existing_floor_m2: float | None,
    percentage: float | None,
    basis_code: int | None,
    basis_label: str | None,
    floor_area_missing_reason: str | None,
    percentage_missing_reason: str | None,
    zone_label: str | None,
) -> BuildingRights:
    method = (
        "theoretical floor area = registered parcel area × published building percentage / 100, "
        "only when the plan says the percentage applies per property, plot or parcel. "
        "residual = theoretical floor area − BBR byg038SamletBygningsareal. "
        "potential is true only when that residual is greater than zero."
    )
    if percentage is None:
        return BuildingRights(None, "missing", method, percentage_missing_reason or "No building percentage was published on the plan feature that contains this point.", None, None)
    if basis_code not in PER_PROPERTY_BASIS:
        basis = basis_label or (str(basis_code) if basis_code is not None else "not stated")
        return BuildingRights(
            None,
            "missing",
            method,
            f"The published percentage is {percentage:g} percent, calculated for '{basis}'. "
            "That is not applied per property here, so no residual is calculated.",
            None,
            None,
        )
    if plot_area_m2 is None:
        return BuildingRights(None, "missing", method, "The cadastre did not provide registreretAreal, so the percentage cannot be turned into square metres.", None, None)
    theoretical = plot_area_m2 * percentage / 100
    if existing_floor_m2 is None:
        return BuildingRights(
            None,
            "missing",
            method,
            floor_area_missing_reason or "Existing floor area is missing, so unused area is not calculated. Existing area is not assumed to be zero.",
            theoretical,
            None,
        )
    residual = theoretical - existing_floor_m2
    zero = " The matched current floor area is zero; a building with no coordinate in the WFS response would not be in that sum." if existing_floor_m2 == 0 else ""
    zone = f" Zone on the joined zone map: {zone_label}." if zone_label else " No zone label was joined."
    uncertainty = (
        "This is an estimate, not a building right and not a municipal decision. "
        "BBR byg038SamletBygningsareal excludes basement and roof floor. "
        "A local plan text, an easement or a dispensation can say something else. "
        "A published percentage of zero is kept as zero; some plans use zero when the rule is only in the plan text."
        + zero
        + zone
    )
    return BuildingRights(residual > 0, "low", method, uncertainty, theoretical, residual)


def subdivision(
    *,
    plot_area_m2: float | None,
    minimum_plot_m2: float | None,
    forbidden: bool | None,
    regulates_subdivision: bool | None,
    zone_label: str | None,
    faelleslod: bool | None,
    road_parcel: bool,
    minimum_missing_reason: str | None,
) -> Subdivision:
    method = (
        "potential is true only when the zone label is Byzone, the plan does not register a subdivision ban, "
        "the parcel is not a fælleslod or a 7000-road parcel, and registered area is at least twice the "
        "published minimum plot size. That could fit two plots at the published minimum. "
        "It does not check shape, access, buildings or easements."
    )
    if road_parcel:
        return Subdivision(None, "missing", method, "The matrikelnummer starts with 7000, which is the cadastre's road-parcel series. It is not scored as a building plot.", minimum_plot_m2, None)
    if faelleslod:
        return Subdivision(None, "missing", method, "The cadastre marks this parcel as a fælleslod. It is shared and is not scored as a subdivision plot.", minimum_plot_m2, None)
    if zone_label is None:
        return Subdivision(None, "missing", method, "No zone label contains this point, so subdivision is not scored.", minimum_plot_m2, None)
    if zone_label != "Byzone":
        return Subdivision(
            None,
            "missing",
            method,
            f"The joined zone is '{zone_label}'. Landzone and summer-house zones are not scored as ordinary plot splits. This is not a decision that subdivision is impossible.",
            minimum_plot_m2,
            None,
        )
    if forbidden is True:
        return Subdivision(
            False,
            "low",
            method,
            "The local-plan feature that contains this point has udsbefor set. That is the register's flag for a subdivision ban. It is not read as the plan text, and a dispensation is still possible.",
            minimum_plot_m2,
            None,
        )
    if regulates_subdivision is True and minimum_plot_m2 is None and forbidden is None:
        return Subdivision(
            None,
            "missing",
            method,
            "The local plan says subdivision is regulated elsewhere (iudstykreg). No minimum plot size is published on this feature.",
            None,
            None,
        )
    if minimum_plot_m2 is None:
        return Subdivision(None, "missing", method, minimum_missing_reason or "No minimum plot size (minuds) was published on the local-plan feature that contains this point.", None, None)
    if plot_area_m2 is None:
        return Subdivision(None, "missing", method, "Registered parcel area is missing, so it cannot be compared with the minimum plot size.", minimum_plot_m2, None)
    plots = plot_area_m2 / minimum_plot_m2
    potential = plot_area_m2 >= 2 * minimum_plot_m2
    uncertainty = (
        "This compares two published numbers. It is not permission to subdivide. "
        "The parcel shape, road access, the existing building, easements and the plan text are not inputs."
    )
    return Subdivision(potential, "low", method, uncertainty, minimum_plot_m2, plots)

"""Code lists copied from Plandata's published tables.

Live WFS values checked on 18 December 2026 use the upload/download codes on
https://www.plandata.dk/teknisk-information/kategorier-og-koder/kodelister-til-datamodeller
(anvgen 11, 21, 31, …) and the zone list (1 = Byzone). An older introduction
page numbers general use from 1. Unknown codes stay unlabeled.
"""

from __future__ import annotations

GENERAL_USE = {
    11: "Boligområde",
    21: "Blandet bolig og erhverv",
    31: "Erhvervsområde",
    41: "Centerområde",
    51: "Rekreativt område",
    61: "Sommerhusområde",
    71: "Område til offentlige formål",
    81: "Tekniske anlæg",
    91: "Landområde",
    96: "Andet",
}

# https://www.plandata.dk/publikationer/introduktion-til-digitale-kommuneplaner-og-kommuneplantillaeg
# "Kode til upload/download og WFS" for the unit a building percentage is calculated from.
PERCENTAGE_BASIS = {
    1: "Området som helhed",
    2: "Den enkelte ejendom",
    3: "Den enkelte grund",
    4: "Det enkelte jordstykke",
}

PER_PROPERTY_BASIS = {2, 3, 4}

ZONE_STATUS = {
    1: "Byzone",
    2: "Landzone",
    3: "Sommerhusområde",
    4: "Byzone og landzone",
    5: "Sommerhusområde og landzone",
    6: "Byzone og sommerhusområde",
    7: "Byzone, landzone og sommerhusområde",
}


def label(table: dict[int, str], code: int | None) -> str | None:
    if code is None:
        return None
    return table.get(code)

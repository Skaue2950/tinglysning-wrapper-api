from app.address import candidate_from_upstream, resolve_address
from app.models import AddressCandidate


def _candidate(text: str, house: str, *, postal: str = "2960", street: str = "Østre Pennehavevej", floor=None, door=None):
    return AddressCandidate(
        text=text,
        street=street,
        house_number=house,
        floor=floor,
        door=door,
        postal_code=postal,
        city="Rungsted Kyst",
    )


def test_single_suggestion_is_unique():
    only = _candidate("Østre Pennehavevej 21, 2960 Rungsted Kyst", "21")
    resolved = resolve_address("Østre Pennehavevej 21", [only])
    assert resolved.mode == "unique"
    assert resolved.address == only


def test_exact_text_wins_among_several():
    first = _candidate("Østre Pennehavevej 21A, 2960 Rungsted Kyst", "21A")
    exact = _candidate("Østre Pennehavevej 21, 2960 Rungsted Kyst", "21")
    resolved = resolve_address("østre   pennehavevej 21, 2960 rungsted kyst", [first, exact])
    assert resolved.mode == "exact"
    assert resolved.address.house_number == "21"


def test_street_without_a_number_searches_the_street():
    houses = [
        _candidate("Østre Pennehavevej 1A, 2960 Rungsted Kyst", "1A"),
        _candidate("Østre Pennehavevej 1B, 2960 Rungsted Kyst", "1B"),
    ]
    resolved = resolve_address("Østre Pennehavevej", houses)
    assert resolved.mode == "street"
    assert resolved.street_name == "Østre Pennehavevej"
    assert resolved.postal_code == "2960"


def test_numbered_query_with_several_houses_is_ambiguous():
    houses = [
        _candidate("Østre Pennehavevej 1A, 2960 Rungsted Kyst", "1A"),
        _candidate("Østre Pennehavevej 1B, 2960 Rungsted Kyst", "1B"),
    ]
    resolved = resolve_address("Østre Pennehavevej 1", houses)
    assert resolved.mode == "ambiguous"
    assert resolved.address.house_number == "1A"


def test_candidate_from_autocomplete_payload():
    candidate = candidate_from_upstream(
        {
            "tekst": "Vesterbrogade 50, 1. tv, 1620 København V",
            "adresse": {
                "vejnavn": "Vesterbrogade",
                "husnummer": "50",
                "etage": "1",
                "doer": "tv",
                "postnummer": "1620",
                "postdistrikt": "København V",
            },
        }
    )
    assert candidate.floor == "1"
    assert candidate.door == "tv"
    assert candidate.postal_code == "1620"

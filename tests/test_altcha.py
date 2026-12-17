import hashlib
import json

import pytest

from app.altcha import decode_payload, solve_challenge
from app.errors import AltchaError


def _challenge(number: int, *, algorithm: str = "SHA-256", salt: str = "abc?expires=1&", maxnumber: int = 50) -> dict:
    hash_name = algorithm.replace("-", "").lower()
    digest = getattr(hashlib, hash_name)(f"{salt}{number}".encode()).hexdigest()
    return {
        "algorithm": algorithm,
        "challenge": digest,
        "maxnumber": maxnumber,
        "salt": salt,
        "signature": "sig-value",
    }


def test_solve_sha256_matches_browser_payload():
    challenge = _challenge(17)
    token = solve_challenge(challenge)
    payload = decode_payload(token)

    assert payload == {
        "algorithm": "SHA-256",
        "challenge": challenge["challenge"],
        "number": 17,
        "salt": challenge["salt"],
        "signature": "sig-value",
    }
    encoded = json.dumps(payload).encode()
    assert token.encode("ascii") == __import__("base64").b64encode(encoded)
    digest = hashlib.sha256(f"{payload['salt']}{payload['number']}".encode()).hexdigest()
    assert digest == payload["challenge"]


def test_solve_sha512():
    challenge = _challenge(3, algorithm="SHA-512", maxnumber=10)
    payload = decode_payload(solve_challenge(challenge))
    assert payload["number"] == 3
    assert payload["algorithm"] == "SHA-512"


def test_number_zero_is_a_valid_solution():
    challenge = _challenge(0, maxnumber=5)
    assert decode_payload(solve_challenge(challenge))["number"] == 0


def test_rejects_unsupported_algorithm():
    challenge = _challenge(1)
    challenge["algorithm"] = "PBKDF2"
    with pytest.raises(AltchaError, match="Unsupported"):
        solve_challenge(challenge)


def test_rejects_unsolvable_challenge():
    challenge = _challenge(4, maxnumber=2)
    with pytest.raises(AltchaError, match="maxnumber"):
        solve_challenge(challenge)


def test_rejects_oversized_search_space():
    challenge = _challenge(1, maxnumber=2_000_000)
    with pytest.raises(AltchaError, match="outside"):
        solve_challenge(challenge)

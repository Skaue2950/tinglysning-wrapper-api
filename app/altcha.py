"""Solve the ALTCHA proof-of-work issued by tinglysning.dk.

Verified live on 2026-12-17 against
``GET /tinglysning/unsecrest/altcha/fetchChallenge``.

The challenge is JSON::

    {
      "algorithm": "SHA-256",
      "challenge": "<hex digest>",
      "maxnumber": 300000,
      "salt": "<salt>?expires=<unix>&",
      "signature": "<hex>"
    }

The solution is the integer ``number`` in ``0..maxnumber`` for which
``HEX(algorithm(salt + str(number))) == challenge``. The browser widget
submits a standard Base64 JSON payload (``btoa(JSON.stringify(...))``) and
the public search endpoints take that string as the ``token`` query parameter.

``JSON.stringify`` inserts a space after ``:`` and ``,``. ``json.dumps`` does
the same by default, and the server parses the JSON, so key order only has to
stay stable for tests.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from app.errors import AltchaError

_HASHES = {
    "SHA-256": "sha256",
    "SHA-384": "sha384",
    "SHA-512": "sha512",
}

# Live challenges use maxnumber=300000. Cap the search so a hostile or broken
# challenge cannot pin a worker for a long time.
MAX_NUMBER = 1_000_000


def solve_challenge(challenge: dict[str, Any]) -> str:
    """Return the Base64 ALTCHA payload for ``challenge``."""
    if not isinstance(challenge, dict):
        raise AltchaError("ALTCHA challenge was not a JSON object")

    algorithm = str(challenge.get("algorithm") or "")
    hash_name = _HASHES.get(algorithm.upper())
    if hash_name is None:
        raise AltchaError(f"Unsupported ALTCHA algorithm: {algorithm or 'missing'}")

    target = challenge.get("challenge")
    salt = challenge.get("salt")
    signature = challenge.get("signature")
    if not isinstance(target, str) or not target:
        raise AltchaError("ALTCHA challenge is missing a challenge hash")
    if not isinstance(salt, str) or not salt:
        raise AltchaError("ALTCHA challenge is missing a salt")
    if not isinstance(signature, str) or not signature:
        raise AltchaError("ALTCHA challenge is missing a signature")

    try:
        maxnumber = int(challenge.get("maxnumber") or challenge.get("maxNumber") or 0)
    except (TypeError, ValueError) as exc:
        raise AltchaError("ALTCHA maxnumber is not an integer") from exc
    if maxnumber < 0 or maxnumber > MAX_NUMBER:
        raise AltchaError(f"ALTCHA maxnumber {maxnumber} is outside 0..{MAX_NUMBER}")

    digest = getattr(hashlib, hash_name)
    salt_bytes = salt.encode()
    number: int | None = None
    for candidate in range(maxnumber + 1):
        if digest(salt_bytes + str(candidate).encode()).hexdigest() == target:
            number = candidate
            break
    if number is None:
        raise AltchaError("No ALTCHA solution within maxnumber")

    payload = {
        "algorithm": algorithm,
        "challenge": target,
        "number": number,
        "salt": salt,
        "signature": signature,
    }
    return base64.b64encode(json.dumps(payload).encode()).decode("ascii")


def decode_payload(token: str) -> dict[str, Any]:
    """Decode a payload produced by :func:`solve_challenge`. Used by tests."""
    try:
        raw = base64.b64decode(token, validate=True)
        payload = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        raise AltchaError("ALTCHA payload is not Base64 JSON") from exc
    if not isinstance(payload, dict):
        raise AltchaError("ALTCHA payload is not a JSON object")
    return payload

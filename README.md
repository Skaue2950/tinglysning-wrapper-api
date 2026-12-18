# Tinglysning lookup API

A small REST API for the public, unauthenticated property search on [tinglysning.dk](https://www.tinglysning.dk). It solves the site's ALTCHA proof-of-work and returns a normalised JSON document for the Tingbog (ejendom) and, where the address is in that register, the Andelsboligbog.

No API key, MitID login, or certificate is required. The certified system-to-system API (`/tinglysning/rest/`, OCES3) is a different service and is not called.

Interactive OpenAPI docs: [`/docs`](http://127.0.0.1:8000/docs). A Danish test page at [`/`](http://127.0.0.1:8000/) searches Tingbogen or Andelsboligbogen in the browser and, when a lookup matches a whole street (HTTP 409), lists the addresses so you can open one. It is static HTML, CSS and JS served by this app (`app/static/`), with no frontend build, so the same page works under uvicorn, Docker and Vercel.

## What you get

A property response contains:

| Section | JSON | Present in the public book |
| --- | --- | --- |
| Identity and address | `uuid`, `address`, `property_type` | Yes |
| Matrikel | `cadastral_units[]` (`matrikelnummer`, ejerlav code and name) | Yes |
| Municipal property number | `ejendomsnummer` | Yes, when the assessment carries it |
| BFE / hovednoteringsnummer | `bfe_nummer` | No. BFE search is on the logged-in REST API |
| Area | `area_m2` | No, unless a future payload includes it |
| Owners / adkomst | `owners[]` (`name`, `share`, `acquisition_date`, `purchase_price`) | Name and share. Adkomstdato and købesum are not in the public summary |
| Mortgages / hæftelser | `mortgages[]` (type, hovedstol, creditors, interest, date, priority) | Yes. The date is parsed from the dato-løbenummer |
| Easements / servitutter | `easements[]` (title, text, date, priority, `entitled_party`) | Title/summary, date, priority. Påtaleberettiget is not in the public summary |
| Public assessment | `valuation` (ejendomsværdi, grundværdi, vurderingsdato) | Yes |

`null` means this public endpoint did not provide the value. `?raw=true` on a detail route adds the upstream JSON as `raw`.

The Andelsboligbog response has the share address, municipality and street codes, mortgages, and notices (`meddelelser`).

## Verified upstream (17 December 2026)

These are the live unauthenticated routes. The older path `ejendomsoeg/hentejendomsbog/{uuid}` returns 404. The current book route is `henttingbog`.

| Purpose | Method and path |
| --- | --- |
| ALTCHA challenge | `GET /tinglysning/unsecrest/altcha/fetchChallenge` |
| Address suggestions | `GET /tinglysning/unsecrest/address/autocomplete?q=` |
| Tingbog search | `GET /tinglysning/unsecrest/ejendomsoeg/soeg` |
| Tingbog summary | `GET /tinglysning/unsecrest/ejendomsoeg/henttingbog/{uuid}` |
| Andelsbolig search | `GET /tinglysning/unsecrest/andelsoeg/soeg` |
| Andelsbolig summary | `GET /tinglysning/unsecrest/andelsoeg/hentandelsboligbog/{uuid}` |

Search takes `postnummer`, `vejnavn`, and optional `husnummer`, `etage`, `sidedoer`, plus `token`. The token is the Base64 JSON ALTCHA payload (`algorithm`, `challenge`, `number`, `salt`, `signature`). The challenge algorithm seen live is `SHA-256` with `maxnumber` 300000. The solution is the integer `number` where `SHA-256(salt + str(number))` equals `challenge`.

The book endpoints respond with `Content-Type: application/javascript` and a JSON body. A client that sends only `Accept: application/json` gets HTTP 406, so this API sends `Accept: application/json, text/plain, */*`. An invalid token comes back as HTTP 200 with an empty body; the client solves a new challenge and retries that call once. `statuskode` 7 is the site's rate limit. A missing property is HTTP 200 with `statuskode` 1, which this API turns into 404.

Address autocomplete does not need a token. It is how a free-form query becomes `postnummer` / `vejnavn` / `husnummer` / `etage` / `sidedoer`.

## Quick start

Python 3.12 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000/> for the test page, or <http://127.0.0.1:8000/docs> for the API reference.

Docker:

```bash
docker build -t tinglysning-api .
docker run --rm -p 8000:8000 tinglysning-api
```

Vercel builds the FastAPI app in `app/main.py` (`app = create_app()` is exported as `app`) from `requirements.txt`. `vercel.json` gives that function 120 seconds and includes `app/static/` in the bundle, so `/`, `/api/*` and `/docs` are all served by the app. Upstream calls time out after 20 seconds.

### Configuration

Nothing is required. All of these are optional:

| Variable | Default | Meaning |
| --- | --- | --- |
| `TINGLYSNING_BASE_URL` | `https://www.tinglysning.dk` | Upstream origin |
| `TINGLYSNING_TIMEOUT` | `20` | Seconds per upstream call |
| `TINGLYSNING_CACHE_TTL` | `600` | In-memory cache lifetime, in seconds. `0` disables it |
| `TINGLYSNING_USER_AGENT` | `tinglysning-api/1.0 (public register lookup)` | Sent on every upstream call |

There are no secrets. The cache is process-local and holds successful autocomplete, search, and book payloads. Challenges are not cached; each register call gets its own token.

## Endpoints

### `GET /`

Danish test page. The markup, stylesheet and script are in `app/static/`.

### `GET /health`

Process is up. Does not call tinglysning.dk.

```bash
curl -sS http://127.0.0.1:8000/health
```

```json
{"status": "ok", "upstream": "https://www.tinglysning.dk"}
```

### `GET /api/search?q=`

Tingbog search.

* One autocomplete hit, or a hit whose text matches the query: one register search for that address.
* A query with no house number, when every suggestion shares one street and postal code: one street search (`postnummer` + `vejnavn`).
* Several different houses: `ambiguous: true`, `results: []`, and `candidates` you can paste back in. The register is not called.

```bash
curl -sS --get http://127.0.0.1:8000/api/search \
  --data-urlencode 'q=Østre Pennehavevej 21, 2960 Rungsted Kyst'
```

### `GET /api/property/{uuid}?raw=true`

Normalised Tingbog for a UUID returned by search.

```bash
curl -sS http://127.0.0.1:8000/api/property/931d5d4b-128e-42d6-9e7e-feb3ab9a7568
curl -sS 'http://127.0.0.1:8000/api/property/931d5d4b-128e-42d6-9e7e-feb3ab9a7568?raw=true'
```

### `GET /api/lookup?q=`

Search plus the full Tingbog for the match. `q` may be an address or a property UUID.

`match_type` is `unique` or `exact` when the address is unambiguous, `best` when several numbered houses matched and the top suggestion was used (`alternatives` lists the rest), and `uuid` when `q` is a UUID. A street name with no house number returns **409** instead of guessing a house. Use `/api/search` for the street list.

```bash
curl -sS --get http://127.0.0.1:8000/api/lookup \
  --data-urlencode 'q=Østre Pennehavevej 21, 2960 Rungsted Kyst'
```

Abbreviated response, verified live on 17 December 2026 (the book has more mortgages and easements than shown here):

```json
{
  "query": "Østre Pennehavevej 21, 2960 Rungsted Kyst",
  "match_type": "unique",
  "matched_address": "Østre Pennehavevej 21, 2960 Rungsted Kyst",
  "alternatives": [],
  "other_properties": [],
  "property": {
    "register": "tingbog",
    "uuid": "931d5d4b-128e-42d6-9e7e-feb3ab9a7568",
    "address": "Østre Pennehavevej 21, 2960 Rungsted Kyst",
    "property_type": "Parcel",
    "ejendomsnummer": "58493",
    "bfe_nummer": null,
    "municipality": "Hørsholm Kommune",
    "area_m2": null,
    "cadastral_units": [
      {
        "matrikelnummer": "10eo",
        "ejerlav_code": "130753",
        "ejerlav_name": "Vallerød By, Rungsted"
      }
    ],
    "owners": [
      {
        "name": "Boet efter Karen Johanne Worm",
        "share": "1/1",
        "acquisition_date": null,
        "purchase_price": null
      }
    ],
    "mortgages": [
      {
        "type": "Ejerpantebrev",
        "principal": {"amount": 55000, "currency": "DKK", "text": "55.000 DKK"},
        "creditors": ["Boet efter Karen Johanne Worm"],
        "interest_rate_percent": null,
        "date": "1976-04-08",
        "priority": 9,
        "document_id": "08.04.1976-10318-14"
      }
    ],
    "easements": [
      {
        "title": "Dok om bebyggelse, benyttelse mv",
        "type": "Servitut",
        "date": "1896-07-24",
        "priority": 1,
        "entitled_party": null,
        "text": "Dok om bebyggelse, benyttelse mv"
      }
    ],
    "valuation": {
      "property_value": {"amount": 5328000, "currency": "DKK", "text": "5328000 DKK"},
      "land_value": {"amount": 4316000, "currency": "DKK", "text": "4316000 DKK"},
      "valuation_date": "2020-01-01",
      "ejendomsnummer": "58493",
      "municipality": "Hørsholm Kommune"
    }
  }
}
```

### `GET /api/andel/search?q=` and `GET /api/andel/{uuid}`

Same address rules as the Tingbog search, against Andelsboligbogen. An ordinary house often returns an empty `results` list; that is a successful search with no share at that address.

```bash
curl -sS --get http://127.0.0.1:8000/api/andel/search \
  --data-urlencode 'q=Vesterbrogade 50, 1. tv, 1620 København V'
curl -sS http://127.0.0.1:8000/api/andel/e5d5f85b-3820-4acd-b7e8-c3a96e0f4a74
```

### `GET /api/andel/lookup?q=`

One-shot Andelsboligbog lookup. Same match rules as `/api/lookup`.

```bash
curl -sS --get http://127.0.0.1:8000/api/andel/lookup \
  --data-urlencode 'q=Vesterbrogade 50, 1. tv, 1620 København V'
```

## Errors

| HTTP | `code` | When |
| --- | --- | --- |
| 404 | `not_found` | No address suggestion, or the register has no row |
| 409 | `ambiguous_address` | Lookup of a street with no house number. `candidates` is included |
| 422 | | `q` is missing, or the UUID is not a UUID |
| 429 | `rate_limited` | tinglysning.dk returned `statuskode` 7 |
| 502 | `upstream_error` | Timeout, non-JSON body, or an upstream HTTP error |

```json
{"detail": "Ejendommen kunne ikke findes.", "code": "not_found"}
```

## Tests

Unit tests use recorded upstream payloads and a fake transport. They do not call tinglysning.dk.

```bash
pip install -r requirements-dev.txt
pytest
```

The live check is off unless you opt in. It looks up Østre Pennehavevej 21, 2960 Rungsted Kyst and Vesterbrogade 50, 1. tv, 1620 København V.

```bash
TINGLYSNING_LIVE=1 pytest tests/test_live.py
```

## Polite use

Each register read costs the upstream site a challenge and a query. The default cache keeps a successful response for 10 minutes. This is the same public lookup a browser performs; it is not a bulk extract. Back off on HTTP 429.

Names, amounts, and documents in the response are public land-registry data. They still describe real people and real properties.

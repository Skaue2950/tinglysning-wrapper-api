"""HTTP API for the public tinglysning.dk property registers.

Run locally with ``uvicorn app.main:app --reload``. The Danish test page is at
``/`` and interactive docs are at ``/docs``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.boligsiden import BoligsidenClient
from app.client import TinglysningClient
from app.errors import AmbiguousAddress, TinglysningError
from app.models import LookupResponse, PropertyRecord, SalesResponse, SearchResponse, ShareLookupResponse, ShareRecord
from app.sales import SalesService
from app.service import LookupService

logger = logging.getLogger("tinglysning.api")
WEB_DIR = Path(__file__).resolve().parent / "static"

DESCRIPTION = """
Wrapper around the public, unauthenticated tinglysning.dk lookup used by the
Tingbogen and Andelsboligbogen search pages.

No API key is required. Each register call solves the site's ALTCHA
proof-of-work. Address autocomplete does not.

The public book is a summary. It includes owners, the public assessment,
mortgages and easements. It does not include BFE, floor area, adkomstdato,
købesum or påtaleberettiget; those fields are null unless the upstream payload
starts sending them. Matrikel search and BFE search belong to the MitID-backed
REST API and are not called here. Look up by address or by the register UUID.

Pass ``raw=true`` on a detail route to add the upstream JSON as ``raw``.

``GET /api/sales`` reads registered trades from the public Boligsiden API.
That call does not use tinglysning.dk and does not need an API key.
"""


def create_app(client: TinglysningClient | None = None, sales: Any | None = None) -> FastAPI:
    owns_client = client is None
    owns_sales = sales is None
    client = client or TinglysningClient.from_env()
    sales = sales or BoligsidenClient.from_env()
    service = LookupService(client)
    sales_service = SalesService(sales)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if app.state.owns_client:
            app.state.client.close()
        if app.state.owns_sales:
            app.state.sales_client.close()

    app = FastAPI(
        title="Tinglysning lookup API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
    )
    app.state.client = client
    app.state.service = service
    app.state.sales_client = sales
    app.state.sales = sales_service
    app.state.owns_client = owns_client
    app.state.owns_sales = owns_sales

    @app.exception_handler(AmbiguousAddress)
    async def ambiguous_handler(_request: Request, exc: AmbiguousAddress) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code, "candidates": exc.candidates},
        )

    @app.exception_handler(TinglysningError)
    async def error_handler(_request: Request, exc: TinglysningError) -> JSONResponse:
        logger.info("%s %s", exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, "code": exc.code})

    @app.get("/", include_in_schema=False)
    def root() -> FileResponse:
        """Danish test page. Process status stays on ``/health``."""
        return FileResponse(
            WEB_DIR / "index.html",
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        """Process is up. This does not call tinglysning.dk."""
        return {"status": "ok", "upstream": app.state.client.base_url}

    @app.get("/api/search", response_model=SearchResponse, tags=["tingbog"])
    def search_properties(
        q: str = Query(..., min_length=1, max_length=300, description="Free-form Danish address."),
    ) -> SearchResponse:
        """Find Tingbog rows for an address.

        A specific address is searched once. A street name with no house number
        is searched once, when every suggestion shares that street and postal
        code. Several different houses produce ``ambiguous: true`` and address
        candidates, without calling the register.
        """
        return app.state.service.search_properties(q)

    @app.get(
        "/api/property/{property_uuid}",
        response_model=PropertyRecord,
        response_model_exclude_unset=True,
        tags=["tingbog"],
    )
    def get_property(
        property_uuid: UUID,
        raw: bool = Query(False, description="Include the upstream tingbog JSON."),
    ) -> PropertyRecord:
        """Normalised Tingbog summary for a property UUID."""
        return app.state.service.get_property(str(property_uuid), include_raw=raw)

    @app.get("/api/lookup", response_model=LookupResponse, response_model_exclude_unset=True, tags=["tingbog"])
    def lookup_property(
        q: str = Query(..., min_length=1, max_length=300, description="Address or property UUID."),
        raw: bool = Query(False, description="Include the upstream tingbog JSON."),
    ) -> LookupResponse:
        """Resolve an address and return the Tingbog for the match.

        ``match_type`` is ``unique`` or ``exact`` when the address is
        unambiguous, ``best`` when several numbered houses matched and the top
        autocomplete hit was used, and ``uuid`` when ``q`` is a UUID. A street
        name without a house number returns 409.
        """
        return app.state.service.lookup_property(q, include_raw=raw)

    @app.get("/api/andel/search", response_model=SearchResponse, tags=["andelsboligbog"])
    def search_shares(
        q: str = Query(..., min_length=1, max_length=300, description="Free-form Danish address."),
    ) -> SearchResponse:
        """Find Andelsboligbog rows for an address. Same address rules as ``/api/search``."""
        return app.state.service.search_shares(q)

    @app.get(
        "/api/andel/lookup",
        response_model=ShareLookupResponse,
        response_model_exclude_unset=True,
        tags=["andelsboligbog"],
    )
    def lookup_share(
        q: str = Query(..., min_length=1, max_length=300, description="Address or share UUID."),
        raw: bool = Query(False, description="Include the upstream andelsboligbog JSON."),
    ) -> ShareLookupResponse:
        """Resolve an address and return the Andelsboligbog for the match."""
        return app.state.service.lookup_share(q, include_raw=raw)

    @app.get(
        "/api/andel/{share_uuid}",
        response_model=ShareRecord,
        response_model_exclude_unset=True,
        tags=["andelsboligbog"],
    )
    def get_share(
        share_uuid: UUID,
        raw: bool = Query(False, description="Include the upstream andelsboligbog JSON."),
    ) -> ShareRecord:
        """Normalised Andelsboligbog summary for a share UUID."""
        return app.state.service.get_share(str(share_uuid), include_raw=raw)

    @app.get(
        "/api/sales",
        response_model=SalesResponse,
        response_model_exclude_unset=True,
        tags=["sales"],
    )
    def get_sales(
        q: str = Query(..., min_length=1, max_length=300, description="Free-form Danish address or Boligsiden address ID."),
        raw: bool = Query(False, description="Include the upstream Boligsiden address JSON."),
    ) -> SalesResponse:
        """Registered sale prices for one Danish address.

        The address is resolved against Boligsiden. A street with several
        properties, or a house with several units, returns 409 until the query
        names a single one. ``sales`` is newest first. ``latest_sale`` repeats
        the first of those, or is null when Boligsiden has no registered trade.
        """
        return app.state.sales.get_sales(q, include_raw=raw)

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app


app = create_app()

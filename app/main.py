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
from app.cvr import CvrClient
from app.dossier import DossierResponse, DossierService
from app.errors import AmbiguousAddress, TinglysningError
from app.models import LookupResponse, PropertyRecord, SalesResponse, SearchResponse, ShareLookupResponse, ShareRecord
from app.opportunity.models import OpportunitySearchResponse, OpportunitySourcesResponse
from app.opportunity.service import OpportunityService
from app.radar.models import RadarScanResponse
from app.radar.service import RadarService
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

``/api/opportunities/search`` is a separate on-demand search over Plandata
and, when ``DATAFORDELER_API_KEY`` is set, Matriklen and BBR. Scores are
estimates. Missing register values stay null.

``GET /api/dossier`` reads those sources for one address and adds the public
tingbog and Boligsiden sales. Company owners are looked up in the public CVR
API. Private owners are not. Social-media profiles are not collected.

``GET /api/radar/scan`` is Deal-radar. It resolves a Danish postcode, place
or street, or an explicit WGS84 window, discovers parcels with the opportunity
search, enriches the top shortlist from Boligsiden and Tingbogen, and ranks a
transparent Deal Score. CVR is queried only for company owners.
"""


def create_app(
    client: TinglysningClient | None = None,
    sales: Any | None = None,
    opportunity: OpportunityService | None = None,
    dossier: DossierService | None = None,
    radar: RadarService | None = None,
) -> FastAPI:
    owns_client = client is None
    owns_sales = sales is None
    client = client or TinglysningClient.from_env()
    sales = sales or BoligsidenClient.from_env()
    service = LookupService(client)
    sales_service = SalesService(sales)
    owns_opportunity = opportunity is None
    opportunity = opportunity or OpportunityService.from_env()
    owns_dossier = dossier is None
    dossier = dossier or DossierService(service, sales_service, opportunity, CvrClient.from_env())
    owns_radar = radar is None
    radar = radar or RadarService.from_env(opportunity, service, sales_service)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if app.state.owns_client:
            app.state.client.close()
        if app.state.owns_opportunity:
            app.state.opportunity.close()
        if app.state.owns_dossier:
            app.state.dossier.close()
        if app.state.owns_radar:
            app.state.radar.close()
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
    app.state.opportunity = opportunity
    app.state.dossier = dossier
    app.state.radar = radar
    app.state.sales_client = sales
    app.state.sales = sales_service
    app.state.owns_client = owns_client
    app.state.owns_opportunity = owns_opportunity
    app.state.owns_dossier = owns_dossier
    app.state.owns_radar = owns_radar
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

    @app.get("/api/opportunities/sources", response_model=OpportunitySourcesResponse, tags=["opportunities"])
    def opportunity_sources() -> OpportunitySourcesResponse:
        """Which property sources this process will call. Does not contact them."""
        return app.state.opportunity.describe()

    @app.get("/api/opportunities/search", response_model=OpportunitySearchResponse, tags=["opportunities"])
    def search_opportunities(
        west: float = Query(..., description="Western longitude, WGS84."),
        south: float = Query(..., description="Southern latitude, WGS84."),
        east: float = Query(..., description="Eastern longitude, WGS84."),
        north: float = Query(..., description="Northern latitude, WGS84."),
        limit: int = Query(50, ge=1, le=100, description="Maximum features requested from each plan layer, and maximum properties returned."),
        opportunity: str = Query(
            "all",
            pattern="^(all|building_rights|subdivision)$",
            description="all returns the window. building_rights and subdivision add an upstream Plandata filter and keep only properties whose estimate is positive.",
        ),
        include_geometry: bool = Query(False, description="Include GeoJSON. Centroids are always returned when the geometry was fetched."),
    ) -> OpportunitySearchResponse:
        """Find plan areas, and cadastral properties when a Datafordeler key is set.

        The window is sent to Plandata as a bounding box. A building-rights
        search also asks Plandata for ``bebygpct > 0``. A subdivision search
        asks for a published minimum plot size or a registered ban. Matriklen
        and BBR are called only when ``DATAFORDELER_API_KEY`` is set. An
        optional commercial provider is called only when both its URL and key
        are set. Scores are estimates with the inputs that produced them.
        """
        return app.state.opportunity.search(
            west=west,
            south=south,
            east=east,
            north=north,
            limit=limit,
            opportunity=opportunity,
            include_geometry=include_geometry,
        )

    @app.get("/api/dossier", response_model=DossierResponse, response_model_exclude_unset=True, tags=["dossier"])
    def property_dossier(
        q: str = Query(..., min_length=1, max_length=300, description="Free-form Danish address."),
        raw: bool = Query(False, description="Include upstream JSON on the tingbog and Boligsiden sections."),
    ) -> DossierResponse:
        """One address across Tingbogen, Boligsiden, Plandata and, with a key, Matriklen and BBR.

        Company owners from the public tingbog are looked up in CVR API.
        A private owner is returned with name and share only. CVR is not
        queried for that person. Social-media profiles are not collected.
        Ejerfortegnelsen is not queried. A source that fails stays in its
        section; the other sections are still returned. A street with no
        house number is 409. Scores are estimates.
        """
        return app.state.dossier.build(q, include_raw=raw)

    @app.get("/api/radar/scan", response_model=RadarScanResponse, tags=["radar"])
    def radar_scan(
        q: str | None = Query(None, min_length=1, max_length=300, description="Danish postcode, place, city or street, such as 2960 or Rungsted Kyst."),
        west: float | None = Query(None, description="Western longitude, WGS84. Required together with south, east and north when q is omitted."),
        south: float | None = Query(None, description="Southern latitude, WGS84."),
        east: float | None = Query(None, description="Eastern longitude, WGS84."),
        north: float | None = Query(None, description="Northern latitude, WGS84."),
        strategy: str = Query(
            "all",
            pattern="^(all|building_rights|subdivision|low_debt|long_tenure|company_owned)$",
            description="Rank all deals, or keep only one observed strategy.",
        ),
        limit: int = Query(20, ge=1, le=50, description="Maximum ranked deals returned."),
        enrich_top: int = Query(8, ge=0, le=15, description="How many shortlisted properties to enrich from Boligsiden and Tingbogen."),
        include_geometry: bool = Query(False, description="Include parcel GeoJSON."),
    ) -> RadarScanResponse:
        """Scan a Danish area and rank property deals.

        ``q`` is resolved through official Dataforsyningen, DAGI and
        Adressevælger lookups into a window of at most 4 km² inside Denmark.
        An explicit bounding box can be supplied instead. Stage 1 reuses the
        federated opportunity search. Stage 2 enriches ``enrich_top``
        shortlisted properties from Boligsiden and the public tingbog. CVR is
        queried only when the tingbog owner is a company. Missing inputs stay
        null. Without ``DATAFORDELER_API_KEY``, Matriklen and BBR are reported
        as credentials_required and no parcels are invented.
        """
        return app.state.radar.scan(
            q=q,
            west=west,
            south=south,
            east=east,
            north=north,
            strategy=strategy,
            limit=limit,
            enrich_top=enrich_top,
            include_geometry=include_geometry,
        )

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app


app = create_app()

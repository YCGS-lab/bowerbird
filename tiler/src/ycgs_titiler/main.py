"""YCGS titiler application.

/datasets  dataset presets (time steps, band combinations), see router.py
/xarray    titiler.xarray for Zarr / NetCDF by URL, with multi-variable bands
/cog       titiler.core for Cloud-Optimized GeoTIFFs by URL (allow-listed hosts)
/cmr       titiler-cmr (NASA CMR granules), when the `cmr` feature is enabled
/collections, /xyz  the OGC API dispatcher (one URL scheme for every product,
           rendered server side), when the `ogc` feature is enabled (ogc/router.py)
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Annotated

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from rasterio.errors import RasterioIOError
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from titiler.core.dependencies import DefaultDependency
from titiler.core.errors import DEFAULT_STATUS_CODES, add_exception_handlers
from titiler.core.factory import ColorMapFactory, TMSFactory
from titiler.core.factory import TilerFactory as CogTilerFactory
from titiler.core.middleware import CacheControlMiddleware
from titiler.xarray.dependencies import SelDimStr
from titiler.xarray.factory import TilerFactory

from . import presets, timeres
from .edge import EdgeMiddleware
from .limits import RequestLimitsMiddleware
from .readers import MissingCredentials, MultiVarReader, URLNotAllowed, check_url
from .router import PresetMiddleware
from .router import router as presets_router
from .settings import settings

logger = logging.getLogger(__name__)
# GDAL's message when a remote file's host throttles (CHIRPS's answers AWS with 429) or fails
HOST_BUSY = re.compile(r"HTTP response code: (429|5\d\d)\b")


# region multivar-params
@dataclass
class MultiVarParams(DefaultDependency):
    """Xarray dataset options: several variables become bands b1..bn."""

    variables: Annotated[list[str], Query(description="Variable names; each becomes a band (b1, b2, ...).")]
    sel: Annotated[
        list[SelDimStr] | None,
        Query(description="Lazy indexing `{dim}={value}` or `{dim}={method}::{value}`, applied before reading."),
    ] = None
    group: Annotated[str | None, Query(description="Zarr / NetCDF group.")] = None
    decode_times: Annotated[bool | None, Query(description="Decode CF times.")] = None
    expression: Annotated[
        str | None,
        Query(description="Band math on b1..bn, `;` between output bands (e.g. `b1;0.45*b1+0.1*b2+0.45*b3;b3`)."),
    ] = None


# endregion multivar-params


# region cog-path
def allowed_cog_url(url: Annotated[str, Query(description="Dataset URL (allow-listed hosts only)")]) -> str:
    check_url(url)
    return url


# endregion cog-path




# region create-app
def create_app() -> FastAPI:
    app = FastAPI(
        title="YCGS titiler",
        description=__doc__,
        openapi_url="/api",
        docs_url="/api.html",
    )
    add_exception_handlers(
        app,
        {**DEFAULT_STATUS_CODES, URLNotAllowed: 403, MissingCredentials: 503, KeyError: 404, timeres.TimeError: 400},
    )

    @app.exception_handler(RasterioIOError)
    async def rasterio_io_error(request, exc: RasterioIOError):
        # A host that throttled or failed is worth a retry: 503, not 500. Neither is cached.
        busy = bool(HOST_BUSY.search(str(exc)))
        logger.error("%s: %s", request.url.path, exc, exc_info=not busy)
        headers = {"cache-control": "no-store", **({"retry-after": "60"} if busy else {})}
        return JSONResponse({"detail": str(exc)}, status_code=503 if busy else 500, headers=headers)

    xarray = TilerFactory(
        reader=MultiVarReader,
        reader_dependency=MultiVarParams,
        router_prefix="/xarray",
        add_viewer=True,
    )
    app.include_router(xarray.router, prefix="/xarray", tags=["Xarray (Zarr / NetCDF by URL)"])
    cog = CogTilerFactory(path_dependency=allowed_cog_url, router_prefix="/cog")
    app.include_router(cog.router, prefix="/cog", tags=["Cloud-Optimized GeoTIFF by URL"])
    app.include_router(presets_router, prefix="/datasets", tags=["Dataset presets"])
    app.include_router(TMSFactory().router, tags=["Tiling Schemes"])
    app.include_router(ColorMapFactory().router, tags=["ColorMaps"])

    if "cmr" in settings.feature_set:
        if os.environ.get("TITILER_CMR_EARTHDATA_USERNAME") and os.environ.get("TITILER_CMR_EARTHDATA_PASSWORD"):
            app.mount("/cmr", cmr_app())
        else:
            app.mount(
                "/cmr",
                unavailable(
                    "Earthdata login not configured (set TITILER_CMR_EARTHDATA_USERNAME / _PASSWORD, or the Earthdata secret)"
                ),
            )

    ogc = "ogc" in settings.feature_set
    if ogc:
        from .ogc import products as ogc_products
        from .ogc.router import router as ogc_router

        app.include_router(ogc_router)

        @app.exception_handler(ogc_products.ProductError)
        async def product_error(request, exc: ogc_products.ProductError):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status, headers={"cache-control": "no-store"})

    @app.get("/healthz", tags=["Health"])
    def healthz():
        return {"ok": True, "region": os.environ.get("AWS_REGION"), "features": sorted(settings.feature_set)}

    @app.get("/", include_in_schema=False)
    def landing():
        if ogc:  # OGC API - Common landing page: the public API (ogc/openapi.py)
            return {
                "title": "Bowerbird tile API",
                "description": "Map tiles for every Bowerbird map. Documentation: /docs (OpenAPI 3.1: /openapi.json).",
                "links": [
                    {"rel": "self", "href": "/", "type": "application/json"},
                    {"rel": "service-desc", "href": "/openapi.json",
                     "type": "application/vnd.oai.openapi+json;version=3.1", "title": "API description"},
                    {"rel": "service-doc", "href": "/docs", "type": "text/html", "title": "API documentation"},
                    {"rel": "conformance", "href": "/conformance", "type": "application/json"},
                    {"rel": "data", "href": "/collections", "type": "application/json", "title": "Collections"},
                ],
            }
        return {
            "title": "YCGS titiler",
            "links": {
                "datasets": "/datasets",
                "api": "/api.html",
                "xarray": "/xarray",
                "cog": "/cog",
                "cmr": "/cmr/api.html",
            },
        }

    # endregion create-app

    # region middleware-order
    # Last added = outermost: Edge -> CORS -> Limits -> [OGC] -> Preset -> CacheControl -> routes.
    # Preset sits inside CORS so its own error responses get CORS headers too,
    # and outside CacheControl so its Cache-Control wins.
    app.add_middleware(CacheControlMiddleware, cachecontrol="public, max-age=3600", exclude_path={r"/healthz"})
    app.add_middleware(PresetMiddleware)
    if ogc:
        # Outside Preset: tiler-rendered OGC requests become preset requests.
        from .ogc.router import OGCMiddleware

        hybrid = None
        if settings.pmtiles_index:
            from .ogc.hybrid import PMTilesSource

            hybrid = PMTilesSource(settings.pmtiles_index)
        app.add_middleware(OGCMiddleware, hybrid=hybrid)
    # Public requests to /datasets, /cmr, /xarray and /cog within the limits (limits.py); outside
    # OGC, so the dispatcher's own rewrites (within stricter per-product limits) pass unchecked.
    app.add_middleware(RequestLimitsMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
        allow_methods=["GET", "HEAD"],
    )
    app.add_middleware(EdgeMiddleware, secret=settings.origin_verify)
    # endregion middleware-order
    return app


# region cmr-app
def unavailable(detail: str) -> ASGIApp:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        body = json.dumps({"detail": detail}).encode()
        headers = [(b"content-type", b"application/json"), (b"cache-control", b"no-store")]
        await send({"type": "http.response.start", "status": 503, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    return app


def cmr_app() -> FastAPI:
    """titiler-cmr's app, plus an xarray backend for HDF5 groups without coordinates."""
    from titiler.cmr import main as cmr
    from titiler.cmr.dependencies import interpolated_xarray_ds_params
    from titiler.cmr.factory import CMRTilerFactory
    from titiler.core.dependencies import ExpressionParams
    from titiler.xarray.dependencies import DatasetParams as XarrayDatasetParams

    from .granules import CachedCMRBackend
    from .readers import GroupedXarrayGranuleReader

    # Granule searches per parent tile, through the lookup cache (granules.py).
    cmr.xarray.backend = CachedCMRBackend
    cmr.rasterio.backend = CachedCMRBackend
    if not getattr(cmr.app.state, "ycgs_grouped", False):
        grouped = CMRTilerFactory(
            backend=CachedCMRBackend,
            router_prefix="/xarray-grouped",
            dataset_reader=GroupedXarrayGranuleReader,
            reader_dependency=interpolated_xarray_ds_params,
            dataset_dependency=XarrayDatasetParams,
            layer_dependency=ExpressionParams,
            add_statistics=True,
            add_viewer=False,
            add_part=True,
            add_ogc_maps=False,
            templates=cmr.templates,
        )
        cmr.app.include_router(grouped.router, prefix="/xarray-grouped", tags=["Xarray Backend (grouped HDF5)"])
        cmr.app.state.ycgs_grouped = True
    # Lambda (Mangum) does not run lifespans; create the CMR client and Earthdata auth now.
    cmr.startup(cmr.app)
    return cmr.app


# endregion cmr-app


# Validate the presets at import (and include them in a SnapStart snapshot).
presets.catalog()
app = create_app()

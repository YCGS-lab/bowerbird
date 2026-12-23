"""Metadata of the OGC API: landing page, conformance, collections, tilesets and our tile matrix set.

`/conformance` lists a class only if tests/test_ogc_maps.py checks its requirements.

Link relations are given twice, as `http://www.opengis.net/...` and `https://...`: OGC API - Tiles names
the first, OGC API - Maps the second, and clients compare them as text (GDAL's OGCAPI driver knows only
`http://`). GDAL also needs the first map link to be PNG or JPEG, and tile templates to end in
`{tileMatrix}/{tileRow}/{tileCol}`.
"""

from __future__ import annotations

import functools

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .. import limits as L
from . import imaging as I
from . import mapquery as Q
from . import openapi
from . import products as P

router = APIRouter()
REL = "//www.opengis.net/def/rel/ogc/1.0/"
TMS512 = "WebMercatorQuad512"
MM = 0.00028  # meters per pixel at scale 1:1

MAPS = "//www.opengis.net/spec/ogcapi-maps-1/1.0/conf/"
CONFORMANCE = [
    *(f"http://www.opengis.net/spec/ogcapi-common-1/1.0/conf/{c}" for c in ("core", "landing-page", "json")),
    *(f"{s}://www.opengis.net/spec/ogcapi-common-2/1.0/conf/{c}" for s in ("https", "http")
      for c in ("collections", "json")),
    *(f"{s}:{MAPS}{c}" for s in ("https", "http") for c in (
        "core", "collection-map", "tilesets", "background", "scaling", "display-resolution", "spatial-subsetting",
        "datetime", "crs", "png", "jpeg", "tiff", "cors", "api-operations")),
    *(f"http://www.opengis.net/spec/ogcapi-tiles-1/1.0/conf/{c}" for c in (
        "core", "tileset", "tilesets-list", "geodata-tilesets", "png", "jpeg")),
]


def _rel(name: str, href: str, media: str, **extra) -> list[dict]:
    return [{"rel": f"{scheme}:{REL}{name}", "href": href, "type": media, **extra} for scheme in ("http", "https")]


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def has_maps(p: P.Product) -> bool:
    return p.default_provider != "xyz"


def tms_id(p: P.Product) -> str:
    return TMS512 if p.tile_size == P.TILE else "WebMercatorQuad"


# region tile-matrix-set
def _scale(z: int, size: int) -> float:
    """Scale denominator of a zoom (at the equator, 0.28 mm pixels)."""
    return 2 * P.R / size / 2**z / MM


@functools.cache
def tile_matrix_set() -> dict:
    """WebMercatorQuad with tiles of 512 pixels: the same tiles, drawn with twice the detail."""
    return {
        "id": TMS512,
        "title": "Web Mercator quadtree with 512 x 512 pixel tiles",
        "description": "The tiles of WebMercatorQuad (same rows and columns), with 512 pixels a side instead of 256.",
        "crs": "http://www.opengis.net/def/crs/EPSG/0/3857",
        "orderedAxes": ["X", "Y"],
        "tileMatrices": [{
            "id": str(z), "scaleDenominator": _scale(z, P.TILE), "cellSize": 2 * P.R / P.TILE / 2**z,
            "cornerOfOrigin": "topLeft", "pointOfOrigin": [-P.R, P.R],
            "tileWidth": P.TILE, "tileHeight": P.TILE, "matrixWidth": 2**z, "matrixHeight": 2**z,
        } for z in range(L.Limits.max_zoom + 1)],
    }


@router.get(f"/tileMatrixSets/{TMS512}", tags=["OGC API"])
def tile_matrix_set_512():
    return JSONResponse(tile_matrix_set(), headers={"cache-control": "public, max-age=3600"})


# endregion tile-matrix-set


# region service
@router.get("/openapi.json", include_in_schema=False)
def openapi_json():
    """The public API's description (OpenAPI 3.1, ogc/openapi.py); titiler's own is at /api."""
    return JSONResponse(openapi.spec(), media_type="application/vnd.oai.openapi+json;version=3.1",
                        headers={"cache-control": "public, max-age=300"})


@router.get("/docs", include_in_schema=False)
def docs():
    """Its HTML view (Scalar): where CloudFront sends browsers that open the API's root."""
    return HTMLResponse(openapi.docs_html(), headers={"cache-control": "public, max-age=300"})


@router.get("/", tags=["OGC API"])
def landing():
    return {
        "title": "Bowerbird tile API",
        "description": "Map tiles for every Bowerbird map. Documentation: /docs (OpenAPI 3.1: /openapi.json).",
        "links": [
            {"rel": "self", "href": "/", "type": "application/json", "title": "This page"},
            {"rel": "service-desc", "href": "/openapi.json",
             "type": "application/vnd.oai.openapi+json;version=3.1", "title": "API description"},
            {"rel": "service-doc", "href": "/docs", "type": "text/html", "title": "API documentation"},
            {"rel": "conformance", "href": "/conformance", "type": "application/json", "title": "Conformance"},
            *_rel("conformance", "/conformance", "application/json", title="Conformance"),
            {"rel": "data", "href": "/collections", "type": "application/json", "title": "Collections"},
            *_rel("data", "/collections", "application/json", title="Collections"),
            *_rel("tiling-schemes", "/tileMatrixSets", "application/json", title="Tile matrix sets"),
        ],
    }


@router.get("/conformance", tags=["OGC API"])
def conformance():
    return {"conformsTo": CONFORMANCE}


# endregion service


# region collections
def _links(base: str, p: P.Product) -> list[dict]:
    url = f"{base}/collections/{p.id}"
    maps = []
    if has_maps(p):
        maps = [link for f, title in (("png", "Map (PNG)"), ("jpg", "Map (JPEG)"), ("tif", "Map (GeoTIFF)"),
                                      ("cog", "Map (cloud-optimized GeoTIFF)"))
                for link in _rel("map", f"{url}/map" + ("" if f == "png" else f"?f={f}"), I.MEDIA_TYPES[f], title=title)]
    own = "image/png" if has_maps(p) else _native(p)
    return [
        {"rel": "self", "href": url, "type": "application/json", "title": p.title},
        *maps,
        *_rel("tilesets-map", f"{url}/map/tiles", "application/json", title="Map tiles"),
        {"rel": "item", "href": f"{base}/xyz/{p.id}/{{z}}/{{x}}/{{y}}.png", "type": own, "templated": True,
         "title": "Map tiles (XYZ)"},
    ]


def _native(p: P.Product) -> str:
    return I.MEDIA_TYPES[p.providers["xyz"].get("format", "png")]


def _temporal(p: P.Product) -> dict | None:
    if not p.time.get("step"):
        return None
    years = [y for cfg in p.providers.values() for y in cfg.get("variants") or {}]
    interval = [f"{min(years)}-01-01T00:00:00Z", f"{max(years)}-12-31T23:59:59Z"] if years else [None, None]
    return {"interval": [interval], "trs": "http://www.opengis.net/def/uom/ISO-8601/0/Gregorian",
            "step": p.time["step"], "default": p.time.get("default")}


def _collection(base: str, p: P.Product) -> dict:
    out = {
        "id": p.id,
        "title": p.title,
        "description": f"{p.title}: a rendered map ({p.dataset}). {p.position}".strip(),
        "dataset": p.dataset,
        "deployment": p.deployment,
        "providers": list(p.providers),
        "defaultProvider": p.default_provider,
        "minZoom": p.min_zoom,
        "maxZoom": p.max_zoom,
        "tileSize": p.tile_size,
        "extent": {"spatial": {"bbox": [list(p.bounds or [-180, -85.0511287798, 180, 85.0511287798])],
                               "crs": Q.CRS84.uri}},
        "crs": [c.uri for c in (Q.crss(p) if has_maps(p) else (Q.EPSG3857,))],
        # The finest detail there is, and the coarsest shown: GDAL sizes its raster by the first
        "minScaleDenominator": _scale(p.max_zoom, p.tile_size),
        "scaleDenominator": _scale(p.max_zoom, p.tile_size),
        "maxScaleDenominator": _scale(p.min_zoom, p.tile_size),
        "links": _links(base, p),
    }
    if temporal := _temporal(p):
        out["extent"]["temporal"] = temporal
    return out


@router.get("/collections", tags=["OGC API"])
def collections(request: Request):
    base = _base(request)
    every = [_collection(base, p) for p in P.products().values()]
    return {
        "collections": every,
        "numberMatched": len(every),
        "numberReturned": len(every),
        "links": [{"rel": "self", "href": f"{base}/collections", "type": "application/json", "title": "Collections"}],
    }


@router.get("/collections/{pid}", tags=["OGC API"])
def collection(pid: str, request: Request):
    return _collection(_base(request), P.get(pid))


# endregion collections


# region tilesets
def _limits(p: P.Product) -> list[dict]:
    """Rows and columns of each zoom that touch the collection's area."""
    w, s, e, n = p.bounds or (-180, -85.0511287798066, 180, 85.0511287798066)
    (x0, y0), (x1, y1) = P.lonlat_to_3857(w, s), P.lonlat_to_3857(e, n)
    out = []
    for z in range(p.min_zoom, p.max_zoom + 1):
        count, span = 2**z, 2 * P.R / 2**z

        def at(v: float, count=count, span=span) -> int:
            return min(max(int(v / span), 0), count - 1)

        out.append({"tileMatrix": str(z), "minTileRow": at(P.R - y1), "maxTileRow": at(P.R - y0 - 1e-3),
                    "minTileCol": at(x0 + P.R), "maxTileCol": at(x1 + P.R - 1e-3)})
    return out


def _tileset(base: str, p: P.Product) -> dict:
    """A tileset as the list shows it."""
    tms, url = tms_id(p), f"{base}/collections/{p.id}/map/tiles"
    registered = f"http://www.opengis.net/def/tilematrixset/OGC/1.0/{tms}"
    return {
        "title": f"{p.title} ({tms})",
        "dataType": "map",
        "crs": "http://www.opengis.net/def/crs/EPSG/0/3857",
        "tileMatrixSetURI": registered if tms != TMS512 else f"{base}/tileMatrixSets/{tms}",
        "links": [
            {"rel": "self", "href": f"{url}/{tms}", "type": "application/json", "title": "Tileset"},
            *_rel("tiling-scheme", f"{base}/tileMatrixSets/{tms}", "application/json", title="Tile matrix set"),
        ],
    }


@router.get("/collections/{pid}/map/tiles", tags=["OGC API"])
def tilesets(pid: str, request: Request):
    p, base = P.get(pid), _base(request)
    return {"tilesets": [_tileset(base, p)],
            "links": [{"rel": "self", "href": f"{base}/collections/{pid}/map/tiles", "type": "application/json"}]}


@router.get("/collections/{pid}/map/tiles/{tms}", tags=["OGC API"])
def tileset(pid: str, tms: str, request: Request):
    p, base = P.get(pid), _base(request)
    if tms != tms_id(p):
        raise P.ProductError(404, f"{pid} has no tiles in {tms}; use /collections/{pid}/map/tiles/{tms_id(p)}")
    out = _tileset(base, p)
    item = f"{base}/collections/{pid}/map/tiles/{tms}/{{tileMatrix}}/{{tileRow}}/{{tileCol}}"
    formats = ("png", "jpg", "webp", "tif") if has_maps(p) else (None,)
    out["links"] += [{"rel": "item", "href": item + (f"?f={f}" if f else ""), "templated": True,
                      "type": I.MEDIA_TYPES[f] if f else _native(p), "title": "Tiles"} for f in formats]
    w, s, e, n = p.bounds or (-180, -85.0511287798066, 180, 85.0511287798066)
    return {**out, "tileSize": p.tile_size, "tileMatrixSetLimits": _limits(p),
            "boundingBox": {"lowerLeft": [w, s], "upperRight": [e, n], "crs": Q.CRS84.uri}}


# endregion tilesets

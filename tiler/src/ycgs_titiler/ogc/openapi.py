"""The public API's documentation: an OpenAPI 3.1 description (/openapi.json) and its HTML view (/docs, Scalar).

Written by hand for what a map client uses (tiles, maps, collections, time steps), not titiler's internal routes
(those stay at /api and /api.html). The collections come from products.yaml, so the list, zoom ranges and time
steps follow it. Browsers that open the API's root are sent to /docs by CloudFront (terraform/tiler).
"""

from __future__ import annotations

import html
from functools import cache
from typing import Any

from .. import limits as L
from . import products as P

SCALAR_VERSION = "1.86.1"  # @scalar/api-reference, pinned

DESCRIPTION = """\
Map tiles for every map of [Bowerbird](https://ycgs-lab.github.io/bowerbird/), the Yale Center
for Geospatial Solutions' satellite and aerial imagery viewer, from one URL scheme:

```
/xyz/{collectionId}/{z}/{x}/{y}.png?datetime=…
```

Whoever renders a tile, the client gets an image: rendered by this service from the original data (NASA, NOAA,
CHIRPS, ECMWF), fetched from an outside service (Microsoft Planetary Computer, Esri image services, NASA GIBS),
read from pre-generated PMTiles, or (basemaps, Planet) a redirect to the service that has it. The
`x-ycgs-provider` response header says which.

**Tiles** are Web Mercator (`WebMercatorQuad`, the same grid as OpenStreetMap), **512 × 512 pixels** except
basemaps and Planet (256): at a given zoom a 512-pixel tile covers what a 256-pixel tile covers one zoom lower.
Each collection lists its `minZoom`, `maxZoom` and `tileSize`; above `maxZoom` a client should over-zoom.

**Time.** `datetime` picks a time step in the collection's own resolution (`year`: `2023`; `month`: `2026-07`;
`day`: `2024-08-27`; `hour` and finer: `2026-07-20T17:00:00Z`) or a window `start/end` (end exclusive) whose
images are combined with `pixel_selection`. Without it, a collection's representative time step is used.

**Responses.** `200` an image (PNG, WebP or JPEG; check `Content-Type`); `204` no data there (outside coverage,
no scene): draw nothing; `302` a redirect to an outside tile service; JSON errors otherwise. Tiles for fixed
time steps are cached for a year (`Cache-Control`).

**Access.** Public, no key, any origin (CORS `*`). Requests are rate limited; please cache tiles and keep
concurrency modest. Data terms and attribution are those of each source (see each collection).
"""


def _collection_ids() -> tuple[list[str], dict[str, str]]:
    prods = P.products()
    return list(prods), {pid: p.title for pid, p in prods.items()}


def _param(name: str, where: str, schema: dict, description: str, *, required: bool = False, **extra) -> dict:
    return {"name": name, "in": where, "required": required or where == "path", "schema": schema,
            "description": description, **extra}


def _error(description: str) -> dict:
    return {"description": description,
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}


IMAGE = {"content": {t: {"schema": {"type": "string", "format": "binary"}}
                     for t in ("image/png", "image/webp", "image/jpeg")}}


@cache
def spec() -> dict[str, Any]:
    ids, titles = _collection_ids()
    cid = _param("collectionId", "path", {"type": "string", "enum": ids, "x-enumDescriptions": titles},
                 "A collection (map): one of `/collections`.", example="landsat-truecolor")
    time_params = [
        _param("datetime", "query", {"type": "string"},
               "Time step (`2023`, `2026-07`, `2024-08-27`, `2026-07-20T17:00:00Z`) or window `start/end` "
               "(ISO 8601, end exclusive). Default: the collection's representative time step.",
               examples={"day": {"value": "2024-08-27"}, "year": {"value": "2023"},
                         "window": {"value": "2026-07-01T00:00:00Z/2026-09-01T00:00:00Z"}}),
        _param("pixel_selection", "query", {"type": "string", "enum": list(P.PIXEL_SELECTIONS), "default": "first"},
               "How a window's images are combined: the latest valid pixel, or the median or mean of every "
               "image. Landsat and NISAR."),
        _param("max_cloud_cover", "query", {"type": "number", "minimum": 0, "maximum": 100, "default": 20},
               "Landsat: leave out scenes cloudier than this (percent)."),
        _param("api_key", "query", {"type": "string"},
               "Planet: the user's own Planet API key. Planet tiles are always redirected, so the key only "
               "goes to Planet."),
        _param("provider", "query", {"type": "string", "enum": ["tiler", "pc", "esri", "gibs", "xyz"]},
               "Another of the collection's providers (its `providers`), e.g. `gibs` for SMAP. Default: the "
               "first."),
        _param("upstream", "query", {"type": "string", "enum": ["proxy", "redirect"]},
               "Outside providers: fetched and cached here (`proxy`, default) or a redirect to them. Basemaps "
               "and Planet are always redirected."),
    ]
    common_errors = {
        "400": _error("Invalid parameter (time, option, bbox)."),
        "404": _error("Unknown collection, or no data for that time step (e.g. a year without a survey)."),
        "502": _error("The data source or outside provider failed; retry later."),
        "503": _error("The data source or outside provider is throttling requests or briefly unavailable; "
                      "retry after `Retry-After` seconds. Never cached."),
    }
    tile_responses = {
        "200": {"description": "The tile.", **IMAGE,
                "headers": {"x-ycgs-provider": {"schema": {"type": "string"},
                                                "description": "tiler, pc, esri, gibs, pmtiles or xyz"}}},
        "204": {"description": "No data in this tile (outside coverage, or no scene): draw nothing."},
        "302": {"description": "Basemaps and Planet (and `upstream=redirect`): the tile's URL at the outside "
                               "service, in `Location`."},
        "401": _error("Planet without `api_key`."),
        **common_errors,
    }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Bowerbird tile API",
            "version": "1.0",
            "description": DESCRIPTION,
            "contact": {"name": "Yale Center for Geospatial Solutions",
                        "url": "https://github.com/YCGS-lab/multi-resolution-new-haven"},
        },
        "servers": [{"url": "/", "description": "This deployment"}],
        "externalDocs": {"description": "Developer documentation",
                         "url": "https://ycgs-lab.github.io/bowerbird/tiler/single-api"},
        "tags": [
            {"name": "Tiles", "description": "Map tiles: XYZ (as web maps use them) and OGC API - Tiles."},
            {"name": "Collections", "description": "The maps: what each shows, its zooms, time steps and "
                                                   "providers."},
            {"name": "Maps", "description": "One image of an area (OGC API - Maps)."},
            {"name": "Service", "description": "Landing page and conformance (OGC API - Common)."},
        ],
        "paths": {
            "/xyz/{collectionId}/{z}/{x}/{y}.png": {"get": {
                "tags": ["Tiles"], "operationId": "getTile", "summary": "A map tile (XYZ)",
                "description": "The tile at zoom `z`, column `x`, row `y` (XYZ, origin at the top left), e.g. "
                               "for Leaflet, MapLibre or OpenLayers: "
                               "`https://<this host>/xyz/landsat-truecolor/{z}/{x}/{y}.png` with tile size 512. "
                               "The `.png` suffix is part of the URL scheme; the body may be WebP or JPEG "
                               "(see `Content-Type`).",
                "parameters": [cid,
                               _param("z", "path", {"type": "integer", "minimum": 0, "maximum": 22}, "Zoom",
                                      example=11),
                               _param("x", "path", {"type": "integer", "minimum": 0}, "Column", example=608),
                               _param("y", "path", {"type": "integer", "minimum": 0}, "Row", example=765),
                               *time_params],
                "responses": tile_responses,
            }},
            "/collections/{collectionId}/map/tiles/WebMercatorQuad/{tileMatrix}/{tileRow}/{tileCol}": {"get": {
                "tags": ["Tiles"], "operationId": "getMapTile", "summary": "A map tile (OGC API - Tiles)",
                "description": "The same tile as `/xyz/…`, addressed as OGC API - Tiles does "
                               "(`tileMatrix` = z, `tileRow` = y, `tileCol` = x).",
                "parameters": [cid,
                               _param("tileMatrix", "path", {"type": "integer"}, "Zoom", example=11),
                               _param("tileRow", "path", {"type": "integer"}, "Row (y)", example=765),
                               _param("tileCol", "path", {"type": "integer"}, "Column (x)", example=608),
                               _param("f", "query", {"type": "string", "enum": ["png", "webp", "jpg"]},
                                      "Format (outside providers keep their own)."),
                               *time_params],
                "responses": tile_responses,
            }},
            "/collections": {"get": {
                "tags": ["Collections"], "operationId": "getCollections", "summary": "Every map",
                "responses": {"200": {"description": "The collections.", "content": {"application/json": {
                    "schema": {"type": "object", "properties": {
                        "collections": {"type": "array", "items": {"$ref": "#/components/schemas/Collection"}},
                        "links": {"type": "array", "items": {"$ref": "#/components/schemas/Link"}}}}}}}},
            }},
            "/collections/{collectionId}": {"get": {
                "tags": ["Collections"], "operationId": "getCollection", "summary": "One map",
                "parameters": [cid],
                "responses": {"200": {"description": "The collection.", "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Collection"}}}},
                    "404": _error("Unknown collection.")},
            }},
            "/collections/{collectionId}/times": {"get": {
                "tags": ["Collections"], "operationId": "getTimes",
                "summary": "Time steps with data (collections this service renders from a time series)",
                "description": "The time steps of a gridded time series this service reads directly "
                               "(ERA5-Land: hourly, about five days behind). Other collections' times come "
                               "from their own catalogs (STAC, CMR) and answer 404 here.",
                "parameters": [cid,
                               _param("start", "query", {"type": "string", "format": "date-time"}, "From"),
                               _param("end", "query", {"type": "string", "format": "date-time"}, "To")],
                "responses": {"200": {"description": "The time steps.", "content": {"application/json": {
                    "schema": {"type": "object", "properties": {
                        "times": {"type": "array", "items": {"type": "object", "properties": {
                            "datetime": {"type": "string", "format": "date-time"}}}},
                        "count": {"type": "integer"}}}}}},
                    **common_errors},
            }},
            "/collections/{collectionId}/map": {"get": {
                "tags": ["Maps"], "operationId": "getMap", "summary": "An image of an area (OGC API - Maps)",
                "parameters": [cid,
                               _param("bbox", "query", {"type": "string"}, "minx,miny,maxx,maxy",
                                      required=True, example="-73.05,41.25,-72.79,41.36"),
                               _param("bbox-crs", "query", {"type": "string", "default":
                                      "http://www.opengis.net/def/crs/OGC/1.3/CRS84"},
                                      "CRS84 (longitude, latitude) or EPSG:3857"),
                               _param("width", "query", {"type": "integer", "minimum": 1, "maximum": L.limits().max_pixels,
                                                         "default": 1024}, "Pixels"),
                               _param("height", "query", {"type": "integer", "minimum": 1, "maximum": L.limits().max_pixels,
                                                          "default": 1024}, "Pixels"),
                               _param("f", "query", {"type": "string", "enum": ["png", "webp", "jpg"]}, "Format"),
                               *time_params],
                "responses": {"200": {"description": "The image.", **IMAGE},
                              "204": {"description": "No data in the area."},
                              "501": _error("Not available for basemaps and Planet (tile services only)."),
                              **common_errors},
            }},
            "/": {"get": {
                "tags": ["Service"], "operationId": "getLanding", "summary": "Landing page",
                "description": "Links to the collections, conformance, this description (`service-desc`) "
                               "and its HTML view (`service-doc`). Browsers asking for HTML are sent to /docs.",
                "responses": {"200": {"description": "The landing page.", "content": {"application/json": {
                    "schema": {"type": "object", "properties": {
                        "title": {"type": "string"}, "description": {"type": "string"},
                        "links": {"type": "array", "items": {"$ref": "#/components/schemas/Link"}}}}}}}},
            }},
            "/conformance": {"get": {
                "tags": ["Service"], "operationId": "getConformance", "summary": "OGC conformance classes",
                "responses": {"200": {"description": "The conformance classes.", "content": {"application/json": {
                    "schema": {"type": "object", "properties": {
                        "conformsTo": {"type": "array", "items": {"type": "string"}}}}}}}},
            }},
        },
        "components": {"schemas": {
            "Link": {"type": "object", "required": ["href", "rel"], "properties": {
                "href": {"type": "string"}, "rel": {"type": "string"}, "type": {"type": "string"},
                "title": {"type": "string"}, "templated": {"type": "boolean"}}},
            "Collection": {"type": "object", "properties": {
                "id": {"type": "string", "example": "landsat-truecolor"},
                "title": {"type": "string"},
                "dataset": {"type": "string", "description": "The source dataset (collections of one dataset "
                                                             "share its time steps)."},
                "deployment": {"type": "string", "description": "The region that serves it (nasa: us-west-2, "
                                                                "noaa: us-east-1, ecmwf: eu-central-1)."},
                "providers": {"type": "array", "items": {"type": "string"}},
                "defaultProvider": {"type": "string"},
                "minZoom": {"type": "integer"}, "maxZoom": {"type": "integer"},
                "tileSize": {"type": "integer", "enum": [256, 512]},
                "extent": {"type": "object", "properties": {
                    "spatial": {"type": "object", "properties": {
                        "bbox": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
                        "crs": {"type": "string"}}},
                    "temporal": {"type": ["object", "null"], "properties": {
                        "step": {"type": "string", "enum": ["year", "month", "day", "hour", "time"]},
                        "default": {"type": ["string", "null"],
                                    "description": "Representative time step (used without datetime)."}}}}},
                "links": {"type": "array", "items": {"$ref": "#/components/schemas/Link"}},
            }},
            "Error": {"type": "object", "properties": {"detail": {"type": "string"}}},
        }},
    }


def docs_html() -> str:
    title = html.escape(spec()["info"]["title"])
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <link rel="service-desc" type="application/vnd.oai.openapi+json;version=3.1" href="/openapi.json">
</head>
<body>
  <div id="app"></div>
  <script src="https://cdn.jsdelivr.net/npm/@scalar/api-reference@{SCALAR_VERSION}"></script>
  <script>
    Scalar.createApiReference("#app", {{
      url: "/openapi.json",
      hideModels: false,
      defaultHttpClient: {{ targetKey: "shell", clientKey: "curl" }},
      metaData: {{ title: "{title}" }},
    }});
  </script>
  <noscript>This page needs JavaScript. The API description is at <a href="/openapi.json">/openapi.json</a>
    (OpenAPI 3.1).</noscript>
</body>
</html>
"""

"""CMR granule searches through the lookup cache (titiler-cmr's mosaic backend).

titiler-cmr searches CMR once per tile, point or bbox request, for the
granules intersecting that request. CMR's latency varies from ~0.15 s to
over 20 s for the same query, so a viewport of tiles can wait seconds on
search alone. `CachedCMRBackend` instead searches once per *parent tile*
(the Web Mercator tile at `YCGS_GRANULE_CACHE_ZOOM`, default 8, ~120 km at
New Haven, containing the request), stores the result in the lookup cache,
and picks each request's granules from it locally, the way titiler-cmr's
`get_granules` would: in CMR order, granules intersecting the request,
stopping once it is covered.

The parent search stops once the parent tile is covered, so the request's
granules are a prefix of the same ordered list. If the stored list was cut
off at `SEARCH_LIMIT` before the request was covered, the request falls
back to its own CMR search. Requests that read every granule
(`exitwhenfull=false`: window medians and means) are cached per parent tile
too, as the full list.

A dataset may read several collections, in order of preference
(`collection_concept_id: A,B`, e.g. NISAR GCOV V1, then provisional): one CMR
search covers them all (CMR takes the key repeated), and when collections
hold the same acquisition the preferred one's granule is kept (`prefer`).

Coverage is checked here (`until_covered`), not by titiler-cmr, which reads
footprints as plain lon/lat polygons: one crossing the antimeridian then spans
the rest of the world (covering tiles it has no data for), and is often
self-intersecting, which fails the union. `footprint` reads them as CMR does.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
from collections.abc import Iterable
from typing import Any

import shapely
import shapely.geometry
from geojson_pydantic.geometries import Geometry, Polygon
from httpx2 import Client
from morecantile import Tile
from pydantic import AliasChoices, Field
from rio_tiler.constants import WEB_MERCATOR_TMS
from titiler.cmr.backend import CMRBackend
from titiler.cmr.models import Granule, GranuleSearch
from titiler.cmr.query import CMR_GRANULE_SEARCH_API, get_granules

from . import lookups

CACHE_ZOOM = int(os.environ.get("YCGS_GRANULE_CACHE_ZOOM", "8"))
SEARCH_LIMIT = 200
PAGE_SIZE = 50
# Granules within this distance (degrees, ~100 m) of a request count as
# intersecting it: CMR intersects on the sphere, shapely in lon/lat, and an
# extra granule only costs a read that finds no pixels, a missing one a gap.
INTERSECT_SLACK = 1e-3
# titiler-cmr's get_granules default
DEFAULT_LIMIT = 100
KIND = "cmr-granules"
MAX_LAT = 85.0511287798066
# Degrees (~0.1 mm): over the rounding error of tile bounds, under any tile's size
EDGE_EPS = 1e-9
WORLD = shapely.box(-180, -90, 180, 90)


# region collections
def concept_ids(value: str | list[str] | None) -> list[str]:
    """The collection concept ids of a `collection_concept_id` value ("A,B" or a list), in order."""
    if not value:
        return []
    parts = value if isinstance(value, list) else value.split(",")
    return [p.strip() for p in parts if p.strip()]


class MultiGranuleSearch(GranuleSearch):
    """A GranuleSearch over several collections: `collection_concept_id` is a
    list, which titiler-cmr's query building sends to CMR as a repeated key."""

    collection_concept_id: list[str] | None = Field(  # type: ignore[assignment]
        default=None,
        validation_alias=AliasChoices("collection_concept_id", "concept_id"),
    )


def normalize(search: GranuleSearch) -> GranuleSearch:
    """`search` with an "A,B" collection value as a MultiGranuleSearch (lists stay lists)."""
    ids = concept_ids(search.collection_concept_id)
    if len(ids) < 2 or isinstance(search, MultiGranuleSearch):
        return search
    return MultiGranuleSearch.model_validate({**search.model_dump(exclude_none=True), "collection_concept_id": ids})


def search_model(data: dict) -> GranuleSearch:
    """The search of a lookup query (its JSON form)."""
    if isinstance(data.get("collection_concept_id"), list):
        return MultiGranuleSearch.model_validate(data)
    return GranuleSearch.model_validate(data)


# NISAR L2 product names: ..._GCOV_{cycle}_{track}_{A|D}_{frame}_{mode}_{pol}_{obs}_{start}_{end}_{crid}_..._{counter}
NISAR_NAME = re.compile(
    r"^NISAR_L2_[A-Z]+_GCOV_\d{3}_(?P<track>\d{3})_(?P<dir>[AD])_(?P<frame>\d{3})_\w{4}_\w{4}_\w_"
    r"(?P<start>\d{8}T\d{6})_\d{8}T\d{6}_\w+_(?P<counter>\d{3})$"
)


def acquisition(g: Granule) -> tuple[tuple, int]:
    """(what the granule shows, its product counter): granules with the same key are the same
    acquisition (a reprocessing, or the same scene in another collection)."""
    m = NISAR_NAME.match(g.granule_ur)
    if not m:
        return (g.granule_ur,), 0
    return (m["track"], m["dir"], m["frame"], m["start"]), int(m["counter"])


def prefer(granules: list[Granule], order: list[str]) -> list[Granule]:
    """One granule per acquisition: from the earliest collection in `order`, then the highest
    product counter (_002 over _001); at the position of the acquisition's first granule."""
    if len(order) < 2 and not any(acquisition(g)[1] > 1 for g in granules):
        return granules
    rank = {c: i for i, c in enumerate(order)}

    def worse(g: Granule) -> tuple[int, int]:
        return rank.get(g.collection_concept_id, len(order)), -acquisition(g)[1]

    best: dict[tuple, Granule] = {}
    first: list[tuple] = []
    for g in granules:
        key = acquisition(g)[0]
        cur = best.get(key)
        if cur is None:
            first.append(key)
            best[key] = g
        elif worse(g) < worse(cur):
            best[key] = g
    return [best[k] for k in first]


# endregion collections


# region parent-tile
def _inset(lo: float, hi: float, limit: float) -> tuple[float, float]:
    """[lo, hi] moved in by EDGE_EPS at both ends (to its middle if smaller than that), within +-limit."""
    mid = (lo + hi) / 2
    inner = min(lo + EDGE_EPS, mid), max(hi - EDGE_EPS, mid)
    limit -= EDGE_EPS
    return max(-limit, min(inner[0], limit)), max(-limit, min(inner[1], limit))


def parent_tile(bounds: tuple[float, float, float, float], zoom: int = CACHE_ZOOM) -> Tile:
    """The highest-zoom tile, at most `zoom`, containing lon/lat `bounds`.

    The bounds of a tile are computed, and may lie a rounding error outside it: all
    four edges are moved in, so that a tile is in itself, not in its neighbour too."""
    minx, miny, maxx, maxy = bounds
    w, e = _inset(minx, maxx, 180.0)
    s, n = _inset(miny, maxy, MAX_LAT)
    for z in range(zoom, 0, -1):
        if (t := WEB_MERCATOR_TMS.tile(w, n, z)) == WEB_MERCATOR_TMS.tile(e, s, z):
            return t
    return Tile(0, 0, 0)


# endregion parent-tile


# region footprint
def _wrap(shape: shapely.Geometry) -> shapely.Geometry:
    """`shape`, whose longitudes may run past +-180, cut at the antimeridian into [-180, 180]."""
    if -180 <= shape.bounds[0] and shape.bounds[2] <= 180:
        return shape
    turns = [shapely.transform(shape, lambda xy, d=d: xy + [d, 0]) for d in (-360, 0, 360)]
    return shapely.union_all([t.intersection(WORLD) for t in turns])


def _ring(points: list[tuple[float, float]]) -> tuple[shapely.Geometry, bool]:
    """(the area inside a CMR polygon's boundary, whether it may count as covered).

    The boundary's edges are the short way around the globe, so a longitude jump of
    more than 180 degrees is an antimeridian crossing. An area around a pole, or one
    whose boundary crosses itself, is only approximate: it doesn't count as covered.
    """
    if points[0] != points[-1]:
        points = [*points, points[0]]
    ring = [points[0]]
    for lon, lat in points[1:]:
        ring.append((lon - 360 * round((lon - ring[-1][0]) / 360), lat))
    exact = True
    if abs(ring[-1][0] - ring[0][0]) > 180:  # once around the globe: close it over the pole
        pole = 90.0 if sum(lat for _, lat in ring) > 0 else -90.0
        ring += [(ring[-1][0], pole), (ring[0][0], pole)]
        exact = False
    shape: shapely.Geometry = shapely.Polygon(ring)
    if not shape.is_valid:
        shape, exact = shapely.make_valid(shape), False
    return _wrap(shape), exact


def footprint(g: Granule) -> tuple[shapely.Geometry | None, shapely.Geometry | None]:
    """(the granule's footprint, the part of it that may count as covered), in lon/lat
    within [-180, 180]; None: unknown. Both are valid geometries."""
    domain = g.spatial_extent and g.spatial_extent.horizontal_spatial_domain
    geom = domain.geometry if domain else None
    parts: list[tuple[shapely.Geometry, bool]] = []
    if geom and geom.g_polygons:
        parts = [_ring([(p.longitude, p.latitude) for p in poly.boundary.points]) for poly in geom.g_polygons]
    elif geom and geom.bounding_rectangles:
        for r in geom.bounding_rectangles:
            east = r.east + 360 if r.east < r.west else r.east
            parts.append((_wrap(shapely.box(r.west, r.south, east, r.north)), True))
    if not parts:
        return None, None
    covers = [shape for shape, exact in parts if exact]
    return shapely.union_all([shape for shape, _ in parts]), shapely.union_all(covers) if covers else None


# endregion footprint


# region until-covered
def until_covered(
    granules: Iterable[Granule],
    shape: shapely.Geometry,
    tolerance: float,
    limit: int,
    skipcovered: bool,
    stop_when_covered: bool = True,
    within: shapely.Geometry | None = None,
) -> tuple[list[Granule], bool]:
    """The first of `granules` (read lazily) until they cover `shape`, and whether the
    list ended for a reason of its own (covered or at `limit`). `skipcovered` leaves out
    repeated footprints, `within` those that don't intersect it."""
    # Footprints are cut at +-180, so the tolerance can't reach past it.
    check = shape.buffer(tolerance).intersection(WORLD) if tolerance else shape
    covered: shapely.Geometry = shapely.GeometryCollection()
    seen: list[shapely.Geometry] = []
    out: list[Granule] = []
    for g in granules:
        area, covers = footprint(g)
        if area is not None:
            if within is not None and not area.intersects(within):
                continue
            if skipcovered:
                if any(area.equals(s) for s in seen):
                    continue
                seen.append(area)
        out.append(g)
        if len(out) >= limit:
            return out, True
        if stop_when_covered and covers is not None:
            covered = covered.union(covers)
            if check.covered_by(covered):
                return out, True
    return out, False


# endregion until-covered


# region search-parent
def search_cmr(search: GranuleSearch, client: Client, geometry: Geometry, page_size: int = 20) -> Iterable[Granule]:
    """Every granule of a search over `geometry`, in CMR order, a page at a time as they are read."""
    return get_granules(search_params=search, client=client, geometry=geometry, page_size=page_size, limit=sys.maxsize)


def search_parent(query: dict, client: Client | None = None) -> dict:
    """Granules of a search over a parent tile, in CMR order, until the tile is covered."""
    tile = Tile(*query["tile"])
    geometry = Polygon.from_bounds(*WEB_MERCATOR_TMS.bounds(tile))
    search = search_model(query["search"])
    # "full": every granule (exitwhenfull=false requests), not only until the tile is covered
    full = bool(query.get("full"))
    limit = query.get("limit") or SEARCH_LIMIT
    own = client is None
    client = client or Client(base_url=CMR_GRANULE_SEARCH_API, timeout=30)
    try:
        granules, _ = until_covered(
            search_cmr(search, client, geometry, PAGE_SIZE),
            shapely.geometry.shape(geometry.model_dump()),
            query["tolerance"],
            limit,
            skipcovered=False,
            stop_when_covered=not full,
        )
    finally:
        if own:
            client.close()
    complete = len(granules) < limit
    granules = prefer(granules, concept_ids(search.collection_concept_id))
    return {
        "granules": [g.model_dump(mode="json", by_alias=True, exclude={"geometry"}) for g in granules],
        "complete": complete,
    }


lookups.register(KIND, search_parent)


def data_end(search: GranuleSearch) -> float | None:
    """End of the search's time filter (epoch), None if it has none."""
    if not search.temporal:
        return None
    from .timeres import parse_datetime

    parts = [p for p in search.temporal.replace(",", "/").split("/") if p]
    try:
        return parse_datetime(parts[-1]).timestamp()
    except ValueError:
        return dt.datetime.now(dt.UTC).timestamp()


# endregion search-parent


# region select
def select(
    granules: list[Granule],
    shape: shapely.Geometry,
    tolerance: float,
    limit: int,
    skipcovered: bool,
    stop_when_covered: bool = True,
) -> tuple[list[Granule], bool]:
    """The granules titiler-cmr's get_granules would return for `shape`, and
    whether the list ended for a reason of its own (covered or at `limit`).
    `stop_when_covered=False`: every intersecting granule (exitwhenfull=false)."""
    probe = shape.buffer(INTERSECT_SLACK)
    return until_covered(granules, shape, tolerance, limit, skipcovered, stop_when_covered, within=probe)


# endregion select


# region cached-backend
class CachedCMRBackend(CMRBackend):
    """titiler-cmr's CMR mosaic backend, with granule searches per parent tile, cached."""

    def __attrs_post_init__(self):
        super().__attrs_post_init__()
        # "A,B": one search over both collections (every use of self.input, the cache key too)
        self.input = normalize(self.input)

    def get_assets(
        self,
        geometry: Geometry,
        exitwhenfull: bool = True,
        coverage_tolerance: float = 0.0,
        items_limit: int | None = None,
        skipcovered: bool | None = None,
        **kwargs: Any,
    ) -> list[Granule]:
        order = concept_ids(self.input.collection_concept_id)

        def direct() -> list[Granule]:
            found, _ = until_covered(
                search_cmr(self.input, self.client, geometry),
                shape,
                coverage_tolerance,
                items_limit or DEFAULT_LIMIT,
                bool(skipcovered),
                stop_when_covered=exitwhenfull,
            )
            return prefer(found, order)

        shape = shapely.geometry.shape(geometry.model_dump())
        if lookups.store() is None:
            return direct()
        tile = parent_tile(shape.bounds)
        query = {
            "search": self.input.model_dump(mode="json", exclude_none=True),
            "tile": [tile.x, tile.y, tile.z],
            "tolerance": coverage_tolerance,
        }
        if not exitwhenfull:
            # Every granule over the parent tile (window medians and means read them all).
            query["full"] = True
        ttl = lookups.ttl_for(data_end(self.input))
        result = lookups.cached(KIND, query, ttl, lambda: search_parent(query, self.client))
        granules = [Granule.model_validate(g) for g in result["granules"]]
        if not exitwhenfull:
            if not result["complete"]:
                return direct()
            limit = items_limit or DEFAULT_LIMIT
            picked, _ = select(granules, shape, 0.0, limit, bool(skipcovered), stop_when_covered=False)
            return picked
        selected, ended = select(granules, shape, coverage_tolerance, items_limit or DEFAULT_LIMIT, bool(skipcovered))
        if not ended and not result["complete"]:
            return direct()
        return selected


# endregion cached-backend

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
"""

from __future__ import annotations

import datetime as dt
import os
import re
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
def parent_tile(bounds: tuple[float, float, float, float], zoom: int = CACHE_ZOOM) -> Tile:
    """The highest-zoom tile, at most `zoom`, containing lon/lat `bounds`."""
    minx, miny, maxx, maxy = bounds
    eps = 1e-9
    w, e = max(minx, -180.0), min(maxx, 180.0) - eps
    s, n = max(miny, -MAX_LAT) + eps, min(maxy, MAX_LAT)
    for z in range(zoom, 0, -1):
        if (t := WEB_MERCATOR_TMS.tile(w, n, z)) == WEB_MERCATOR_TMS.tile(e, s, z):
            return t
    return Tile(0, 0, 0)


# endregion parent-tile


# region search-parent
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
        granules = list(
            get_granules(
                search_params=search,
                client=client,
                geometry=geometry,
                page_size=PAGE_SIZE,
                limit=limit,
                exitwhenfull=not full,
                coverage_tolerance=query["tolerance"],
            )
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
    check = shape.buffer(tolerance) if tolerance else shape
    covered: shapely.Geometry = shapely.GeometryCollection()
    seen: list[shapely.Geometry] = []
    out = []
    for g in granules:
        gs = shapely.geometry.shape(g.geometry) if g.geometry else None
        if gs is not None and not gs.intersects(probe):
            continue
        if skipcovered and gs is not None:
            if any(gs.equals(s) for s in seen):
                continue
            seen.append(gs)
        out.append(g)
        if len(out) >= limit:
            return out, True
        if stop_when_covered and gs is not None:
            covered = covered.union(gs)
            if check.covered_by(covered):
                return out, True
    return out, False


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
            found = super(CachedCMRBackend, self).get_assets(
                geometry, exitwhenfull, coverage_tolerance, items_limit, skipcovered, **kwargs
            )
            return prefer(found, order)

        if lookups.store() is None:
            return direct()
        shape = shapely.geometry.shape(geometry.model_dump())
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

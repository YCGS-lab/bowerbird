"""Granule searches over several collections (NISAR GCOV V1, then provisional), and the
lookup cache for requests that read every granule (exitwhenfull=false)."""

import httpx2
import pytest
import shapely
from geojson_pydantic.geometries import Polygon
from httpx2 import Client
from morecantile import Tile
from rio_tiler.constants import WEB_MERCATOR_TMS
from titiler.cmr.models import Granule, GranuleSearch
from titiler.cmr.query import _build_granule_params

from ycgs_titiler import granules, lookups, prefill

V1, PROV = "C3622241360-ASF", "C2854338529-ASF"
BOTH = f"{V1},{PROV}"
DAY = "2026-10-20T00:00:01Z/2026-10-20T23:59:59Z"


@pytest.fixture
def store():
    s = lookups.MemoryStore()
    lookups.set_store(s)
    yield s
    lookups.reset()


def nisar(
    collection: str, track: str, start: str, counter: str = "001", box=(-74.0, 40.5, -72.0, 42.5), pol="DHDH"
) -> Granule:
    ur = f"NISAR_L2_PR_GCOV_033_{track}_D_058_4005_{pol}_A_{start}_{start[:9]}235959_P05023_N_F_J_{counter}"
    west, south, east, north = box
    rect = {
        "WestBoundingCoordinate": west,
        "EastBoundingCoordinate": east,
        "SouthBoundingCoordinate": south,
        "NorthBoundingCoordinate": north,
    }
    return Granule.model_validate(
        {
            "meta": {
                "concept-id": f"G-{collection}-{track}-{counter}",
                "native-id": ur,
                "collection-concept-id": collection,
            },
            "umm": {"SpatialExtent": {"HorizontalSpatialDomain": {"Geometry": {"BoundingRectangles": [rect]}}}},
        }
    )


def tile_geom(x=1210, y=1534, z=12):
    return Polygon.from_bounds(*WEB_MERCATOR_TMS.bounds(Tile(x, y, z)))


# region search-model
def test_concept_ids_and_normalize():
    assert granules.concept_ids(BOTH) == [V1, PROV]
    assert granules.concept_ids(" C1 ") == ["C1"]
    assert granules.concept_ids(None) == []
    one = GranuleSearch(collection_concept_id="C1", temporal=DAY)
    assert granules.normalize(one) is one
    both = granules.normalize(GranuleSearch(collection_concept_id=BOTH, temporal=DAY, sort_key=["-start_date"]))
    assert isinstance(both, granules.MultiGranuleSearch)
    assert both.collection_concept_id == [V1, PROV]
    assert both.temporal == DAY and both.sort_key == ["-start_date"]
    # the lookup query's JSON form reads back as the same search
    again = granules.search_model(both.model_dump(mode="json", exclude_none=True))
    assert again == both


def test_several_collections_are_one_cmr_search_with_a_repeated_key():
    search = granules.normalize(GranuleSearch(collection_concept_id=BOTH))
    params = _build_granule_params(search, None, 50)
    request = Client(base_url="https://cmr.example").build_request("GET", "granules.umm_json", params=params)
    assert request.url.params.get_list("collection_concept_id") == [V1, PROV]


# endregion search-model


# region prefer
def test_prefer_keeps_the_preferred_collection_and_the_latest_reprocessing():
    gs = [
        nisar(PROV, "123", "20261020T174024"),  # same acquisition as the V1 one below
        nisar(V1, "114", "20261020T022632", "001"),
        nisar(V1, "114", "20261020T022632", "002"),  # a reprocessing of the one above
        nisar(V1, "123", "20261020T174024"),
        nisar(PROV, "085", "20261018T020956"),  # provisional only
    ]
    out = granules.prefer(gs, [V1, PROV])
    assert [(g.collection_concept_id, g.granule_ur.split("_")[5], g.granule_ur[-3:]) for g in out] == [
        (V1, "123", "001"),  # at the acquisition's first position
        (V1, "114", "002"),
        (PROV, "085", "001"),
    ]


def test_prefer_leaves_other_products_alone():
    other = [
        Granule.model_validate(
            {"meta": {"concept-id": f"G{i}", "native-id": "HLS.L30.same", "collection-concept-id": "C1"}, "umm": {}}
        )
        for i in range(2)
    ]
    assert granules.prefer(other, ["C1"]) == other


# endregion prefer


# region cached-multi
def test_cached_backend_searches_both_collections_once_and_prefers_v1(store, monkeypatch):
    searches = []

    def fake_get_granules(search_params, client, geometry=None, **kw):
        searches.append(search_params.collection_concept_id)
        yield nisar(PROV, "123", "20261020T174024")
        yield nisar(V1, "123", "20261020T174024")

    monkeypatch.setattr(granules, "get_granules", fake_get_granules)
    backend = granules.CachedCMRBackend(
        GranuleSearch(collection_concept_id=BOTH, temporal=DAY), client=None, reader=None
    )
    for x in (1210, 1211):
        assert [g.collection_concept_id for g in backend.get_assets(tile_geom(x))] == [V1]
    # one CMR search (both collections in it), then the lookup cache
    assert searches == [[V1, PROV]]
    (item,) = store.items.values()
    assert f'"collection_concept_id":["{V1}","{PROV}"]' in item["query"]


def test_requests_for_every_granule_are_cached_too(store, monkeypatch):
    searches = []
    # Each covers the whole parent tile: a covered search would stop after the first.
    wide = (-75.0, 40.0, -72.0, 43.0)
    gs = [
        nisar(V1, "123", "20261020T174024", box=wide),
        nisar(V1, "114", "20261019T022632", box=wide),
        nisar(PROV, "085", "20261018T020956", box=wide),
    ]

    def fake_get_granules(search_params, client, geometry=None, **kw):
        searches.append(0)
        for g in gs:
            searches[-1] += 1  # granules read by this search
            yield g

    monkeypatch.setattr(granules, "get_granules", fake_get_granules)
    backend = granules.CachedCMRBackend(
        GranuleSearch(collection_concept_id=BOTH, temporal="2026-10-01T00:00:00Z/2026-10-31T23:59:59Z"),
        client=None,
        reader=None,
    )
    for x in (1210, 1211):
        out = backend.get_assets(tile_geom(x), exitwhenfull=False)
        assert len(out) == 3
    assert searches == [3]  # one full search over the parent tile, then the cache
    # requests that stop when covered are another entry (they read the first granule only)
    assert len(backend.get_assets(tile_geom(1210))) == 1
    assert searches == [3, 1]


def test_prefill_keys_match_the_backends(store, monkeypatch):
    """`just prefill-lookups` must write the entries tile requests read."""
    monkeypatch.setattr(granules, "get_granules", lambda *a, **k: iter([nisar(V1, "123", "20261020T174024")]))
    params = [("collection_concept_id", BOTH), ("temporal", DAY), ("sort_key", "-start_date")]
    search = prefill.granule_search(params)
    backend = granules.CachedCMRBackend(
        GranuleSearch(collection_concept_id=BOTH, temporal=DAY, sort_key=["-start_date"]), client=None, reader=None
    )
    assert search.model_dump(mode="json", exclude_none=True) == backend.input.model_dump(mode="json", exclude_none=True)


# endregion cached-multi


# region footprints
# Footprints of VNP21A1D tiles on 2026-11-02, as CMR has them: h00v08 crosses the
# antimeridian and, read as a lon/lat polygon, itself; h02v06 only looks valid.
H00V08 = [(-180.0, -0.0068), (-169.9917, 0.0), (-169.9201, 9.9909), (179.9285, 9.999), (-180.0, -0.0068)]
H00V09 = [(179.9285, -9.999), (-169.9201, -9.9909), (-169.9917, 0.0), (-180.0, 0.0068), (179.9285, -9.999)]
H02V06 = [(-179.0873, 19.3486), (-159.6287, 19.9504), (-159.1519, 30.586), (179.6604, 29.9627), (-179.0873, 19.3486)]
H17V00 = [(-58.2079, 78.5532), (-3.0099, 78.9234), (91.4468, 84.484), (-145.4034, 83.7812), (-58.2079, 78.5532)]


def umm(name: str, geometry: dict) -> dict:
    return {
        "meta": {"concept-id": name, "native-id": name, "collection-concept-id": "C1"},
        "umm": {"SpatialExtent": {"HorizontalSpatialDomain": {"Geometry": geometry}}},
    }


def polygon(name: str, points: list[tuple[float, float]]) -> dict:
    pts = [{"Longitude": lon, "Latitude": lat} for lon, lat in points]
    return umm(name, {"GPolygons": [{"Boundary": {"Points": pts}}]})


def rectangle(name: str, west: float, south: float, east: float, north: float) -> dict:
    sides = {"West": west, "South": south, "East": east, "North": north}
    return umm(name, {"BoundingRectangles": [{f"{k}BoundingCoordinate": v for k, v in sides.items()}]})


def footprint(item: dict):
    return granules.footprint(Granule.model_validate(item))


def cmr(*items: dict) -> Client:
    """A CMR answering every search with `items`."""
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json={"hits": len(items), "items": items}))
    return Client(base_url="https://cmr.example", transport=transport)


@pytest.mark.parametrize("ring", [H00V08, H00V09, H02V06])
def test_footprints_crossing_the_antimeridian_stay_near_it(ring):
    area, covers = footprint(polygon("g", ring))
    assert area.is_valid and covers.equals(area)
    assert area.bounds[0] == -180 and area.bounds[2] == 180
    assert not area.intersects(shapely.box(-150, -10, 170, 31))  # the rest of the world
    assert area.area < 250  # ~10 x 10 deg, ~20 x 10 deg
    _, south, _, north = area.bounds
    assert area.contains(shapely.Point(-175, (south + north) / 2))


def test_other_footprints():
    plain = [(-74.0, 40.0), (-72.0, 40.0), (-72.0, 42.0), (-74.0, 42.0)]  # not closed
    assert footprint(polygon("g", plain))[1].equals(shapely.box(-74, 40, -72, 42))
    # rectangles say which way they go: the whole globe, and one across the antimeridian
    assert footprint(rectangle("g", -180, -90, 180, 90))[1].equals(granules.WORLD)
    expected = shapely.union(shapely.box(170, 0, 180, 10), shapely.box(-180, 0, -170, 10))
    assert footprint(rectangle("g", 170, 0, -170, 10))[1].equals(expected)
    assert footprint(umm("g", {})) == (None, None)


def test_approximate_footprints_never_count_as_covered():
    # around the pole
    area, covers = footprint(polygon("g", H17V00))
    assert area.is_valid and area.contains(shapely.Point(-60, 85)) and covers is None
    # crossing itself, away from the antimeridian
    area, covers = footprint(polygon("g", [(0, 0), (10, 10), (10, 0), (0, 10), (0, 0)]))
    assert area.is_valid and area.intersects(shapely.box(1, 4, 2, 6)) and covers is None


@pytest.mark.parametrize("cached", [True, False])
def test_invalid_footprints_neither_fail_a_search_nor_end_it_early(cached, monkeypatch):
    """/xyz/viirs-lst/6/4/28: a GEOSException, as its parent tile has footprints like h00v08's."""
    lookups.set_store(lookups.MemoryStore() if cached else None)
    try:
        client = cmr(
            polygon("h00v08", H00V08),
            polygon("h00v09", H00V09),
            polygon("h02v06", H02V06),
            rectangle("data", -160, 0, -100, 45),
            rectangle("later", -180, 0, -90, 45),
        )
        backend = granules.CachedCMRBackend(GranuleSearch(collection_concept_id="C1"), client=client, reader=None)
        # lon -132 to -129, lat 5.6 to 8.4: h00v08 repaired as a lon/lat polygon would cover it
        found = [g.id for g in backend.get_assets(tile_geom(17, 61, 7))]
        assert "data" in found and "later" not in found
        # h00v08's own tile
        assert "h00v08" in [g.id for g in backend.get_assets(tile_geom(1, 31, 6))]
    finally:
        lookups.reset()


# endregion footprints

"""Granule searches over several collections (NISAR GCOV V1, then provisional), and the
lookup cache for requests that read every granule (exitwhenfull=false)."""

import pytest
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

    def fake_get_granules(search_params, client, geometry=None, exitwhenfull=False, **kw):
        searches.append((search_params.collection_concept_id, exitwhenfull))
        yield nisar(PROV, "123", "20261020T174024")
        yield nisar(V1, "123", "20261020T174024")

    monkeypatch.setattr(granules, "get_granules", fake_get_granules)
    backend = granules.CachedCMRBackend(
        GranuleSearch(collection_concept_id=BOTH, temporal=DAY), client=None, reader=None
    )
    for x in (1210, 1211):
        assert [g.collection_concept_id for g in backend.get_assets(tile_geom(x))] == [V1]
    # one CMR search (both collections in it), then the lookup cache
    assert searches == [([V1, PROV], True)]
    (item,) = store.items.values()
    assert f'"collection_concept_id":["{V1}","{PROV}"]' in item["query"]


def test_requests_for_every_granule_are_cached_too(store, monkeypatch):
    searches = []
    # Each covers the whole parent tile: a covered search would stop after the first.
    gs = [
        nisar(V1, "123", "20261020T174024"),
        nisar(V1, "114", "20261019T022632"),
        nisar(PROV, "085", "20261018T020956"),
    ]

    def fake_get_granules(search_params, client, geometry=None, exitwhenfull=False, limit=100, **kw):
        searches.append(exitwhenfull)
        yield from gs

    monkeypatch.setattr(granules, "get_granules", fake_get_granules)
    monkeypatch.setattr("titiler.cmr.backend.get_granules", fake_get_granules)
    backend = granules.CachedCMRBackend(
        GranuleSearch(collection_concept_id=BOTH, temporal="2026-10-01T00:00:00Z/2026-10-31T23:59:59Z"),
        client=None,
        reader=None,
    )
    for x in (1210, 1211):
        out = backend.get_assets(tile_geom(x), exitwhenfull=False)
        assert len(out) == 3
    assert searches == [False]  # one full search over the parent tile, then the cache
    # requests that stop when covered are another entry (they read the first granule only)
    assert len(backend.get_assets(tile_geom(1210))) == 1
    assert searches == [False, True]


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

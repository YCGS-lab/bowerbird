"""Hybrid dispatcher (back-end 4): tiles from pre-generated PMTiles when there are any, else rendered.

The region's PMTiles bucket has an index.json (pmtiles_build index):
product -> archives, each with its time step (`datetime`, the Period key),
bounds and zoom range. For a tile request whose product and time step have
an archive that covers the tile, the tile is read from the archive in S3
with byte ranges (header and root directory cached per archive, leaf
directories in an LRU); anything else falls through to the dispatcher's
providers. A tile missing from an archive (outside the sample, or empty)
also falls through.

Archives are cached by key and size, and keys are never reused: each build
uploads under its own prefix (scripts/pmtiles/submit.py --build) and the
index moves to it at once. A warm Lambda that read an archive's directories
would otherwise read the bytes of a rebuilt archive at the old offsets.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import OrderedDict

import obstore
from obstore.store import S3Store
from pmtiles.tile import TileType, deserialize_directory, deserialize_header, find_tile, zxy_to_tileid

from . import products as P

logger = logging.getLogger(__name__)
INDEX_TTL_S = 60
CTYPES = {TileType.WEBP: "image/webp", TileType.PNG: "image/png", TileType.JPEG: "image/jpeg"}


class Archive:
    def __init__(self, store: S3Store, key: str):
        self.store, self.key = store, key
        self.header: dict | None = None
        self.root: list | None = None
        self.leaves: OrderedDict[tuple[int, int], list] = OrderedDict()
        self.lock = asyncio.Lock()

    async def _range(self, start: int, length: int) -> bytes:
        return bytes(await obstore.get_range_async(self.store, self.key, start=start, length=length))

    async def _open(self) -> None:
        async with self.lock:
            if self.header is not None:
                return
            head = await self._range(0, 16384)
            h = deserialize_header(head[:127])
            root = head[h["root_offset"]:h["root_offset"] + h["root_length"]]
            if len(root) < h["root_length"]:
                root = await self._range(h["root_offset"], h["root_length"])
            self.root, self.header = deserialize_directory(root), h

    async def _leaf(self, offset: int, length: int) -> list:
        k = (offset, length)
        if k in self.leaves:
            self.leaves.move_to_end(k)
            return self.leaves[k]
        d = deserialize_directory(await self._range(self.header["leaf_directory_offset"] + offset, length))
        self.leaves[k] = d
        if len(self.leaves) > 64:
            self.leaves.popitem(last=False)
        return d

    async def tile(self, z: int, x: int, y: int) -> bytes | None:
        await self._open()
        tid = zxy_to_tileid(z, x, y)
        d = self.root
        for _ in range(4):  # root + at most 3 levels of leaves
            e = find_tile(d, tid)
            if e is None:
                return None
            if e.run_length > 0:
                return await self._range(self.header["tile_data_offset"] + e.offset, e.length)
            d = await self._leaf(e.offset, e.length)
        return None

    @property
    def content_type(self) -> str:
        return CTYPES.get(self.header["tile_type"], "application/octet-stream")


class PMTilesSource:
    def __init__(self, index_url: str, store=None):
        bucket, _, self.index_key = index_url.removeprefix("s3://").partition("/")
        self.store = store if store is not None else S3Store(bucket)
        self.index: dict = {}
        self.loaded = -math.inf  # not 0: time.monotonic() is under INDEX_TTL_S on a machine that just started
        self.archives: dict[tuple[str, int | None], Archive] = {}
        self.lock = asyncio.Lock()

    async def _index(self) -> dict:
        if time.monotonic() - self.loaded > INDEX_TTL_S:
            async with self.lock:
                if time.monotonic() - self.loaded > INDEX_TTL_S:
                    import json

                    try:
                        raw = await obstore.get_async(self.store, self.index_key)
                        self.index = json.loads(bytes(await raw.bytes_async()))
                        live = {(e["key"], e.get("bytes")) for es in self.index.get("products", {}).values()
                                for e in es}
                        self.archives = {k: v for k, v in self.archives.items() if k in live}
                    except Exception:
                        logger.warning("PMTiles index unavailable", exc_info=True)
                        self.index = self.index or {}
                    self.loaded = time.monotonic()
        return self.index

    async def tile(self, pid: str, z: int, x: int, y: int, query: dict[str, str]) -> tuple[bytes, str] | None:
        try:
            p = P.get(pid)
            per = P.period(p, query.get("datetime"))
        except P.ProductError:
            return None  # the dispatcher reports it
        key = per.key if per else None
        entries = (await self._index()).get("products", {}).get(pid, [])
        lon0, lat0 = _tile_lonlat(x, y + 1, z)
        lon1, lat1 = _tile_lonlat(x + 1, y, z)
        for e in entries:
            if e.get("datetime") != key or not (e["min_zoom"] <= z <= e["max_zoom"]):
                continue
            w, s, east, n = e["bounds"]
            if lon1 <= w or lon0 >= east or lat1 <= s or lat0 >= n:
                continue
            ck = (e["key"], e.get("bytes"))
            a = self.archives.get(ck)
            if a is None:
                a = self.archives[ck] = Archive(self.store, e["key"])
            try:
                data = await a.tile(z, x, y)
            except Exception:
                logger.warning("PMTiles read failed: %s", e["key"], exc_info=True)
                return None
            if data is not None:
                return data, a.content_type
        return None


def _tile_lonlat(x: int, y: int, z: int) -> tuple[float, float]:
    n = 2**z
    return x / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))

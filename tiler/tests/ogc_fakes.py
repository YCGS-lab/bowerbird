"""Stand-ins for everything that renders OGC tiles and maps, whose colors say where each pixel is.

`color_at` codes a position to about 0.0004 degrees (it repeats every 1.4 degrees), so a test can tell
where a pixel of a map came from: `misplaced` gives the error in degrees, whatever the CRS, provider,
stitching or format in between."""

from __future__ import annotations

import base64
import io
import json
import math
from urllib.parse import parse_qs, urlparse

import httpx
import numpy as np
from PIL import Image

R = 20037508.342789244
STEP = 360 / 2**20


def lat_of(y):
    return np.degrees(np.arctan(np.sinh(np.asarray(y) / R * math.pi)))


def color_at(lon, lat) -> np.ndarray:
    a = np.floor((np.asarray(lon) + 180) / STEP).astype(int) & 4095
    b = np.floor((np.asarray(lat) + 180) / STEP).astype(int) & 4095
    return np.stack([a >> 4, b >> 4, (a & 15) << 4 | b & 15, np.full_like(a, 255)], axis=-1).astype("uint8")


def centers(bbox, width: int, height: int, epsg: int):
    """Longitude and latitude of each pixel's center (bbox x first)."""
    w, s, e, n = bbox
    x = w + (np.arange(width) + 0.5) * (e - w) / width
    y = n - (np.arange(height) + 0.5) * (n - s) / height
    if epsg == 3857:
        x, y = x / R * 180, lat_of(y)
    return np.meshgrid(x, y)


def picture(bbox, width: int, height: int, epsg: int, gap=None) -> Image.Image:
    """The fake map; transparent where `gap(lon, lat)`."""
    lon, lat = centers(bbox, width, height, epsg)
    px = color_at(lon, lat)
    if gap is not None:
        px[gap(lon, lat)] = 0
    return Image.fromarray(px, "RGBA")


def misplaced(im: Image.Image, bbox, epsg: int) -> float:
    """The largest distance (degrees) between where a pixel should be and where its color says it is."""
    px = np.asarray(im.convert("RGBA")).astype(int)
    lon, lat = centers(bbox, im.width, im.height, epsg)
    seen = px[..., 3] > 0
    assert seen.any()
    a, b = px[..., 0] << 4 | px[..., 2] >> 4, px[..., 1] << 4 | px[..., 2] & 15
    worst = 0.0
    for code, deg in ((a, lon), (b, lat)):
        d = (code - (deg + 180) / STEP + 2048) % 4096 - 2048
        worst = max(worst, float(np.abs(d[seen]).max()) * STEP)
    return worst


def encoded(im: Image.Image, fmt: str) -> tuple[bytes, str]:
    buf = io.BytesIO()
    if fmt == "jpgpng":
        fmt = "png" if np.asarray(im)[..., 3].min() < 255 else "jpg"
    if fmt == "jpg":
        im.convert("RGB").save(buf, "JPEG", quality=95)
        return buf.getvalue(), "image/jpeg"
    if fmt == "webp":
        im.save(buf, "WEBP", lossless=True)
        return buf.getvalue(), "image/webp"
    im.save(buf, "PNG")
    return buf.getvalue(), "image/png"


class Outside:
    """Esri, GIBS, Planetary Computer and our own CloudFront. `log`: requested URLs. `fail(url)`: a
    response to give instead, or None."""

    def __init__(self):
        self.log: list[str] = []
        self.gap = None
        self.fail = lambda url: None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.log.append(url)
        if (r := self.fail(url)) is not None:
            return r
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.endswith("/exportImage"):
            w, h = map(int, q["size"].split(","))
            assert q["bboxSR"] == q["imageSR"]
            im = picture([float(v) for v in q["bbox"].split(",")], w, h, int(q["imageSR"]), self.gap)
            body, ctype = encoded(im, {"png32": "png"}.get(q["format"], q["format"]))
        elif "wms.cgi" in u.path:
            assert q["CRS"] == "EPSG:3857"
            im = picture([float(v) for v in q["BBOX"].split(",")], int(q["WIDTH"]), int(q["HEIGHT"]), 3857, self.gap)
            body, ctype = encoded(im, "png")
        elif "/tiles/WebMercatorQuad/" in u.path or "/xyz/" in u.path:
            z, x, y = u.path.split("@")[0].split("/")[-3:]
            body, ctype = encoded(self.tile(int(z), int(x), int(y)), u.path.rsplit(".", 1)[1] if "@" in u.path else "webp")
        else:
            return httpx.Response(404, text=url)
        return httpx.Response(200, content=body, headers={"content-type": ctype})

    def tile(self, z: int, x: int, y: int) -> Image.Image:
        span = 2 * R / 2**z
        return picture((-R + x * span, R - (y + 1) * span, -R + (x + 1) * span, R - y * span), 512, 512, 3857, self.gap)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self), follow_redirects=True)


class TilerLambda:
    """The tiler function, as the router invokes it: bbox and tile paths of any preset."""

    def __init__(self):
        self.events: list[dict] = []
        self.gap = None
        self.status = 200

    def invoke(self, FunctionName, Payload):
        ev = json.loads(Payload)
        self.events.append(ev)
        path, q = ev["rawPath"], {k: v[0] for k, v in parse_qs(ev["rawQueryString"]).items()}
        if self.status != 200:
            out = {"statusCode": self.status, "headers": {"content-type": "application/json"},
                   "body": json.dumps({"detail": "no granules"}) if self.status != 204 else ""}
            return {"Payload": io.BytesIO(json.dumps(out).encode())}
        stem, fmt = path.rsplit(".", 1)
        if "/bbox/" in path:
            box, size = stem.split("/bbox/")[1].split("/")
            w, h = map(int, size.split("x"))
            assert q["coord_crs"] == q["dst_crs"]
            im = picture([float(v) for v in box.split(",")], w, h, int(q["dst_crs"].split(":")[1]), self.gap)
        else:
            im = Outside.tile(self, *map(int, stem.split("/")[-3:]))
        body, ctype = encoded(im, fmt)
        out = {"statusCode": 200, "isBase64Encoded": True, "body": base64.b64encode(body).decode(),
               "headers": {"content-type": ctype, "x-ycgs-datetime": "2026-07-17", "cache-control": "public, max-age=60"}}
        return {"Payload": io.BytesIO(json.dumps(out).encode())}

"""ogc/imaging.py: the images the dispatcher writes, read back with GDAL (rasterio) and Pillow."""

import io
import subprocess
import sys

import numpy as np
import pytest
from PIL import Image
from rasterio.enums import ColorInterp
from rasterio.io import MemoryFile

from ycgs_titiler.ogc import imaging as I

LONLAT = I.Geo(4326, (-72.95, 41.29, -72.90, 41.33))
MERC = I.Geo(3857, (-8120756.853, 5055211.16, -8115190.879, 5061139.119))


def picture(w=700, h=530) -> Image.Image:
    """Different in every band and pixel, with partial transparency."""
    y, x = np.mgrid[0:h, 0:w]
    a = np.stack([x % 256, y % 256, (x + y) % 256, 255 - (x // 8) % 128], -1).astype("uint8")
    return Image.fromarray(a, "RGBA")


def pixels(im):
    return np.asarray(im)


@pytest.mark.parametrize("geo", [LONLAT, MERC])
def test_geotiff_is_georeferenced_and_plain(geo):
    im = picture()
    data = I.encode(im, "tif", geo)
    with MemoryFile(data) as m, m.open() as d:
        assert d.crs.to_epsg() == geo.epsg
        assert tuple(d.bounds) == pytest.approx(geo.bbox)
        assert d.dtypes == ("uint8",) * 4
        assert d.colorinterp == (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)
        assert d.compression.value.lower() == "deflate" and d.interleaving.value.lower() == "pixel"
        assert d.overviews(1) == [] and not d.profile["tiled"]
        assert np.array_equal(np.moveaxis(d.read(), 0, 2), pixels(im))
    plain = Image.open(io.BytesIO(data))  # as an image viewer opens it
    assert plain.mode == "RGBA" and plain.n_frames == 1 and np.array_equal(pixels(plain), pixels(im))


@pytest.mark.parametrize("options,overviews,block", [
    (I.TiffOptions(cog=True), [2], (512, 512)),
    (I.TiffOptions(cog=True, tile=(256, 256)), [2, 4], (256, 256)),
    (I.TiffOptions(cog=True, overview_count=1, tile=(128, 128)), [2], (128, 128)),
    (I.TiffOptions(tile=(256, 128)), [], (128, 256)),
    (I.TiffOptions(tile=(256, 256), overview_count=3), [2, 4, 8], (256, 256)),
])
def test_tiles_and_overviews(options, overviews, block):
    im = picture()
    with MemoryFile(I.encode(im, "tif", LONLAT, options)) as m, m.open() as d:
        assert d.overviews(1) == overviews and d.block_shapes[0] == block
        assert np.array_equal(np.moveaxis(d.read(), 0, 2), pixels(im))


@pytest.mark.parametrize("compression", ["deflate", "none"])
@pytest.mark.parametrize("predictor", ["horizontal", "none"])
@pytest.mark.parametrize("interleave", ["pixel", "band"])
@pytest.mark.parametrize("cog", [False, True])
def test_every_layout_keeps_the_pixels(compression, predictor, interleave, cog):
    im = picture(300, 200)
    o = I.TiffOptions(cog=cog, compression=compression, predictor=predictor, interleave=interleave)
    with MemoryFile(I.encode(im, "tif", MERC, o)) as m, m.open() as d:
        assert np.array_equal(np.moveaxis(d.read(), 0, 2), pixels(im))
        assert d.interleaving.value.lower() == interleave


def test_a_small_cog_still_has_an_overview():
    assert I.overview_sizes(200, 100, I.TiffOptions(cog=True)) == [(100, 50)]
    assert I.overview_sizes(2048, 2048, I.TiffOptions(cog=True)) == [(1024, 1024), (512, 512)]
    assert I.overview_sizes(2048, 2048, I.TiffOptions()) == []


@pytest.mark.parametrize("fmt", ["png", "webp", "jpg", "tif", "cog"])
def test_formats_are_what_they_say(fmt):
    im = picture()
    data = I.encode(im, fmt, LONLAT)
    assert I.sniff(data) == ("tif" if fmt == "cog" else fmt) and I.size(data) == im.size
    if fmt in ("png", "tif", "cog"):
        assert np.array_equal(pixels(I.decode(data)), pixels(im))


def test_jpeg_shows_the_background():
    data = I.encode(I.blank(16, 16), "jpg", background=(200, 10, 10))
    assert np.abs(pixels(I.decode(data))[8, 8].astype(int) - [200, 10, 10, 255]).max() <= 3


def test_resample_same_grid_is_the_same_image():
    im, box = picture(64, 48), (0, 0, 64, 48)
    assert np.array_equal(pixels(I.resample(im, box, box, 64, 48)), pixels(im))
    part = I.resample(im, box, (10, 8, 30, 28), 20, 20)
    assert np.array_equal(pixels(part), pixels(im)[20:40, 10:30])


def test_resample_outside_is_transparent():
    out = pixels(I.resample(I.blank(10, 10, (9, 9, 9, 255)), (0, 0, 10, 10), (-10, -10, 20, 20), 30, 30))
    assert (out[10:20, 10:20, 3] == 255).all() and out[..., 3].sum() == 100 * 255


def test_mercator_rows_land_on_their_latitude():
    """A Web Mercator image whose color is its row, on a latitude grid over 40 degrees."""
    h, lat0, lat1 = 256, 20.0, 60.0
    y0, y1 = I.mercator_y(lat0), I.mercator_y(lat1)
    im = Image.fromarray(np.dstack([np.repeat(np.arange(h, dtype="uint8")[:, None], 4, 1)] * 3 + [np.full((h, 4), 255, "uint8")]))
    out = pixels(I.resample(im, (0, y0, 4, y1), (0, lat0, 4, lat1), 4, h, I.mercator_y))
    for j in (0, 60, 128, 200, 255):
        lat = lat1 - (j + 0.5) * (lat1 - lat0) / h
        assert out[j, 0, 0] == int((y1 - I.mercator_y(lat)) / (y1 - y0) * h)


def test_unreadable_bytes():
    with pytest.raises(I.ImageError):
        I.decode(b"<html>502</html>")
    assert I.sniff(b"<html>") is None


def test_cog_passes_gdals_validator(tmp_path):
    """GDAL's own check (osgeo_utils), with whichever Python has GDAL's bindings."""
    import shutil

    for exe in filter(None, (sys.executable, shutil.which("python3"), "/opt/homebrew/bin/python3")):
        if subprocess.run([exe, "-c", "import osgeo_utils.samples.validate_cloud_optimized_geotiff"],
                          check=False,
                          capture_output=True).returncode == 0:
            break
    else:
        pytest.skip("no Python with GDAL's bindings (osgeo)")
    for name, im in {"small": picture(200, 100), "large": picture(1500, 1100)}.items():
        f = tmp_path / f"{name}.tif"
        f.write_bytes(I.encode(im, "cog", LONLAT))
        r = subprocess.run([exe, "-m", "osgeo_utils.samples.validate_cloud_optimized_geotiff", str(f)],
                           check=False,
                           capture_output=True, text=True)
        assert r.returncode == 0 and "is a valid cloud optimized GeoTIFF" in r.stdout, r.stdout + r.stderr

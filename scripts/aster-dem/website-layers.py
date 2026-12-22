# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "rasterio", "pyproj", "matplotlib", "pillow", "requests"]
# ///
"""Website layers for ASTER GDEM v3 (ASTGTM.003, 1 arc-second, ~30 m, global):
tiles of the API's aster-elevation and aster-hillshade collections, rendered
by this repository's tiler (preset `aster-gdem`, titiler-cmr over the 1 x 1
degree COGs at LP DAAC, in AWS us-west-2 next to the data).

The elevation colorbar is the one the API renders with (terrain over
-500 to 1500 m: sea level a quarter of the way up the ramp, where the
greens start; mountains reach the browns and whites), so the website's color editor can restyle it. The pre-built
Greater New Haven COG (create-cog.py) is "aster-dem-prebuilt".

Products: elevation, hillshade (ids as before the single API, so old links work).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from matplotlib.colors import Normalize

from common import web
from visualize import DATASET, SOURCE

NATIVE_M = 30.0
NATIVE = "1 arc-second (~30 m); ASTER stereo, 2000-2013"


def main():
    sources = {"dem": web.tiler_source("aster-gdem", ["elevation"], native_m=NATIVE_M, time_param=None)}
    products = {
        "elevation": web.product(
            title="ASTER GDEM v3 elevation",
            native=NATIVE,
            source=SOURCE,
            # As datasets.yaml aster-gdem `elevation`: rescale -500,1500, colormap terrain
            layers=[web.layer("dem", web.colormap("terrain", Normalize(-500, 1500), "Elevation (m)", band="elevation", extend="both"))],
        ),
        "hillshade": web.product(
            title="ASTER GDEM v3 hillshade",
            native=NATIVE,
            source=SOURCE,
            landmark_color="yellow",
            layers=[web.layer("dem", web.colormap("gray", Normalize(0, 1), band="elevation", hillshade=True))],
        ),
    }
    web.write_spec(DATASET, sources, products, dict(min_zoom=8))


if __name__ == "__main__":
    main()

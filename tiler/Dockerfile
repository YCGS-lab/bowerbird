# syntax=docker/dockerfile:1
# Lambda container image (arm64, Python 3.14 managed base image), and the same
# app as a zip package for the managed runtime (the default deployment):
#   docker buildx build --platform linux/arm64 -t ycgs-titiler .
#   docker buildx build --platform linux/arm64 --target zip --output type=local,dest=DIR .
# The same app as a batch image (PMTiles builds on AWS Batch):
#   docker buildx build --platform linux/arm64 --target batch -t ycgs-tiler-batch .

ARG PYTHON_VERSION=3.14

# region builder
# ---------------------------------------------------------------------------
# Builder: resolve the locked dependencies (titiler-cmr is a git dependency).
FROM public.ecr.aws/lambda/python:${PYTHON_VERSION} AS builder
RUN dnf install -y git findutils expat && dnf clean all
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project --no-hashes --output-file requirements.txt \
 && uv pip install --no-cache --compile-bytecode --target /asset -r requirements.txt
# Trim what Lambda never needs (tests, type stubs); keep .pyc for faster init.
RUN find /asset -type d \( -name tests -o -name test \) -prune -exec rm -rf {} + \
 && find /asset -name '*.pyi' -delete
# endregion builder

# region zip
# ---------------------------------------------------------------------------
# Zip package for Lambda's managed Python runtime (no container image to load
# lazily: predictable cold starts without SnapStart), unpacked as it is: under
# Lambda's 250 MB limit (package/slim.py fails the build otherwise).
#   `--target zip --output type=local,dest=DIR` -> DIR/tiler.zip, DIR/router.zip
# - numpy built without BLAS/LAPACK: the wheel bundles OpenBLAS (~25 MB), and the
#   tiler does no linear algebra;
# - bytecode only, boto3 from the runtime, shared objects stripped, one copy of
#   the PROJ data, and what the tiler never loads left out (package/trim.txt);
# - byte-identical across builds.
# Measurements and alternatives: docs/tiler/package-size-evaluation.md.
# router.zip is the OGC API's front (ycgs_titiler.router_handler): metadata,
# outside providers, PMTiles and image formats (Pillow), without GDAL, xarray or
# numpy; it invokes the
# tiler function for what it renders (docs/tiler/single-api.md).
FROM builder AS zipbuild
RUN dnf install -y gcc gcc-c++ binutils && dnf clean all
RUN rm -rf /asset/numpy /asset/numpy.libs /asset/numpy-*.dist-info \
 && uv pip install --no-cache --target /asset --no-deps --no-binary numpy \
      "$(grep '^numpy==' /build/requirements.txt)" \
      -C setup-args=-Dallow-noblas=true -C setup-args=-Dblas=none -C setup-args=-Dlapack=none
COPY package/slim.py package/trim.txt package/trim-router.txt /build/
COPY src/ycgs_titiler /asset/ycgs_titiler
RUN mkdir -p /asset/lib && cp /usr/lib64/libexpat.so.1 /asset/lib/ \
 && python /build/slim.py /asset /tiler.zip --strip --share-proj-data --trim /build/trim.txt
RUN uv pip install --no-cache --target /router \
      "$(grep '^fastapi==' /build/requirements.txt)" "$(grep '^httpx==' /build/requirements.txt)" \
      "$(grep '^mangum==' /build/requirements.txt)" "$(grep '^pyyaml==' /build/requirements.txt)" \
      "$(grep '^anyio==' /build/requirements.txt)" "$(grep '^obstore==' /build/requirements.txt)" \
      "$(grep '^pmtiles==' /build/requirements.txt)" "$(grep '^pillow==' /build/requirements.txt)" \
 && mkdir -p /router/ycgs_titiler/ogc \
 && cp /asset/ycgs_titiler/__init__.pyc /asset/ycgs_titiler/lookups.pyc /asset/ycgs_titiler/edge.pyc \
       /asset/ycgs_titiler/limits.pyc \
       /asset/ycgs_titiler/router_handler.pyc /router/ycgs_titiler/ \
 && cp /asset/ycgs_titiler/ogc/*.pyc /asset/ycgs_titiler/ogc/products.yaml /router/ycgs_titiler/ogc/ \
 && python /build/slim.py /router /router.zip --strip --trim /build/trim-router.txt

# The zip in a clean runtime: every shared object loads, and the handler imports.
FROM public.ecr.aws/lambda/python:${PYTHON_VERSION} AS zipcheck
COPY --from=zipbuild /tiler.zip /tmp/tiler.zip
RUN cd ${LAMBDA_TASK_ROOT} && python -m zipfile -e /tmp/tiler.zip . \
 && LD_LIBRARY_PATH=${LAMBDA_TASK_ROOT}/lib python -c "import ctypes, glob; \
[ctypes.CDLL(p) for p in glob.glob('${LAMBDA_TASK_ROOT}/**/*.so*', recursive=True)]" \
 && YCGS_FEATURES=ogc python -c "from ycgs_titiler.lambda_entry import handler, prune; \
from ycgs_titiler.ogc import router, hybrid; print('zip import OK')"
COPY --from=zipbuild /router.zip /tmp/router.zip
RUN mkdir /tmp/router && cd /tmp/router && python -m zipfile -e /tmp/router.zip . \
 && cd /tmp/router && python -c "from ycgs_titiler.router_handler import handler; print('router import OK')" \
 && python -c "from ycgs_titiler.ogc import imaging as I; im = I.blank(600, 400, (9, 8, 7, 255)); \
geo = I.Geo(4326, (-73, 41, -72, 42)); \
assert all(I.decode(I.encode(im, f, geo)).size == im.size for f in I.MEDIA_TYPES); print('router formats OK')"

FROM scratch AS zip
COPY --from=zipcheck /tmp/tiler.zip /tmp/router.zip /
# endregion zip

# region final
# ---------------------------------------------------------------------------
FROM public.ecr.aws/lambda/python:${PYTHON_VERSION} AS app
COPY --from=builder /asset ${LAMBDA_TASK_ROOT}
# rasterio's wheel links against the system libexpat, which the base image lacks
COPY --from=builder /usr/lib64/libexpat.so.1 /usr/lib64/
COPY src/ycgs_titiler ${LAMBDA_TASK_ROOT}/ycgs_titiler
RUN python -m compileall -q ${LAMBDA_TASK_ROOT}/ycgs_titiler \
 && python -c "from ycgs_titiler.handler import handler; print('import OK')"

# Batch: the PMTiles builder (python -m ycgs_titiler.pmtiles_build ...).
FROM app AS batch
ENV PYTHONPATH=/var/task
ENTRYPOINT ["python3", "-m", "ycgs_titiler.pmtiles_build"]

# Lambda container image (the default target: last stage).
FROM app AS lambda
CMD ["ycgs_titiler.handler.handler"]
# endregion final

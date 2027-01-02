# Build from the repository root:
#
#   docker build -f deploy/Dockerfile --target api     -t constellation-api .
#   docker build -f deploy/Dockerfile --target builder -t constellation-builder .
#   docker build -f deploy/Dockerfile --target one     -t starlightbox .
#
# Use `api` and `builder` to run the services separately. The Compose override in deploy/immich/ uses `one`
# to run both in a single container next to Immich.
#
# Base images are pinned by digest; `docker buildx imagetools inspect <image>` shows the current one.

FROM node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
# The page shows the version of the app, which is written here and nowhere else.
COPY core/src/constellation_core/__init__.py /src/core/src/constellation_core/
RUN npm run build

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS python
# Runtime base for all three targets: Debian's libpq5 lets pure-Python psycopg talk to Postgres without
# psycopg-binary's bundled libraries; the slim base keeps /usr/share/doc/*/copyright for every installed package.
FROM python AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 && rm -rf /var/lib/apt/lists/*
# The final images hold only the finished .venv: no uv, no source tree, no test data.
FROM python AS venv
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1
WORKDIR /app
# uv reads every workspace member, also those it does not install.
COPY pyproject.toml uv.lock ./
COPY core core
COPY builder builder
COPY api api

FROM venv AS api-venv
RUN uv sync --frozen --no-dev --no-editable --package constellation-api

FROM venv AS builder-venv
RUN uv sync --frozen --no-dev --no-editable --package constellation-builder

FROM venv AS one-venv
# hdbscan has a ready-made package for amd64 only. For arm64 uv compiles it, and this image has no compiler.
RUN if [ "$(dpkg --print-architecture)" != amd64 ]; then \
      apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*; fi
RUN uv sync --frozen --no-dev --no-editable --all-packages

FROM runtime AS api
COPY --from=api-venv /app/.venv /app/.venv
COPY --from=web /src/web/dist /app/web
# A new named volume takes its owner from the image, and either container can be the first to mount it.
RUN install -d -o 10001 -g 10001 /data
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 2290
ENTRYPOINT ["constellation-api"]
CMD ["serve"]

# The standalone builder defaults to root for thumbnail mounts that only root can read.
# When fetching thumbnails through Immich's API, run with `--user 10001:10001` and give that user write access
# to /data and NUMBA_CACHE_DIR. Drop all capabilities and keep the root filesystem read-only.
FROM runtime AS builder
COPY --from=builder-venv /app/.venv /app/.venv
RUN install -d -o 10001 -g 10001 /data
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
ENTRYPOINT ["constellation-builder"]
CMD ["build"]

# The licence of the app and those of others. Empty here; a release fills it from the repository with
# `--build-context legal=<a folder that holds licences/>`, because this build sees only what .dockerignore names.
FROM python AS legal
RUN mkdir /licences

# `starlightbox run` serves the web app and starts the builds. It writes persistent data only to /data,
# so it can run as an ordinary user with a read-only root filesystem and no capabilities.
FROM runtime AS one
COPY --from=one-venv /app/.venv /app/.venv
COPY --from=web /src/web/dist /app/web
COPY --from=legal /licences /app/licences
RUN install -d -o 10001 -g 10001 /data
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 10001:10001
EXPOSE 2290
ENTRYPOINT ["starlightbox"]
CMD ["run"]
# Last, so that a new version or commit does not build the layers above again. A label cannot read a file: a release gives
# the version of the code (tools/release.py) and compares the two. An image somebody builds by hand says "unknown".
ARG VERSION=unknown REVISION=unknown SOURCE_URL=
LABEL org.opencontainers.image.title="Starlightbox" \
      org.opencontainers.image.description="A star map of your Immich library" \
      org.opencontainers.image.licenses="AGPL-3.0-only" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.source="$SOURCE_URL"

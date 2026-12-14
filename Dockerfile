# Console image: the FastAPI console (console/api) serving the built front end (console/web), plus the
# project's Python code, so the same image also runs the demo seeder (docker/entrypoint.sh init).
# Built by `docker compose build` (compose.yaml). Base images are pinned by digest (I-11); the tag is
# kept for humans. Nothing from the host enters the image except the build context (.dockerignore).
ARG PYTHON_IMAGE=public.ecr.aws/docker/library/python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df
ARG NODE_IMAGE=node:22-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb

# --- front end -------------------------------------------------------------------------------------
FROM ${NODE_IMAGE} AS web
ARG PNPM_VERSION=10.28.0
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0 CI=1
RUN corepack enable && corepack prepare pnpm@${PNPM_VERSION} --activate
WORKDIR /build/console/web
COPY console/web/package.json console/web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY console/web/ ./
RUN pnpm build

# --- Python dependencies (from uv.lock, no dev group) ------------------------------------------------
FROM ${PYTHON_IMAGE} AS deps
ARG UV_VERSION=0.13.10
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN pip install "uv==${UV_VERSION}"
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

# --- runtime -----------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE}
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SCORELIES_ROOT=/app TZ=UTC
RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app
COPY --from=deps /opt/venv /opt/venv
WORKDIR /app
COPY --chown=app:app . /app
COPY --from=web --chown=app:app /build/console/web/dist /app/console/web/dist
RUN chmod 0755 /app/docker/entrypoint.sh && mkdir -p /app/data && chown app:app /app/data
USER app
EXPOSE 8787
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["console"]

# Kilnkeeper has zero runtime dependencies; the image is the Python
# interpreter plus the package. Base pinned to an exact patch release;
# Dependabot's docker ecosystem proposes updates.
FROM python:3.12.16-slim AS builder
WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir .

FROM python:3.12.16-slim AS runtime
RUN groupadd --gid 10001 kilnkeeper \
    && useradd --uid 10001 --gid 10001 --no-create-home kilnkeeper \
    && mkdir -p /data \
    && chown kilnkeeper:kilnkeeper /data
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    KILNKEEPER_DB=/data/kilnkeeper.db \
    PYTHONDONTWRITEBYTECODE=1
USER kilnkeeper
VOLUME ["/data"]
# Doctor exits 2 on a fresh volume until `init` runs: truthfully
# unhealthy, never auto-creating a database to go green.
HEALTHCHECK --interval=60s --timeout=10s --retries=3 \
    CMD ["kilnkeeper", "healthcheck"]
ENTRYPOINT ["kilnkeeper"]
CMD ["--help"]

# Veinline operations CLI. The database lives on a volume so the
# container itself stays stateless; pass --db /data/veinline.db.
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 veinline \
    && mkdir -p /data && chown veinline:veinline /data
COPY --from=build /app/.venv /app/.venv
USER veinline
VOLUME ["/data"]
# Container health is the same read-only verdict operators run:
# exit 0 ok, 1 degraded (e.g. no backup recorded yet), 2 failed.
# Docker treats any non-zero exit as unhealthy, so a degraded
# database is visible to orchestrators instead of silently serving.
HEALTHCHECK --interval=5m --timeout=30s --start-period=10s --retries=3 \
    CMD ["/app/.venv/bin/veinline", "--db", "/data/veinline.db", "health", "check"]
ENTRYPOINT ["/app/.venv/bin/veinline", "--db", "/data/veinline.db"]
CMD ["--help"]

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
ENTRYPOINT ["/app/.venv/bin/veinline", "--db", "/data/veinline.db"]
CMD ["--help"]

# Veinline operations CLI. The database lives on a volume so the
# container itself stays stateless; pass --db /data/veinline.db.
FROM python:3.12-slim AS build
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 veinline \
    && mkdir -p /data && chown veinline:veinline /data
COPY --from=build /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=build /usr/local/bin/veinline /usr/local/bin/veinline
USER veinline
VOLUME ["/data"]
HEALTHCHECK --interval=5m --timeout=30s --start-period=10s --retries=3 \
    CMD ["veinline", "--db", "/data/veinline.db", "health", "check"]
ENTRYPOINT ["veinline", "--db", "/data/veinline.db"]
CMD ["--help"]

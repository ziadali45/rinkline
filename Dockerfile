# Rinkline CLI image: one process, one SQLite file, no server.
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home rinkline \
    && mkdir -p /data \
    && chown rinkline:rinkline /data
USER rinkline
ENV RINKLINE_DB=/data/rinkline.db
VOLUME ["/data"]
# The health command needs an actor and token from the environment;
# without them it fails closed, which is the correct signal.
HEALTHCHECK --interval=5m --timeout=10s \
    CMD rinkline system health || exit 1
ENTRYPOINT ["rinkline"]

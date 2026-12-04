FROM python:3.12-slim

WORKDIR /app

# Install dependencies first (layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY *.py ./
COPY templates/ templates/
COPY static/ static/
COPY translations/ translations/

# The app runs as the unprivileged user appuser (uid 1000). The entrypoint
# starts as root only to make the /data volume writable for it, then drops
# root before starting the app.
RUN useradd --no-create-home --uid 1000 appuser \
    && mkdir /data && chown appuser /data
COPY --chmod=755 docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
ENTRYPOINT ["docker-entrypoint.sh"]

# config.yaml lives in the /data volume and is edited through the web UI.
ENV CONFIG_PATH=/data/config.yaml \
    ROOT_PATH=/private-charging \
    PORT=4001
EXPOSE 4001

# Traefik routes to the container only once it is healthy, so check often
# right after start (start-interval) and then every minute.
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s --start-interval=2s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}{os.environ[\"ROOT_PATH\"].rstrip(\"/\")}/health')"

# Web UI + built-in scheduler.  One-off CLI run:
#   docker compose run --rm private-costs python importer.py --dry-run
CMD ["python", "web.py"]

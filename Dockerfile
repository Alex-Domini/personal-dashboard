FROM docker.io/library/python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS python-base

FROM python-base AS dependencies
WORKDIR /build
COPY requirements.txt constraints-container.txt ./
RUN python -m venv --without-pip /opt/venv \
    && python -m pip --python /opt/venv install --no-cache-dir --only-binary=:all: -r requirements.txt -c constraints-container.txt \
    && python -m pip --python /opt/venv check

FROM dependencies AS migration-dependencies
COPY requirements-migrations.txt ./
RUN python -m pip --python /opt/venv install --no-cache-dir --only-binary=:all: -r requirements-migrations.txt -c constraints-container.txt \
    && python -m pip --python /opt/venv check

FROM python-base AS runtime-files
RUN python -m pip uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.13/ensurepip

# Copy the cleaned filesystem so the final image has no installer layers.
FROM scratch AS runtime-base
COPY --from=runtime-files / /

ENV PATH=/opt/venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv/dashboard
COPY app/ ./app/

USER 10001:10001

FROM runtime-base AS migrations
COPY --from=migration-dependencies /opt/venv /opt/venv
COPY alembic.ini ./
COPY migrations/ ./migrations/
CMD ["alembic", "upgrade", "head"]

FROM runtime-base AS runtime
COPY --from=dependencies /opt/venv /opt/venv
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-server-header", "--no-access-log"]

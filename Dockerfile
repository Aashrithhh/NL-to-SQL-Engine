ARG NODE_IMAGE=node:20-alpine
ARG PYTHON_IMAGE=python:3.11-slim-bookworm

# Stage 1: build frontend
FROM ${NODE_IMAGE} AS frontend-build
WORKDIR /app/frontend

# Optional PoC SPA token. Vite embeds VITE_* values at build time.
ARG VITE_JWT
ENV VITE_JWT=$VITE_JWT

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ .
RUN npm run build

# Stage 2: runtime (backend + static frontend)
FROM ${PYTHON_IMAGE}
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# SQL Server ODBC Driver 18 (msodbcsql18) + unixODBC manager
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl ca-certificates gnupg unixodbc unixodbc-dev; \
    curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg; \
    curl -fsSL "https://packages.microsoft.com/config/debian/12/prod.list" > /etc/apt/sources.list.d/mssql-release.list; \
    apt-get update; \
    ACCEPT_EULA=Y apt-get install -y --no-install-recommends msodbcsql18; \
    rm -rf /var/lib/apt/lists/*

RUN addgroup --system app && adduser --system --ingroup app --home /app --no-create-home app

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=app:app backend/ .

# Copy built frontend into static directory for FastAPI to serve
COPY --from=frontend-build --chown=app:app /app/frontend/dist ./static

EXPOSE 8000
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

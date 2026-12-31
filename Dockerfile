# ── Stage 1: build the React SPA ─────────────────────────────────────────────
FROM node:20-slim AS web-builder
WORKDIR /web
COPY web/package.json web/package-lock.json* ./
RUN npm ci --prefer-offline
COPY web/ .
RUN npm run build

# ── Stage 2: Python runtime ───────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

ARG GITLEAKS_VERSION=8.18.4

# Install gitleaks binary (checksum-verified, matches CI)
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl tar \
 && base="https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}" \
 && archive="gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
 && curl -sSfL -o "/tmp/${archive}" "${base}/${archive}" \
 && curl -sSfL -o /tmp/checksums.txt "${base}/gitleaks_${GITLEAKS_VERSION}_checksums.txt" \
 && cd /tmp && sha256sum --check --ignore-missing checksums.txt \
 && tar -xzf "/tmp/${archive}" -C /usr/local/bin gitleaks \
 && chmod +x /usr/local/bin/gitleaks \
 && rm -rf /tmp/* \
 && apt-get purge -y --auto-remove curl \
 && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN addgroup --system onestop && adduser --system --ingroup onestop onestop

WORKDIR /app

# Store the fastembed model cache inside /app so the chown below covers it.
ENV FASTEMBED_CACHE_PATH=/app/.cache/fastembed

# Copy package metadata and source before installing so hatchling builds the
# complete package (including README.md and prompt assets).
COPY pyproject.toml README.md ./
COPY src/ ./src/
COPY migrations/ ./migrations/
COPY alembic.ini ./

# Install package and pre-download the embedding model so the first request
# incurs only a disk read, not a network download.
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir . \
 && python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"

# Run the code in /app, not the copy pip put in site-packages: the web app, the
# prompts and the log folder are looked up relative to the code.
ENV PYTHONPATH=/app

# Copy built SPA from stage 1
COPY --from=web-builder /web/dist ./web/dist

# Non-root user
RUN chown -R onestop:onestop /app
USER onestop

EXPOSE 8000

CMD ["onestop", "serve", "--host", "0.0.0.0", "--port", "8000"]

# Use Python 3.11 slim image
FROM python:3.11.9-slim

LABEL org.opencontainers.image.source="https://github.com/HrushikeshAnandSarangi/f8n"
LABEL org.opencontainers.image.description="f8n backend API, graph engine, backtester, and guarded paper-trading runtime"
LABEL org.opencontainers.image.licenses="MIT"

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV FLASK_APP=wsgi:app
ENV FLASK_ENV=production

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Upgrade pip, setuptools, and wheel
RUN pip install --upgrade pip setuptools wheel

# Copy requirements file and install Python dependencies
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .
RUN sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod +x /app/docker-entrypoint.sh

# Platform-agnostic: honors whatever $PORT the host injects (Render/Railway/Fly all do this),
# defaults to 8000 for local/docker-compose use.
ENV PORT=8000
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/api/health', timeout=3)"

# Runs `flask db upgrade` automatically before starting gunicorn + eventlet so the
# released container package can be deployed directly without a separate migration step.
CMD ["/app/docker-entrypoint.sh"]

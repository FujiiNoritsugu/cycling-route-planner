# Backend Dockerfile for Cloud Run.
#
# Uses the official Playwright Python image so Chromium + all OS dependencies
# are present (the ride-report feature screenshots HTML with Playwright). Japanese
# fonts are added so course/pass names render in dashboards and OGP cards.
FROM mcr.microsoft.com/playwright/python:v1.60.0-jammy

# Set working directory
WORKDIR /app

# Japanese fonts for correct rendering in screenshots / OGP cards.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Copy backend dependencies first for better caching
COPY backend/pyproject.toml backend/uv.lock ./backend/
RUN cd backend && uv sync --frozen --no-dev

# Ensure the Chromium that matches this Playwright version is available to the
# venv's playwright (the base image ships browsers under /ms-playwright).
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# Copy application code
COPY backend/app ./backend/app
COPY planner ./planner

# Set PYTHONPATH to include planner module
ENV PYTHONPATH=/app:/app/backend:$PYTHONPATH

# Expose port (Cloud Run uses PORT environment variable)
ENV PORT=8080
EXPOSE 8080

# Run the application
CMD cd backend && uv run uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}

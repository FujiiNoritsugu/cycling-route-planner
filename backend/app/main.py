"""Main FastAPI application for Cycling Route Planner.

This module sets up the FastAPI application with CORS configuration
and includes all API routers.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .clients import shutdown_clients, startup_clients
from .routers import geocode, history, plan, ride_report, strava, weather

# Load environment variables from project root .env file
project_root = Path(__file__).parent.parent.parent
env_path = project_root / ".env"
load_dotenv(dotenv_path=env_path)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan context manager.

    Handles startup and shutdown events.

    Args:
        app: FastAPI application instance.

    Yields:
        None during application runtime.
    """
    # Startup
    print("Starting Cycling Route Planner API...")

    # Verify environment variables
    if not os.getenv("ANTHROPIC_API_KEY"):
        print("WARNING: ANTHROPIC_API_KEY not set. Claude API calls will fail.")

    # Initialize shared long-lived clients (Firestore, GCS, Playwright, Jinja).
    # Best-effort: missing GCP creds / browser only disable the ride-report
    # feature, the rest of the API still serves.
    app.state.clients = await startup_clients()

    yield

    # Shutdown
    print("Shutting down Cycling Route Planner API...")
    await shutdown_clients(getattr(app.state, "clients", None))


# Create FastAPI application
app = FastAPI(
    title="Cycling Route Planner API",
    description="AI-powered cycling route planning with weather integration",
    version="0.1.0",
    lifespan=lifespan,
)

# Configure CORS
origins = [
    "http://localhost:3000",  # React dev server
    "http://localhost:5173",  # Vite dev server
    "http://127.0.0.1:3000",
    "http://127.0.0.1:5173",
]

# Add production frontend URLs from environment variables
for env_key in ("FRONTEND_URL", "FRONTEND_URL_ALT"):
    frontend_url = os.getenv(env_key)
    if frontend_url:
        origins.append(frontend_url)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins if origins else ["*"],  # Allow all in production if no origins specified
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static assets (design-token CSS shared with templates)
_static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

# Include routers
app.include_router(plan.router)
app.include_router(weather.router)
app.include_router(history.router)
app.include_router(geocode.router)
app.include_router(strava.router)
app.include_router(ride_report.router)


@app.get("/")
async def root() -> dict[str, str]:
    """Root endpoint.

    Returns:
        Welcome message.
    """
    return {
        "message": "Cycling Route Planner API",
        "docs": "/docs",
        "version": "0.1.0",
    }


@app.get("/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint.

    Returns:
        Health status.
    """
    return {"status": "healthy"}

"""Data models for the Cycling Route Planner API.

This module defines all Pydantic models used across the application.
Other teams should import these models as read-only references.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Location(BaseModel):
    """Geographic location with coordinates and optional name."""

    lat: float = Field(..., ge=-90, le=90, description="Latitude in degrees")
    lng: float = Field(..., ge=-180, le=180, description="Longitude in degrees")
    name: str | None = Field(None, description="Human-readable location name")


class RoutePreferences(BaseModel):
    """User preferences for route planning."""

    difficulty: Literal["easy", "moderate", "hard"] = Field(
        ..., description="Desired route difficulty level"
    )
    avoid_traffic: bool = Field(True, description="Avoid high-traffic roads")
    prefer_scenic: bool = Field(True, description="Prefer scenic routes")
    max_distance_km: float | None = Field(
        None, ge=0, description="Maximum route distance in kilometers"
    )
    max_elevation_gain_m: float | None = Field(
        None, ge=0, description="Maximum total elevation gain in meters"
    )
    is_round_trip: bool = Field(
        False, description="Generate round trip route (outbound + return)"
    )
    avoid_unpaved: bool = Field(
        False,
        description="Avoid unpaved roads, steps, and fords (use paved roads only)",
    )


class PlanRequest(BaseModel):
    """Request payload for route planning."""

    origin: Location = Field(..., description="Starting point")
    destination: Location = Field(..., description="Destination point")
    waypoints: list[Location] | None = Field(
        None, description="Optional intermediate waypoints in order", max_length=10
    )
    preferences: RoutePreferences = Field(..., description="Route preferences")
    departure_time: datetime = Field(..., description="Planned departure time")
    fitness_profile: dict | None = Field(
        None, description="Strava fitness profile for personalized recommendations"
    )


class RouteSegment(BaseModel):
    """A segment of the complete route."""

    coordinates: list[tuple[float, float]] = Field(
        ..., description="List of (lat, lng) coordinate pairs"
    )
    elevations: list[float] | None = Field(
        None, description="Elevation in meters for each coordinate point"
    )
    distance_km: float = Field(..., ge=0, description="Segment distance in kilometers")
    elevation_gain_m: float = Field(
        ..., ge=0, description="Total elevation gain in meters"
    )
    elevation_loss_m: float = Field(
        ..., ge=0, description="Total elevation loss in meters"
    )
    estimated_duration_min: int = Field(
        ..., ge=0, description="Estimated duration in minutes"
    )
    surface_type: Literal["paved", "gravel", "dirt"] = Field(
        ..., description="Road surface type"
    )
    segment_type: Literal["outbound", "return"] = Field(
        "outbound", description="Segment type for round trip routes"
    )


class WeatherForecast(BaseModel):
    """Weather forecast for a specific time and location."""

    time: datetime = Field(..., description="Forecast timestamp")
    temperature: float = Field(..., description="Temperature in Celsius")
    wind_speed: float = Field(..., ge=0, description="Wind speed in m/s")
    wind_direction: float = Field(
        ..., ge=0, le=360, description="Wind direction in degrees"
    )
    precipitation_probability: float = Field(
        ..., ge=0, le=100, description="Precipitation probability percentage"
    )
    weather_code: int = Field(..., description="WMO weather code")
    description: str = Field(..., description="Human-readable weather description")


class RoutePlan(BaseModel):
    """Complete route plan with analysis."""

    id: str = Field(..., description="Unique plan identifier")
    segments: list[RouteSegment] = Field(..., description="Route segments")
    total_distance_km: float = Field(
        ..., ge=0, description="Total route distance in kilometers"
    )
    total_elevation_gain_m: float = Field(
        ..., ge=0, description="Total elevation gain in meters"
    )
    total_duration_min: int = Field(
        ..., ge=0, description="Estimated total duration in minutes"
    )
    weather_forecasts: list[WeatherForecast] = Field(
        ..., description="Weather forecasts along the route"
    )
    llm_analysis: str = Field(..., description="LLM-generated route analysis and advice")
    warnings: list[str] = Field(
        default_factory=list,
        description="Important warnings (e.g., strong winds, rain)",
    )
    recommended_gear: list[str] = Field(
        default_factory=list, description="Recommended equipment and gear"
    )
    created_at: datetime = Field(
        default_factory=datetime.now, description="Plan creation timestamp"
    )


class WeatherResponse(BaseModel):
    """Response wrapper for weather data."""

    data: WeatherForecast


class ElevationPoint(BaseModel):
    """Elevation data for a point along the route."""

    distance_km: float = Field(..., ge=0, description="Distance from start in kilometers")
    elevation_m: float = Field(..., description="Elevation in meters")
    lat: float = Field(..., ge=-90, le=90, description="Latitude")
    lng: float = Field(..., ge=-180, le=180, description="Longitude")


class ElevationProfile(BaseModel):
    """Elevation profile for the entire route."""

    points: list[ElevationPoint] = Field(..., description="Elevation data points")
    total_gain_m: float = Field(..., ge=0, description="Total elevation gain in meters")
    total_loss_m: float = Field(..., ge=0, description="Total elevation loss in meters")
    max_elevation_m: float = Field(..., description="Maximum elevation in meters")
    min_elevation_m: float = Field(..., description="Minimum elevation in meters")


class ElevationResponse(BaseModel):
    """Response wrapper for elevation data."""

    data: ElevationProfile


class HistoryResponse(BaseModel):
    """Response wrapper for route history."""

    data: list[RoutePlan]


class GeocodeResponse(BaseModel):
    """Response wrapper for geocoding results."""

    data: list[Location] = Field(..., description="List of matching locations")


class StravaTokenResponse(BaseModel):
    """Response from Strava OAuth token exchange."""

    access_token: str = Field(..., description="Strava API access token")
    refresh_token: str = Field(..., description="Strava API refresh token")
    expires_at: int = Field(..., description="Token expiration timestamp (Unix epoch)")
    athlete_id: int = Field(..., description="Strava athlete ID")
    athlete_name: str = Field(..., description="Athlete display name")


RideStatus = Literal["queued", "running", "completed", "failed"]


class RideSummary(BaseModel):
    """Headline metrics for a ride, used in listings, Discord, and OGP cards.

    These are derived from the full (unmasked) GPX track. They are computed by
    the backend independently of the agent-generated dashboard so the listing
    and notification can render even if dashboard generation partially fails.
    """

    distance_km: float = Field(default=0.0, ge=0, description="Total distance in km")
    elevation_gain_m: float = Field(default=0.0, ge=0, description="Total elevation gain in m")
    duration_min: int = Field(default=0, ge=0, description="Moving/elapsed time in minutes")
    point_count: int = Field(default=0, ge=0, description="Number of GPS trackpoints parsed")


class RideRecord(BaseModel):
    """A ride report document (Firestore collection ``rides``, doc id=ride_id)."""

    ride_id: str = Field(..., description="Unique ride identifier (doc id)")
    course_name: str = Field(..., description="User-supplied course name (job mgmt)")
    display_title: str | None = Field(
        default=None,
        description="Agent-generated title from the dashboard (used for public/OGP)",
    )
    ride_date: str = Field(..., description="Ride date (JST), free-form string")
    gpx_filename: str = Field(..., description="Original uploaded GPX filename")

    status: RideStatus = Field(default="queued", description="Processing status")
    created_at: datetime = Field(..., description="Creation timestamp")
    completed_at: datetime | None = Field(default=None, description="Completion timestamp")

    summary: RideSummary = Field(
        default_factory=RideSummary, description="Headline metrics (full track)"
    )

    # Private artifacts
    dashboard_gcs_path: str | None = Field(
        default=None, description="GCS path of private dashboard.html"
    )
    source_gcs_path: str | None = Field(
        default=None, description="GCS path of the source GPX (debug)"
    )

    # Publication state (W3 flow)
    is_public: bool = Field(default=False, description="Whether a public URL has been issued")
    public_id: str | None = Field(default=None, description="Public identifier (UUID)")
    public_dashboard_gcs_path: str | None = Field(
        default=None, description="GCS path of the masked public dashboard"
    )
    public_og_image_gcs_path: str | None = Field(
        default=None, description="GCS path of the public OGP card image"
    )
    og_generated: bool = Field(
        default=False, description="Whether the OGP card was generated successfully"
    )

    error_message: str | None = Field(default=None, description="Error detail when failed")

    # Cost / usage accounting (captured from session.usage; None = not measured,
    # e.g. older rides or sessions that never started)
    usage_cache_read_tokens: int | None = Field(
        default=None, description="Tokens read from prompt cache"
    )
    usage_cache_creation_tokens: int | None = Field(
        default=None, description="Tokens written to prompt cache (5m + 1h)"
    )
    usage_fresh_input_tokens: int | None = Field(
        default=None, description="Uncached input tokens"
    )
    usage_output_tokens: int | None = Field(default=None, description="Output tokens")
    usage_total_cost_usd: float | None = Field(
        default=None, description="Estimated session cost in USD"
    )
    session_duration_sec: int | None = Field(
        default=None, description="Session active processing seconds"
    )


class JobRecord(BaseModel):
    """A background job document (Firestore collection ``jobs``, doc id=job_id)."""

    job_id: str = Field(..., description="Unique job identifier (doc id)")
    ride_id: str = Field(..., description="Ride this job processes")
    status: RideStatus = Field(default="queued", description="Job status")
    started_at: datetime = Field(..., description="Job creation timestamp")
    updated_at: datetime = Field(..., description="Last progress update timestamp")
    progress_message: str = Field(default="", description="Human-readable progress note")
    error_message: str | None = Field(default=None, description="Error detail when failed")


class RideReportAccepted(BaseModel):
    """Immediate response when a ride upload is accepted for processing."""

    job_id: str = Field(..., description="Background job identifier for polling")
    ride_id: str = Field(..., description="Ride identifier")
    status: RideStatus = Field(..., description="Initial status (queued)")


class PublishResponse(BaseModel):
    """Response after issuing a public URL for a ride."""

    public_id: str = Field(..., description="Public identifier")
    public_url: str = Field(..., description="Absolute public dashboard URL")
    og_image_url: str = Field(..., description="Absolute OGP card image URL")
    og_generated: bool = Field(..., description="Whether the OGP card was generated")


class StravaFitnessProfile(BaseModel):
    """Fitness profile derived from Strava activity history."""

    has_data: bool = Field(..., description="Whether activity data was found")
    message: str | None = Field(None, description="Status message when no data available")
    total_activities: int | None = Field(
        None, description="Total number of cycling activities"
    )
    avg_distance_km: float | None = Field(
        None, description="Average ride distance in kilometers"
    )
    max_distance_km: float | None = Field(
        None, description="Maximum ride distance in kilometers"
    )
    avg_speed_kmh: float | None = Field(
        None, description="Average ride speed in km/h"
    )
    max_speed_kmh: float | None = Field(
        None, description="Maximum ride speed in km/h"
    )
    avg_elevation_gain_m: float | None = Field(
        None, description="Average elevation gain per ride in meters"
    )
    max_elevation_gain_m: float | None = Field(
        None, description="Maximum elevation gain in a single ride in meters"
    )
    avg_duration_min: float | None = Field(
        None, description="Average ride duration in minutes"
    )
    rides_per_week: float | None = Field(
        None, description="Average number of rides per week"
    )
    fitness_level: str | None = Field(
        None, description="Estimated fitness level: beginner, intermediate, or advanced"
    )

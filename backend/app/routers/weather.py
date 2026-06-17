"""Weather forecast API endpoint.

This module provides the GET /api/weather endpoint for retrieving
weather forecasts at specific locations and times.
"""

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from planner import WeatherClient
from planner.schemas import Location as PlannerLocation

from ..schemas import WeatherForecast, WeatherResponse

router = APIRouter(prefix="/api", tags=["weather"])


@router.get("/weather", response_model=WeatherResponse)
async def get_weather(
    lat: float = Query(..., ge=-90, le=90, description="Latitude"),
    lng: float = Query(..., ge=-180, le=180, description="Longitude"),
    date: str = Query(..., description="Date in ISO format (YYYY-MM-DD)"),
) -> WeatherResponse:
    """Get weather forecast for a specific location and date.

    This endpoint will use the planner.weather_client module
    (to be implemented by the route-planner agent).

    Args:
        lat: Latitude in degrees.
        lng: Longitude in degrees.
        date: Date string in ISO format.

    Returns:
        WeatherResponse with forecast data.

    Raises:
        HTTPException: If date format is invalid or weather service fails.
    """
    try:
        # Parse date
        forecast_date = datetime.fromisoformat(date)
    except ValueError as err:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid date format: {date}. Use ISO format (YYYY-MM-DD).",
        ) from err

    try:
        client = WeatherClient()
        location = PlannerLocation(lat=lat, lng=lng)
        forecasts = await client.get_forecast(location, forecast_date, hours=24)

        if not forecasts:
            raise HTTPException(
                status_code=404,
                detail="No weather forecast available for the specified date.",
            )

        first = forecasts[0]
        forecast = WeatherForecast(
            time=first.time,
            temperature=first.temperature,
            wind_speed=first.wind_speed,
            wind_direction=first.wind_direction,
            precipitation_probability=first.precipitation_probability,
            weather_code=first.weather_code,
            description=first.description,
        )

        return WeatherResponse(data=forecast)

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to fetch weather data: {str(e)}",
        ) from e

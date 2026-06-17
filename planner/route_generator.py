"""Route generation using OpenRouteService API."""

import logging
import math
import os
from typing import Literal

import httpx

from planner.schemas import Location, RoutePreferences, RouteSegment

logger = logging.getLogger(__name__)


class RouteGenerationError(Exception):
    """Raised when route generation fails."""

    pass


class RouteGenerator:
    """Generates cycling routes using OpenRouteService API."""

    BASE_URL = "https://api.openrouteservice.org/v2/directions"

    def __init__(self, api_key: str | None = None):
        """Initialize the route generator.

        Args:
            api_key: OpenRouteService API key. If None, reads from ORS_API_KEY env var.

        Raises:
            ValueError: If API key is not provided and not in environment.
        """
        self.api_key = api_key or os.getenv("ORS_API_KEY")
        if not self.api_key:
            raise ValueError(
                "OpenRouteService API key required. Set ORS_API_KEY environment variable."
            )

    async def generate_route(
        self,
        origin: Location,
        destination: Location,
        preferences: RoutePreferences,
        profile: Literal["cycling-regular", "cycling-road", "cycling-mountain"] = "cycling-regular",
        avoid_coordinates: list[tuple[float, float]] | None = None,
        waypoints: list[Location] | None = None,
    ) -> list[RouteSegment]:
        """Generate a cycling route from origin to destination.

        Args:
            origin: Starting location.
            destination: Ending location.
            preferences: Route preferences.
            profile: Cycling profile (regular, road, mountain).
            avoid_coordinates: Optional list of (lat, lng) coordinates to avoid.
                Used to generate a different return route.

        Returns:
            List of route segments.

        Raises:
            RouteGenerationError: If route generation fails.
        """
        # Determine preference parameter based on user preferences
        preference = self._determine_preference(preferences)

        # Build request payload with optional waypoints
        coords = [[origin.lng, origin.lat]]
        if waypoints:
            coords.extend([[wp.lng, wp.lat] for wp in waypoints])
        coords.append([destination.lng, destination.lat])

        payload: dict = {
            "coordinates": coords,
            "preference": preference,
            "elevation": True,
            "instructions": True,
        }

        # Build options for avoidance
        options: dict = {}
        used_avoid_unpaved = False

        # Avoid dangerous/unpaved paths when requested
        # cycling-road profile inherently prefers paved roads;
        # additionally avoid steps and fords which are impassable by bike
        if preferences.avoid_unpaved:
            options["avoid_features"] = ["steps", "fords", "ferries"]
            profile = "cycling-road"
            used_avoid_unpaved = True

        # Add avoid_polygons if coordinates to avoid are provided
        if avoid_coordinates:
            avoid_polygons = self._create_avoid_polygons(avoid_coordinates)
            if avoid_polygons:
                options["avoid_polygons"] = avoid_polygons

        if options:
            payload["options"] = options

        data = await self._call_ors_api(payload, profile)

        # Fallback: if cycling-road failed and avoid_unpaved was requested,
        # retry with cycling-regular so the user still gets a route
        if data is None and used_avoid_unpaved:
            logger.warning(
                "cycling-road profile failed, falling back to cycling-regular"
            )
            payload.pop("options", None)
            # Keep avoid_polygons if present, but drop avoid_features
            fallback_options: dict = {}
            if avoid_coordinates:
                avoid_polygons = self._create_avoid_polygons(avoid_coordinates)
                if avoid_polygons:
                    fallback_options["avoid_polygons"] = avoid_polygons
            if fallback_options:
                payload["options"] = fallback_options
            data = await self._call_ors_api(payload, "cycling-regular")
            self._fallback_used = True
        else:
            self._fallback_used = False

        if data is None:
            raise RouteGenerationError(
                "Route could not be found. The destination may not be reachable by bicycle."
            )

        # Parse response and create route segments
        return self._parse_response(data, preferences)

    async def _call_ors_api(
        self,
        payload: dict,
        profile: str,
    ) -> dict | None:
        """Call OpenRouteService API and return response data.

        Args:
            payload: Request payload.
            profile: Cycling profile.

        Returns:
            Response data dict, or None if route could not be found (404).

        Raises:
            RouteGenerationError: On non-404 HTTP errors or network errors.
        """
        headers = {
            "Authorization": self.api_key,
            "Content-Type": "application/json",
        }

        logger.info(f"ORS Request profile={profile} payload: {payload}")

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{self.BASE_URL}/{profile}/geojson",
                    json=payload,
                    headers=headers,
                )
                response.raise_for_status()
                data = response.json()
                logger.info(f"ORS Response keys: {data.keys()}")
                if "features" in data and data["features"]:
                    geom = data["features"][0].get("geometry", {})
                    coords = geom.get("coordinates", [])
                    if coords:
                        logger.info(
                            f"First coordinate: {coords[0]}, length: {len(coords[0])}"
                        )
                return data

        except httpx.HTTPStatusError as e:
            # 404 means route not found — return None to allow fallback
            if e.response.status_code == 404:
                logger.warning(f"ORS returned 404: {e.response.text}")
                return None
            raise RouteGenerationError(
                f"OpenRouteService API error: {e.response.status_code} - {e.response.text}"
            ) from e
        except httpx.RequestError as e:
            raise RouteGenerationError(
                f"Failed to connect to OpenRouteService: {e}"
            ) from e

    def _create_avoid_polygons(
        self,
        coordinates: list[tuple[float, float]],
        buffer_m: float = 300,
        max_points: int = 20,
    ) -> dict | None:
        """Create GeoJSON MultiPolygon to avoid given coordinates.

        Creates small rectangular buffers around sampled coordinates
        to force the route generator to find an alternative path.

        Args:
            coordinates: List of (lat, lng) coordinates to avoid.
            buffer_m: Buffer distance in meters.
            max_points: Maximum number of points to sample.

        Returns:
            GeoJSON MultiPolygon or None if insufficient coordinates.
        """
        if len(coordinates) < 2:
            return None

        # Sample coordinates to avoid API limits
        step = max(1, len(coordinates) // max_points)
        sampled = coordinates[::step]

        # Limit to max_points
        if len(sampled) > max_points:
            sampled = sampled[:max_points]

        # Create small rectangular polygons around each sampled point
        polygons = []
        for lat, lng in sampled:
            polygon = self._create_buffer_rect(lat, lng, buffer_m)
            polygons.append(polygon)

        # Return as GeoJSON MultiPolygon
        return {
            "type": "MultiPolygon",
            "coordinates": polygons,
        }

    def _create_buffer_rect(
        self,
        lat: float,
        lng: float,
        buffer_m: float,
    ) -> list:
        """Create a rectangular polygon buffer around a point.

        Args:
            lat: Latitude of center point.
            lng: Longitude of center point.
            buffer_m: Buffer distance in meters.

        Returns:
            Polygon coordinates in GeoJSON format [[[lng, lat], ...]].
        """
        # Convert meters to approximate degrees
        # 1 degree latitude ≈ 111,000 meters
        # 1 degree longitude varies with latitude
        lat_offset = buffer_m / 111000
        lng_offset = buffer_m / (111000 * math.cos(math.radians(lat)))

        # Create rectangle corners (GeoJSON uses [lng, lat] order)
        return [[
            [lng - lng_offset, lat - lat_offset],
            [lng + lng_offset, lat - lat_offset],
            [lng + lng_offset, lat + lat_offset],
            [lng - lng_offset, lat + lat_offset],
            [lng - lng_offset, lat - lat_offset],  # Close the polygon
        ]]

    def _determine_preference(
        self, preferences: RoutePreferences
    ) -> Literal["fastest", "shortest", "recommended"]:
        """Determine route preference based on user preferences.

        Args:
            preferences: User route preferences.

        Returns:
            ORS preference parameter.
        """
        if preferences.prefer_scenic:
            return "recommended"
        elif preferences.difficulty == "easy":
            return "shortest"
        else:
            return "fastest"

    def _parse_response(
        self, data: dict, preferences: RoutePreferences
    ) -> list[RouteSegment]:
        """Parse OpenRouteService response into route segments.

        Args:
            data: Response from OpenRouteService API.
            preferences: User preferences for surface type estimation.

        Returns:
            List of route segments.
        """
        features = data.get("features", [])
        if not features:
            raise RouteGenerationError("No route found in API response")

        feature = features[0]
        geometry = feature.get("geometry", {})
        properties = feature.get("properties", {})

        # Get coordinates (ORS returns [lng, lat] or [lng, lat, elevation])
        raw_coords = geometry.get("coordinates", [])
        coordinates = [
            (coord[1], coord[0]) for coord in raw_coords  # (lat, lng)
        ]
        # Extract elevation data if available (ORS includes elevation when requested)
        elevations = None
        if raw_coords and len(raw_coords[0]) > 2:
            elevations = [coord[2] for coord in raw_coords]

        # Debug logging
        logger.info(f"Raw coordinates count: {len(raw_coords)}")
        if raw_coords:
            logger.info(f"First coord length: {len(raw_coords[0])}, value: {raw_coords[0][:3] if len(raw_coords[0]) >= 3 else raw_coords[0]}")
        logger.info(f"Elevations extracted: {len(elevations) if elevations else 0} points")
        if elevations:
            logger.info(f"Elevation range: {min(elevations):.1f}m - {max(elevations):.1f}m")

        # Get segments from instructions
        segments_data = properties.get("segments", [])
        if not segments_data:
            # Create single segment if no segment data
            return [self._create_single_segment(coordinates, elevations, properties, preferences)]

        # Process multiple segments
        segments = []
        for seg_data in segments_data:
            segment = self._create_segment_from_data(seg_data, coordinates, elevations, preferences)
            segments.append(segment)

        return segments

    def _create_single_segment(
        self, coordinates: list[tuple[float, float]], elevations: list[float] | None, properties: dict, preferences: RoutePreferences
    ) -> RouteSegment:
        """Create a single route segment from full route data.

        Args:
            coordinates: List of (lat, lng) coordinates.
            elevations: List of elevation values in meters, or None.
            properties: Route properties from API.
            preferences: User preferences.

        Returns:
            A single route segment.
        """
        summary = properties.get("summary", {})
        distance_km = summary.get("distance", 0) / 1000.0  # meters to km
        duration_min = int(summary.get("duration", 0) / 60.0)  # seconds to minutes

        # Calculate elevation gain/loss if available
        ascent = properties.get("ascent", 0)
        descent = properties.get("descent", 0)

        # Estimate surface type based on preferences and route type
        surface_type = self._estimate_surface_type(properties, preferences)

        return RouteSegment(
            coordinates=coordinates,
            elevations=elevations,
            distance_km=distance_km,
            elevation_gain_m=ascent,
            elevation_loss_m=descent,
            estimated_duration_min=duration_min,
            surface_type=surface_type,
        )

    def _create_segment_from_data(
        self, seg_data: dict, all_coordinates: list[tuple[float, float]], all_elevations: list[float] | None, preferences: RoutePreferences
    ) -> RouteSegment:
        """Create route segment from segment data.

        Args:
            seg_data: Segment data from API.
            all_coordinates: All route coordinates.
            all_elevations: All elevation values, or None.
            preferences: User preferences.

        Returns:
            Route segment.
        """
        steps = seg_data.get("steps", [])
        distance_km = seg_data.get("distance", 0) / 1000.0
        duration_min = int(seg_data.get("duration", 0) / 60.0)
        ascent = seg_data.get("ascent", 0)
        descent = seg_data.get("descent", 0)

        # Extract coordinates for this segment
        # This is simplified - in production would need proper index mapping
        segment_coords = all_coordinates  # Fallback to all coordinates
        segment_elevations = all_elevations  # Fallback to all elevations

        surface_type = self._estimate_surface_type(seg_data, preferences)

        return RouteSegment(
            coordinates=segment_coords,
            elevations=segment_elevations,
            distance_km=distance_km,
            elevation_gain_m=ascent,
            elevation_loss_m=descent,
            estimated_duration_min=duration_min,
            surface_type=surface_type,
        )

    def _estimate_surface_type(
        self, properties: dict, preferences: RoutePreferences
    ) -> str:
        """Estimate surface type from route properties.

        Args:
            properties: Route or segment properties.
            preferences: User preferences.

        Returns:
            Surface type: "paved", "gravel", or "dirt".
        """
        # Check if extra_info contains surface data
        extras = properties.get("extras", {})
        surface_info = extras.get("surface", {})

        if surface_info:
            # ORS surface types: 0=Unknown, 1=Paved, 2=Unpaved, 3=Asphalt, etc.
            values = surface_info.get("values", [])
            if values:
                # Take most common surface type
                surface_code = values[0][2] if len(values[0]) > 2 else 0
                if surface_code in [1, 3]:  # Paved or Asphalt
                    return "paved"
                elif surface_code == 2:  # Unpaved
                    return "gravel"

        # Fallback based on difficulty preference
        if preferences.difficulty == "hard":
            return "gravel"
        else:
            return "paved"

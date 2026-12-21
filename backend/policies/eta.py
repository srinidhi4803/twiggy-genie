import math

EARTH_RADIUS_KM = 6371.0088
AVERAGE_SPEED_KMH = 20.0
ROAD_DISTANCE_FACTOR = 1.25


def validate_coordinates(latitude: float, longitude: float):
    if not (
        math.isfinite(latitude)
        and math.isfinite(longitude)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    ):
        raise ValueError("Invalid geographic coordinates")


def distance_km(
    origin_lat: float,
    origin_lng: float,
    destination_lat: float,
    destination_lng: float,
) -> float:
    validate_coordinates(origin_lat, origin_lng)
    validate_coordinates(destination_lat, destination_lng)

    lat1 = math.radians(origin_lat)
    lat2 = math.radians(destination_lat)

    delta_lat = lat2 - lat1
    delta_lng = math.radians(destination_lng - origin_lng)

    a = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    )

    a = min(1.0, max(0.0, a))

    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(
    origin_lat: float,
    origin_lng: float,
    destination_lat: float,
    destination_lng: float,
) -> int:
    distance = distance_km(
        origin_lat,
        origin_lng,
        destination_lat,
        destination_lng,
    )

    road_distance = distance * ROAD_DISTANCE_FACTOR

    return max(
        1,
        math.ceil(road_distance * 60 / AVERAGE_SPEED_KMH),
    )


def delivery_eta_minutes(
    prep_minutes: int,
    origin_lat: float,
    origin_lng: float,
    destination_lat: float,
    destination_lng: float,
) -> int:
    if prep_minutes <= 0:
        raise ValueError("Preparation time must be positive")

    return prep_minutes + travel_minutes(
        origin_lat,
        origin_lng,
        destination_lat,
        destination_lng,
    )

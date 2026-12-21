from fastapi import APIRouter, Response
from pydantic import BaseModel
from sqlalchemy import func, select

from backend.auth.router import Database, no_cache
from backend.models.catalogue import Allergen, Restaurant

router = APIRouter()


class CityOption(BaseModel):
    name: str
    latitude: float
    longitude: float


class CatalogueOptions(BaseModel):
    cities: list[CityOption]
    allergens: list[str]


@router.get("/options", response_model=CatalogueOptions)
def catalogue_options(session: Database, response: Response):
    rows = session.execute(
        select(
            Restaurant.city,
            func.avg(Restaurant.latitude),
            func.avg(Restaurant.longitude),
        )
        .group_by(Restaurant.city)
        .order_by(Restaurant.city)
    ).all()

    allergens = session.scalars(select(Allergen.code).order_by(Allergen.code)).all()

    no_cache(response)

    return CatalogueOptions(
        cities=[
            CityOption(
                name=city,
                latitude=float(latitude),
                longitude=float(longitude),
            )
            for city, latitude, longitude in rows
        ],
        allergens=list(allergens),
    )

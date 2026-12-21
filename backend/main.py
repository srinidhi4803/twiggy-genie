from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.auth.router import install_auth_routes
from backend.cart.router import install_cart_routes
from backend.catalogue.router import install_catalogue_routes
from backend.db import get_engine
from backend.orders.router import install_order_routes


def create_app() -> FastAPI:
    app = FastAPI(
        title="Twiggy Genie Commerce API",
        version="0.1.0",
    )

    @app.get("/health", tags=["System"])
    def health():
        return {"status": "ok"}

    @app.get("/ready", tags=["System"])
    def readiness():
        try:
            with get_engine().connect() as connection:
                connection.execute(text("SELECT 1"))
        except SQLAlchemyError:
            raise HTTPException(
                status_code=503,
                detail="Database unavailable",
            ) from None

        return {"status": "ready"}

    install_auth_routes(app)
    install_catalogue_routes(app)
    install_cart_routes(app)
    install_order_routes(app)

    return app


app = create_app()

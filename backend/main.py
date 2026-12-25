from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.routing import Route

from backend.auth.router import install_auth_routes
from backend.cart.router import install_cart_routes
from backend.catalogue.router import install_catalogue_routes
from backend.collaborative_groups.router import install_group_routes
from backend.db import get_engine
from backend.genie.router import install_genie_routes
from backend.mcp.server import create_mcp_transport
from backend.orders.router import install_order_routes


def create_app() -> FastAPI:
    mcp_server, mcp_transport = create_mcp_transport()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp_server.session_manager.run():
            try:
                yield
            finally:
                await _app.state.genie_tasks.shutdown()

    app = FastAPI(
        lifespan=lifespan,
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
    install_group_routes(app)
    install_order_routes(app)
    install_genie_routes(app)

    app.router.routes.append(Route("/mcp", endpoint=mcp_transport, name="mcp"))

    return app


app = create_app()

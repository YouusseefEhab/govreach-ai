
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.auth import router as auth_router
from app.api.v1.businesses import router as businesses_router
from app.api.v1.campaigns import router as campaigns_router
from app.api.v1.creative import router as creative_router
from app.api.v1.generation import router as generation_router
from app.core.config import settings
from app.core.database import engine, verify_pilot_database
from app.core.mail_crypto import MailUnavailable
from app.core.pilot_ingress import PilotIngress
from app.core.readiness import verify_readiness


@asynccontextmanager
async def pilot_lifespan(_app):
    try:
        with engine.connect() as connection:
            verify_pilot_database(connection, process="api", require_head=True)
    except SQLAlchemyError:
        raise RuntimeError("Pilot PostgreSQL startup verification failed") from None
    yield


def create_app():
    pilot = settings.app_env == "pilot"
    if pilot and settings.pilot_process != "api":
        raise RuntimeError("Pilot API requires the API process profile")

    application = FastAPI(
        title="MarketPilot AI API",
        version="0.2.0",
        description=(
            "AI marketing platform prototype for small businesses. "
            "The current workflow generates bilingual traffic-safety campaign drafts."
        ),
        **({"lifespan": pilot_lifespan, "docs_url": None, "redoc_url": None, "openapi_url": None} if pilot else {}),
    )
    if pilot:
        application.add_middleware(
            PilotIngress, host=settings.pilot_canonical_host, proxy_ip=str(settings.pilot_trusted_proxy_ip),
        )
    else:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    application.include_router(campaigns_router, prefix="/api/v1")
    application.include_router(generation_router, prefix="/api/v1")
    application.include_router(auth_router, prefix="/api/v1")
    application.include_router(businesses_router, prefix="/api/v1")
    application.include_router(creative_router, prefix="/api/v1")
    application.add_api_route("/", root)
    application.add_api_route("/health", health)
    application.add_api_route(
        "/ready", ready, include_in_schema=False,
    )
    return application


def root():
    return {"message": "MarketPilot AI API is running"}


def health():
    return {"status": "healthy"}


def ready():
    try:
        verify_readiness()
    except (SQLAlchemyError, RuntimeError, MailUnavailable, OSError):
        return JSONResponse({"status": "unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})
    return JSONResponse({"status": "ready"}, headers={"Cache-Control": "no-store"})


app = create_app()

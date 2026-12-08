"""
main.py — FastAPI entry point for the MOJO AI Assistant (Ollama edition).

Run locally (dev, no login):
    set AUTH_ENABLED=false in .env, then:  uvicorn main:app --reload

Run for the office (Microsoft login, HTTPS — see README "In-house chat"):
    uvicorn main:app --host 0.0.0.0 --port 8443 --ssl-keyfile certs/key.pem --ssl-certfile certs/cert.pem

    /                → chat page (browser, Microsoft 365 sign-in)
    /api/v1/*        → JSON API (signed-in session or X-API-Key header)
    /docs            → Swagger UI
    /health          → liveness, no login
"""
import logging
import secrets

from fastapi import Depends, FastAPI
from starlette.middleware.sessions import SessionMiddleware

from api.routes import router as api_router
from config import settings
from web.auth import require_user_or_api_key, router as auth_router
from web.chat import router as chat_router

log = logging.getLogger("mojo")

app = FastAPI(
    title="MOJO AI Assistant",
    description="RAG + LLM + Agent system for MOJO Rental sales/ops inquiries (Ollama edition).",
    version="0.2.0",
)

_session_secret = settings.session_secret
if not _session_secret:
    _session_secret = secrets.token_urlsafe(48)
    log.warning("SESSION_SECRET is not set — using a random one; everyone is logged out on restart.")

app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret,
    session_cookie="mojo_assistant",
    max_age=settings.session_max_age_hours * 3600,
    same_site="lax",                                    # lax: survives the redirect back from Microsoft
    https_only=settings.entra_redirect_uri.startswith("https://"),
)

app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(api_router, prefix="/api/v1", dependencies=[Depends(require_user_or_api_key)])


@app.get("/health")
def health() -> dict:
    """Liveness check — confirms the API is up and which local model it's configured for."""
    return {
        "status": "ok",
        "service": "mojo-ai-assistant",
        "llm_model": settings.llm_model,
        "auth_enabled": settings.auth_enabled,
    }

"""
web/auth.py
Microsoft 365 (Entra ID) sign-in for the in-house chat, using the standard
OAuth2 authorization-code flow with PKCE via Microsoft's `msal` library.

    GET /auth/login      → redirect to Microsoft
    GET /auth/callback   → Microsoft redirects back; we store the user in a signed session cookie
    GET /auth/logout     → clear session (+ Microsoft sign-out)

Only identity claims (name, email, object id) and the user's Freshdesk region
(DE/US) go into the cookie — no access tokens are kept. At sign-in the app makes
one Graph call (/me, usageLocation + country, covered by User.Read) to pick the
region; see integrations.freshdesk.region_for_user.
The app registration is single-tenant, so only MOJO accounts can sign in.
"""
from __future__ import annotations

import logging
import secrets
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from config import settings
from integrations.freshdesk import region_for_user

log = logging.getLogger("mojo.auth")
router = APIRouter(prefix="/auth", tags=["auth"])

# User.Read is the minimum delegated scope; openid/profile are added by MSAL.
_SCOPES = ["User.Read"]


def _msal_app():
    import msal
    if not (settings.entra_tenant_id and settings.entra_client_id and settings.entra_client_secret):
        raise HTTPException(500, "Microsoft login is not configured: set ENTRA_TENANT_ID, "
                                 "ENTRA_CLIENT_ID and ENTRA_CLIENT_SECRET in .env")
    return msal.ConfidentialClientApplication(
        settings.entra_client_id,
        authority=f"https://login.microsoftonline.com/{settings.entra_tenant_id}",
        client_credential=settings.entra_client_secret,
    )


def _domain_allowed(email: str) -> bool:
    allowed = [d.strip().lower() for d in settings.allowed_email_domains.split(",") if d.strip()]
    return not allowed or email.lower().rsplit("@", 1)[-1] in allowed


def _m365_profile(access_token: str | None) -> dict:
    """usageLocation / country of the signed-in user, or {} if Graph doesn't answer."""
    if not access_token:
        return {}
    try:
        r = httpx.get("https://graph.microsoft.com/v1.0/me",
                      params={"$select": "usageLocation,country,officeLocation"},
                      headers={"Authorization": f"Bearer {access_token}"}, timeout=5)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as e:     # sign-in must not fail over this
        log.warning("could not read Microsoft 365 profile for region: %s", e)
        return {}


def current_user(request: Request) -> dict | None:
    """The signed-in user, or a placeholder when auth is disabled for local dev."""
    if not settings.auth_enabled:
        return {"name": "Local dev", "email": "dev@localhost", "oid": "dev",
                "region": region_for_user("dev@localhost")}
    user = request.session.get("user")
    if user and not user.get("region"):        # sessions from before the US account existed
        user = {**user, "region": region_for_user(user.get("email"))}
    return user


def require_user(request: Request) -> dict:
    """FastAPI dependency for browser-facing endpoints."""
    user = current_user(request)
    if not user:
        raise HTTPException(401, "Not signed in")
    return user


def require_user_or_api_key(request: Request) -> dict:
    """FastAPI dependency for /api/v1/*: a signed-in browser session OR the
    X-API-Key header (for Postman, n8n, scripts)."""
    key = request.headers.get("x-api-key")
    if key and settings.internal_api_key and secrets.compare_digest(key, settings.internal_api_key):
        return {"name": "API key", "email": "api-key", "oid": "api-key", "region": region_for_user(None)}
    return require_user(request)


@router.get("/login")
def login(request: Request):
    flow = _msal_app().initiate_auth_code_flow(_SCOPES, redirect_uri=settings.entra_redirect_uri)
    # The flow holds state, nonce and the PKCE verifier needed for the callback.
    request.session["auth_flow"] = {k: v for k, v in flow.items() if k != "auth_uri"}
    return RedirectResponse(flow["auth_uri"])


@router.get("/callback")
def callback(request: Request):
    flow = request.session.pop("auth_flow", None)
    if not flow:
        return RedirectResponse("/auth/login")
    try:
        result = _msal_app().acquire_token_by_auth_code_flow(flow, dict(request.query_params))
    except ValueError:      # state mismatch / replayed callback
        return RedirectResponse("/auth/login")
    if "error" in result:
        raise HTTPException(401, f"Sign-in failed: {result.get('error_description') or result['error']}")

    claims = result.get("id_token_claims", {})
    email = claims.get("preferred_username") or claims.get("email") or ""
    if claims.get("tid") != settings.entra_tenant_id:
        raise HTTPException(403, "This account is not from the MOJO tenant.")
    if not _domain_allowed(email):
        raise HTTPException(403, f"{email} is not allowed to use the assistant.")

    region = region_for_user(email, _m365_profile(result.get("access_token")))
    request.session["user"] = {"name": claims.get("name") or email, "email": email,
                               "oid": claims.get("oid"), "region": region}
    return RedirectResponse("/")


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    if not settings.auth_enabled or not settings.entra_tenant_id:
        return RedirectResponse("/")
    home = settings.entra_redirect_uri.rsplit("/auth/", 1)[0] + "/"
    return RedirectResponse(
        f"https://login.microsoftonline.com/{settings.entra_tenant_id}/oauth2/v2.0/logout"
        f"?post_logout_redirect_uri={quote(home, safe='')}"
    )

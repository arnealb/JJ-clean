# mcp_server.py
import logging
import os
import uuid
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from salesforce.auth import (
    SalesforceAuthError,
    SalesforceCredentials,
    build_authorization_url,
    exchange_code_for_tokens,
    refresh_access_token,
)
from salesforce.mcp_router import register_salesforce_tools
from salesforce.token_store import StoredTokens, build_token_store
from shared.mcp_utils import extract_session_token, write_session_ref, read_session_ref

log = logging.getLogger("salesforce.mcp_server")

mcp = FastMCP("salesforce", port=8001, host="0.0.0.0")

_RESOURCE_URI = os.environ.get("MCP_RESOURCE_URI", "http://localhost:8001")

# OAuth config — all from env.
_SF_LOGIN_URL = os.environ.get("SF_LOGIN_URL", "https://test.salesforce.com")
_SF_CLIENT_ID = os.environ.get("SF_CLIENT_ID", "")
_SF_CLIENT_SECRET = os.environ.get("SF_CLIENT_SECRET", "")
_SF_CALLBACK_URL = os.environ.get("SF_OAUTH_CALLBACK_URL", "http://localhost:8001/auth/salesforce/callback")

# Token store singleton (file-backed for dev, Key Vault for prod).
_token_store = build_token_store()

log.info(
    "SF OAuth config  client_id=%s  callback=%s  login_url=%s  store=%s",
    _SF_CLIENT_ID[:8] + "…" if _SF_CLIENT_ID else "MISSING",
    _SF_CALLBACK_URL,
    _SF_LOGIN_URL,
    type(_token_store).__name__,
)

# for csrf → {ui_callback_url or ""}
_pending_states: dict[str, str] = {}

# Local pointer file: stores the UUID of the most recently authenticated session.
# main.py reads this via /auth/salesforce/session so it never needs SF_SESSION_TOKEN in .env.
_SESSION_REF_FILE = Path(os.environ.get("SF_SESSION_REF_FILE", ".sf_session.json"))
_UI_BASE_URL = os.environ.get("UI_BASE_URL", "http://localhost:8090")


def _write_session_ref(session_token: str) -> None:
    write_session_ref(_SESSION_REF_FILE, session_token, log)


def _read_session_ref() -> str | None:
    return read_session_ref(_SESSION_REF_FILE)


# ──────────────────────────────────────────────────────────────────────────────
# Well-known metadata
# ──────────────────────────────────────────────────────────────────────────────

@mcp.custom_route("/.well-known/oauth-protected-resource", methods=["GET"])
async def protected_resource_metadata(_request: Request) -> JSONResponse:
    return JSONResponse({
        "resource": _RESOURCE_URI,
        "bearer_methods_supported": ["header"],
        "login_endpoint": f"{_RESOURCE_URI}/auth/salesforce/login",
    })


# ──────────────────────────────────────────────────────────────────────────────
# Session discovery (used by main.py on startup)
# ──────────────────────────────────────────────────────────────────────────────

@mcp.custom_route("/auth/salesforce/session", methods=["GET"])
async def salesforce_current_session(_request: Request) -> JSONResponse:
    """Return the active session token, or 404/401 if no valid session exists.

    main.py calls this on startup instead of reading SF_SESSION_TOKEN from .env.
    The session token is written here by the callback after every successful auth.
    Also checks token expiry and attempts a refresh so callers always get a live token.
    """
    session_token = _read_session_ref()
    if not session_token:
        return JSONResponse({"error": "no_session"}, status_code=404)

    tokens = await _token_store.get(session_token)
    if tokens is None:
        log.warning("Session ref points to unknown session=%s — clearing ref", session_token)
        _SESSION_REF_FILE.unlink(missing_ok=True)
        return JSONResponse({"error": "session_not_found"}, status_code=404)

    if tokens.is_expired():
        log.info("Session token expired — attempting refresh  session=%s", session_token)
        try:
            await _resolve_session(session_token)   # refreshes + saves updated tokens in-place
        except RuntimeError as exc:
            log.warning("Token refresh failed — re-auth required: %s", exc)
            return JSONResponse({"error": "session_expired", "detail": str(exc)}, status_code=401)
        # Re-read so username reflects the refreshed StoredTokens
        tokens = await _token_store.get(session_token)

    return JSONResponse({"session_token": session_token, "username": tokens.username if tokens else ""})


# ──────────────────────────────────────────────────────────────────────────────
# OAuth 2.0 Authorization Code Flow routes
# ──────────────────────────────────────────────────────────────────────────────

@mcp.custom_route("/auth/salesforce/login", methods=["GET"])
async def salesforce_login(request: Request) -> RedirectResponse:
    """Redirect the browser to the Salesforce OAuth consent page."""
    ui_session_id = request.query_params.get("session_id", "")
    ui_callback_url = request.query_params.get("callback_url", "")
    csrf = str(uuid.uuid4())
    # Encode both in state: "csrf:ui_session_id" (ui_session_id may be empty)
    state = f"{csrf}:{ui_session_id}" if ui_session_id else csrf
    _pending_states[csrf] = ui_callback_url

    auth_url = build_authorization_url(
        client_id=_SF_CLIENT_ID,
        redirect_uri=_SF_CALLBACK_URL,
        login_url=_SF_LOGIN_URL,
        state=state,
    )
    return RedirectResponse(auth_url, status_code=302)


@mcp.custom_route("/auth/salesforce/callback", methods=["GET"])
async def salesforce_callback(request: Request) -> JSONResponse:
    """Receive the authorization code, exchange it, persist the tokens."""

    sf_error = request.query_params.get("error")
    if sf_error:
        desc = request.query_params.get("error_description", sf_error)
        log.error("Salesforce returned error: %s — %s", sf_error, desc)
        return JSONResponse({"error": sf_error, "error_description": desc}, status_code=400)

    code = request.query_params.get("code")
    state = request.query_params.get("state", "")

    if not code:
        return JSONResponse({"error": "missing_code"}, status_code=400)

    # State format: "csrf" (single-user) or "csrf:ui_session_id" (multi-user)
    parts = state.split(":", 1)
    csrf = parts[0]
    ui_session_id = parts[1] if len(parts) > 1 else ""

    if not csrf or csrf not in _pending_states:
        log.error("State mismatch: received=%s", state)
        return JSONResponse({"error": "invalid_state"}, status_code=400)

    ui_callback_url = _pending_states.pop(csrf)

    try:
        token_data = await exchange_code_for_tokens(
            code=code,
            client_id=_SF_CLIENT_ID,
            client_secret=_SF_CLIENT_SECRET,
            redirect_uri=_SF_CALLBACK_URL,
            login_url=_SF_LOGIN_URL,
        )
    except SalesforceAuthError as exc:
        log.error("Code exchange failed: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=400)

    tokens = StoredTokens.from_token_response(token_data)
    session_token = _token_store.generate_session_token()
    await _token_store.save(session_token, tokens)

    log.info("New session created user=%s session=%s ui_session=%s",
             tokens.username, session_token, ui_session_id or "none")

    if ui_session_id:
        # Multi-user flow: redirect back to the UI that started the flow
        base = ui_callback_url or f"{_UI_BASE_URL}/auth/salesforce/callback"
        redirect_url = f"{base}?session_id={ui_session_id}&sf_token={session_token}"
        return RedirectResponse(redirect_url, status_code=302)
    else:
        # Fallback: single-user startup flow (eval scripts, main.py)
        _write_session_ref(session_token)
        return JSONResponse({"session_token": session_token, "username": tokens.username})


@mcp.custom_route("/auth/salesforce/logout", methods=["POST"])
async def salesforce_logout(request: Request) -> JSONResponse:
    """Delete the session from the token store."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return JSONResponse({"error": "missing_bearer_token"}, status_code=400)

    session_token = auth[7:]
    await _token_store.delete(session_token)
    log.info("Session deleted session=%s", session_token)
    return JSONResponse({"status": "logged_out"})


# ──────────────────────────────────────────────────────────────────────────────
# Session resolution (used by every MCP tool call)
# ──────────────────────────────────────────────────────────────────────────────

async def _resolve_session(session_token: str) -> SalesforceCredentials:
    """Resolve a session UUID to live Salesforce credentials.

    Looks up the session in the token store and auto-refreshes if expired.
    Raises RuntimeError (with a re-auth hint) on any unrecoverable error.
    """
    tokens = await _token_store.get(session_token)
    if tokens is None:
        raise RuntimeError(f"SESSION_ERROR: session not found. Re-authenticate at {_RESOURCE_URI}/auth/salesforce/login")

    if tokens.is_expired():
        if not tokens.refresh_token:
            await _token_store.delete(session_token)
            raise RuntimeError(
                f"SESSION_ERROR: session expired, no refresh token. Re-authenticate at {_RESOURCE_URI}/auth/salesforce/login"
            )
        try:
            refreshed = await refresh_access_token(
                refresh_token=tokens.refresh_token,
                client_id=_SF_CLIENT_ID,
                client_secret=_SF_CLIENT_SECRET,
                login_url=_SF_LOGIN_URL,
            )
            new_tokens = StoredTokens.from_token_response(refreshed)
            # Salesforce does not rotate refresh tokens by default; preserve ours.
            if not new_tokens.refresh_token:
                new_tokens.refresh_token = tokens.refresh_token
            # Preserve identity fields absent from a refresh response.
            if not new_tokens.user_id:
                new_tokens.user_id = tokens.user_id
                new_tokens.username = tokens.username
            await _token_store.save(session_token, new_tokens)
            tokens = new_tokens
        except SalesforceAuthError as exc:
            await _token_store.delete(session_token)
            raise RuntimeError(
                f"SESSION_ERROR: token refresh failed: {exc}. Re-authenticate at {_RESOURCE_URI}/auth/salesforce/login"
            ) from exc

    return SalesforceCredentials(
        access_token=tokens.access_token,
        instance_url=tokens.instance_url,
        expires_at=tokens.expires_at,
    )


register_salesforce_tools(mcp, extract_session_token, _resolve_session)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")

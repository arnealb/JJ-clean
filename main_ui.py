"""main_ui.py — Multi-turn chat UI server.

Drop-in replacement for the Dev UI serve() call. Exposes a FastAPI server on
port 8090 with session-based agent.run() for true multi-turn conversations and
SSE streaming so tool calls are visible in the browser.

Usage:
    python main_ui.py

Opens the chat UI at http://localhost:8090
"""
import asyncio
import configparser
import json
import logging
import os
import secrets
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import quote, urlparse

import httpx
import msal
import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

from agent_framework import AgentSession, MCPStreamableHTTPTool
from agents.graph_agent import create_graph_agent
from agents.planning_orchestrator import PlanningOrchestrator, create_planning_orchestrator
from agents.routing_trace import start_trace
from agents.salesforce_agent import create_salesforce_agent
from agents.smartsales_agent import create_smartsales_agent
from startup import (
    _is_local_url,
    _resolve_ss_session,
    _start_graph_mcp_server,
    _start_salesforce_mcp_server,
    _start_smartsales_mcp_server,
    auto_index_if_stale,
)

load_dotenv()
log = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")

SESSION_TTL = 86_400  # 24 hours
_MS_CALLBACK_URL = os.environ.get("MS_OAUTH_CALLBACK_URL", "http://localhost:8090/auth/microsoft/callback")
# Base URL of this UI server (derived from MS callback URL)
_parsed_cb = urlparse(_MS_CALLBACK_URL)
_UI_SELF_BASE = f"{_parsed_cb.scheme}://{_parsed_cb.netloc}"

# ── Global state ──────────────────────────────────────────────────────────────


@dataclass
class UserSession:
    agent_session: AgentSession
    orchestrator: PlanningOrchestrator | None
    created_at: float = field(default_factory=time.time)
    sf_token: str | None = None
    graph_token: str | None = None
    ready: bool = False
    http_clients: list = field(default_factory=list)


_sessions: dict[str, UserSession] = {}
_procs: list = []
_setup_result: dict = {}   # urls/tokens from sync setup, read by endpoints
_azure_cfg: dict = {}      # Azure app config for per-user MSAL flows
_ms_pending_flows: dict[str, dict] = {}  # state → {flow, session_id}

# ── Helpers ───────────────────────────────────────────────────────────────────


def _build_user_orchestrator(
    graph_token: str,
    sf_session_token: str,
    ss_session_token: str,
    urls: dict,
) -> tuple[PlanningOrchestrator, list]:
    graph_http = httpx.AsyncClient(
        headers={"Authorization": f"Bearer {graph_token}"},
        timeout=httpx.Timeout(30.0, read=300.0),
    )
    sf_http    = httpx.AsyncClient(
        headers={"Authorization": f"Bearer {sf_session_token}"},
        timeout=httpx.Timeout(30.0, read=300.0),
    )
    ss_http    = httpx.AsyncClient(
        headers={"Authorization": f"Bearer {ss_session_token}"},
        timeout=httpx.Timeout(30.0, read=300.0),
    )

    graph_mcp = MCPStreamableHTTPTool(name="graph",      url=urls["graph_url"], http_client=graph_http)
    sf_mcp    = MCPStreamableHTTPTool(name="salesforce", url=urls["sf_url"],    http_client=sf_http)
    ss_mcp    = MCPStreamableHTTPTool(name="smartsales", url=urls["ss_url"],    http_client=ss_http)

    orchestrator = create_planning_orchestrator(
        graph_agent=create_graph_agent(graph_mcp),
        sf_agent=create_salesforce_agent(sf_mcp),
        ss_agent=create_smartsales_agent(ss_mcp),
    )
    return orchestrator, [graph_http, sf_http, ss_http]


async def _validate_tokens(graph_token: str | None, sf_token: str | None) -> dict:
    """Check whether Graph and SF tokens are still valid (non-expired)."""
    result = {"graph_valid": False, "sf_valid": False}
    async with httpx.AsyncClient(timeout=10) as client:
        if graph_token:
            try:
                r = await client.get(
                    "https://graph.microsoft.com/v1.0/me",
                    headers={"Authorization": f"Bearer {graph_token}"},
                )
                result["graph_valid"] = r.status_code != 401
            except Exception:
                result["graph_valid"] = False

        if sf_token:
            try:
                sf_mcp_url = _setup_result.get("sf_url", "http://localhost:8001/mcp")
                parsed = urlparse(sf_mcp_url)
                sf_base = f"{parsed.scheme}://{parsed.netloc}"
                r = await client.get(
                    f"{sf_base}/auth/salesforce/session",
                    headers={"Authorization": f"Bearer {sf_token}"},
                )
                result["sf_valid"] = r.status_code != 401
            except Exception:
                result["sf_valid"] = False
    return result


async def _cleanup_sessions():
    while True:
        await asyncio.sleep(3600)
        now = time.time()
        expired = [sid for sid, s in list(_sessions.items()) if now - s.created_at > SESSION_TTL]
        for sid in expired:
            session = _sessions.pop(sid, None)
            if session:
                for client in session.http_clients:
                    try:
                        await client.aclose()
                    except Exception:
                        pass


# ── Lifespan ──────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI):
    cleanup_task = asyncio.create_task(_cleanup_sessions())
    print("Agents ready — http://localhost:8090")

    yield

    cleanup_task.cancel()
    for session in list(_sessions.values()):
        for client in session.http_clients:
            try:
                await client.aclose()
            except Exception:
                pass
    for proc in _procs:
        proc.terminate()
        proc.wait()


# ── App ───────────────────────────────────────────────────────────────────────

app = FastAPI(title="Multi-Turn Chat UI", lifespan=lifespan)


# ── Routes ────────────────────────────────────────────────────────────────────


@app.get("/")
def index():
    return FileResponse("ui/index.html")


@app.get("/api/sessions")
def list_sessions():
    return {"sessions": list(_sessions.keys())}


@app.post("/api/sessions", status_code=201)
async def create_session(request: Request):
    # Accept optional JSON body with both tokens for fast path after first auth
    graph_token = None
    sf_token = None
    try:
        if "application/json" in request.headers.get("content-type", ""):
            body = await request.json()
            graph_token = body.get("graph_token")
            sf_token = body.get("sf_token")
    except Exception:
        pass

    session = AgentSession()
    sid = session.session_id

    if graph_token and sf_token:
        # Fast path: both tokens in localStorage → validate first, then build
        valid = await _validate_tokens(graph_token, sf_token)
        if not valid["graph_valid"] or not valid["sf_valid"]:
            _sessions[sid] = UserSession(agent_session=session, orchestrator=None)
            ms_login_url = f"/auth/microsoft/login?session_id={sid}"
            return {
                "session_id": sid, "ready": False,
                "auth_required": True, "ms_login_url": ms_login_url,
            }
        orchestrator, http_clients = _build_user_orchestrator(
            graph_token=graph_token,
            sf_session_token=sf_token,
            ss_session_token=_setup_result["ss_token"],
            urls=_setup_result,
        )
        _sessions[sid] = UserSession(
            agent_session=session, orchestrator=orchestrator,
            graph_token=graph_token, sf_token=sf_token,
            ready=True, http_clients=http_clients,
        )
        return {"session_id": sid, "ready": True}

    # Need full OAuth — start with Microsoft login
    _sessions[sid] = UserSession(agent_session=session, orchestrator=None)
    ms_login_url = f"/auth/microsoft/login?session_id={sid}"
    return {
        "session_id": sid,
        "auth_required": ["microsoft", "salesforce"],
        "ms_login_url": ms_login_url,
    }


@app.delete("/api/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str):
    session = _sessions.pop(session_id, None)
    if session:
        for client in session.http_clients:
            try:
                await client.aclose()
            except Exception:
                pass


@app.get("/api/sessions/{session_id}/validate")
async def validate_session(session_id: str):
    session = _sessions.get(session_id)
    if not session or not session.ready:
        raise HTTPException(404)
    valid = await _validate_tokens(session.graph_token, session.sf_token)
    if not valid["graph_valid"] or not valid["sf_valid"]:
        raise HTTPException(401, detail=valid)
    return {"valid": True}


@app.get("/auth/microsoft/login")
async def ms_auth_login(session_id: str):
    if session_id not in _sessions:
        raise HTTPException(404, detail="Session not found")

    msal_app = msal.ConfidentialClientApplication(
        _azure_cfg["clientId"],
        authority=f"https://login.microsoftonline.com/{_azure_cfg['tenantId']}",
        client_credential=_azure_cfg["clientSecret"],
    )
    state = f"{secrets.token_urlsafe(16)}:{session_id}"
    flow = msal_app.initiate_auth_code_flow(
        scopes=_azure_cfg["scopes"],
        redirect_uri=_MS_CALLBACK_URL,
        state=state,
    )
    if "auth_uri" not in flow:
        raise HTTPException(500, detail=f"MSAL flow init failed: {flow}")

    _ms_pending_flows[state] = {"flow": flow, "session_id": session_id}
    return RedirectResponse(url=flow["auth_uri"])


@app.get("/auth/microsoft/callback")
async def ms_auth_callback(request: Request):
    params = dict(request.query_params)
    state = params.get("state", "")

    pending = _ms_pending_flows.pop(state, None)
    if not pending:
        raise HTTPException(400, detail="Invalid or expired Microsoft OAuth state")

    session_id = pending["session_id"]
    user_session = _sessions.get(session_id)
    if not user_session:
        raise HTTPException(404, detail="Session not found")

    msal_app = msal.ConfidentialClientApplication(
        _azure_cfg["clientId"],
        authority=f"https://login.microsoftonline.com/{_azure_cfg['tenantId']}",
        client_credential=_azure_cfg["clientSecret"],
    )
    result = msal_app.acquire_token_by_auth_code_flow(pending["flow"], params)
    if "access_token" not in result:
        raise HTTPException(401, detail=f"Microsoft auth failed: {result.get('error_description', 'unknown')}")

    user_session.graph_token = result["access_token"]

    # Redirect directly to Salesforce login (second step)
    # Pass our own callback URL so the SF MCP server redirects back here,
    # not to its hardcoded UI_BASE_URL (which may point to a different deployment).
    sf_mcp_url = _setup_result.get("sf_url", "http://localhost:8001/mcp")
    parsed = urlparse(sf_mcp_url)
    sf_auth_base = f"{parsed.scheme}://{parsed.netloc}"
    my_callback = quote(f"{_UI_SELF_BASE}/auth/salesforce/callback", safe="")
    return RedirectResponse(
        url=f"{sf_auth_base}/auth/salesforce/login?session_id={session_id}&callback_url={my_callback}"
    )


@app.get("/auth/salesforce/callback")
async def sf_auth_callback(session_id: str, sf_token: str):
    user_session = _sessions.get(session_id)
    if not user_session:
        raise HTTPException(404, detail="Session not found")

    graph_token = user_session.graph_token
    if not graph_token:
        raise HTTPException(400, detail="Microsoft OAuth not completed — no graph_token in session")

    orchestrator, http_clients = _build_user_orchestrator(
        graph_token=graph_token,
        sf_session_token=sf_token,
        ss_session_token=_setup_result["ss_token"],
        urls=_setup_result,
    )
    user_session.orchestrator = orchestrator
    user_session.sf_token = sf_token
    user_session.ready = True
    user_session.http_clients = http_clients

    return RedirectResponse(url=f"/?auth=done&sf_token={sf_token}&graph_token={graph_token}")


class ChatRequest(BaseModel):
    session_id: str
    message: str


@app.post("/api/chat")
async def chat(body: ChatRequest):
    session_wrapper = _sessions.get(body.session_id)
    if session_wrapper is None:
        raise HTTPException(404, detail="Session not found — create one first via POST /api/sessions")
    if not session_wrapper.ready:
        raise HTTPException(425, detail="Session auth not complete — visit sf_login_url first")

    async def generate():
        try:
            start_trace(body.message)
            async for event in session_wrapper.orchestrator.run_sse(
                body.message, session=session_wrapper.agent_session
            ):
                yield _sse(event)
        except Exception as exc:
            logging.getLogger("ui").error("Chat error: %s", exc, exc_info=True)
            yield _sse({"type": "error", "message": str(exc)})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, default=str)}\n\n"


# ── Sync setup ────────────────────────────────────────────────────────────────


def _setup_sync() -> dict:
    """Config read + subprocess startup (blocking). No shared MS auth — each user authenticates via OAuth."""
    import pathlib
    import time as _time

    config = configparser.ConfigParser()
    config.read(["config.cfg"])
    azure = config["azure"]
    sf = config["salesforce"]
    ss = config["smartsales"] if config.has_section("smartsales") else {}
    graphrag_cfg = config["graphrag"] if config.has_section("graphrag") else {}

    # Store Azure config for per-user MSAL flows (used by /auth/microsoft/* endpoints)
    _azure_cfg.update({
        "clientId":     azure["clientId"],
        "tenantId":     azure["tenantId"],
        "clientSecret": azure.get("clientSecret", os.environ.get("CLIENT_SECRET", "")),
        "scopes":       azure["graphUserScopes"].split(" "),
    })

    if graphrag_cfg.get("auto_index", "false").lower() == "true":
        auto_index_if_stale(pathlib.Path("graph/graphrag"))

    mcp_url = azure.get("mcpServerUrl", "http://localhost:8000/mcp")
    log.info(f"[mcp_url_graph] {mcp_url}")
    parsed = urlparse(mcp_url)
    server_env = {**os.environ, "MCP_RESOURCE_URI": f"{parsed.scheme}://{parsed.netloc}"}
    if _is_local_url(mcp_url):
        _procs.append(_start_graph_mcp_server(server_env, mcp_url))

    sf_url = sf.get("mcpServerUrl", "http://localhost:8001/mcp")
    log.info(f"[mcp_url_salesforce] {sf_url}")
    sf_parsed = urlparse(sf_url)
    sf_env = {**os.environ, "MCP_RESOURCE_URI": f"{sf_parsed.scheme}://{sf_parsed.netloc}"}
    if _is_local_url(sf_url):
        _procs.append(_start_salesforce_mcp_server(sf_env, sf_url))

    ss_url = ss.get("mcpServerUrl", "http://localhost:8002/mcp")
    log.info(f"[mcp_url_smartsales] {ss_url}")
    _t2 = _time.monotonic()
    ss_parsed = urlparse(ss_url)
    ss_env = {**os.environ, "MCP_RESOURCE_URI": f"{ss_parsed.scheme}://{ss_parsed.netloc}"}
    if _is_local_url(ss_url):
        _procs.append(_start_smartsales_mcp_server(ss_env, ss_url))
    ss_token = _resolve_ss_session(ss_url)
    log.info(f"[smartsales] session in {_time.monotonic() - _t2:.1f}s")

    return {
        "graph_url": mcp_url,
        "sf_url":    sf_url,
        "ss_token":  ss_token, "ss_url": ss_url,
    }


# ── Entry point ───────────────────────────────────────────────────────────────


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("asyncio", "httpx", "httpcore", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    try:
        _setup_result.update(_setup_sync())
    except Exception as exc:
        print(f"Setup failed: {exc}", file=sys.stderr)
        sys.exit(1)

    uvicorn.run(app, host="0.0.0.0", port=8090, log_level="warning")


if __name__ == "__main__":
    main()

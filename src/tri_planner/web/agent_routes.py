"""Where an agent connects: ``POST /mcp``, over MCP (Streamable HTTP, without sessions), and the tokens for it in
Settings (`agent_access.py`). What it can read and change is in `agent_tools.py`.

The address answers nothing without a token, 404 while there is none, and, with "Only answer from your home network or
VPN" on, 404 to any other address. Each token has its own server: the one that only reads doesn't have the tools that
change the plan. A wrong token counts towards a limit per address (`calendar_feed.RateLimit`).
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from ..replanning.proposals import Proposals
from ..sending.calendar_feed import RateLimit, client_address, is_private, trusted_proxies
from . import agent_access as access
from .agent_tools import server
from .site import Site

SETTINGS = "/settings/connections/agents"
MAX_BODY_BYTES = 1024 * 1024
WRONG_TOKENS = 20


def _in_background(run: Callable, *args: object) -> None:
    threading.Thread(target=run, args=args, name="replan-for-agent", daemon=True).start()


class Agents:
    """The address itself, an ASGI app: who is asking is settled here, the rest is the MCP server's."""

    def __init__(self, site: Site) -> None:
        self.site = site
        self.proxies = trusted_proxies()
        self.wrong = RateLimit(site.now, limit=WRONG_TOKENS)
        self.later: Callable = _in_background
        self.proposals = Proposals()
        self._servers: dict[access.Scope, ASGIApp] = {}

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Both servers, while the app is up."""
        async with AsyncExitStack() as stack:
            for scope in access.Scope:
                made = server(self.site, scope, self.proposals, lambda *a: self.later(*a))
                # The token is what protects it from a page in a browser: the Host header may be any the athlete uses.
                self._servers[scope] = made.streamable_http_app(
                    streamable_http_path=access.PATH,
                    json_response=True,
                    stateless_http=True,
                    max_request_body_size=MAX_BODY_BYTES,
                    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
                )
                await stack.enter_async_context(made.session_manager.run())
            try:
                yield
            finally:
                self._servers.clear()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        answer = self._answer(Request(scope, receive))
        await answer(scope, receive, send)

    def _answer(self, request: Request) -> ASGIApp:
        store, now = self.site.store, self.site.now()
        client = client_address(request.client.host if request.client else None, request.headers, self.proxies)
        if not access.tokens(store) or (access.private_only(store) and not is_private(client)):
            return PlainTextResponse("Not Found", status_code=404)
        header = request.headers.get("authorization", "")
        given = header[7:].strip() if header.lower().startswith("bearer ") else None
        allowed = access.check(store, given)
        if allowed is None:
            if given and not self.wrong.allow(str(client) if client else "?"):
                return PlainTextResponse("Too Many Requests", status_code=429, headers={"Retry-After": "600"})
            return PlainTextResponse(
                "Send a token from Settings, Connections, Agents as Authorization: Bearer <token>.",
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        if request.method != "POST":
            return PlainTextResponse("Method Not Allowed", status_code=405, headers={"Allow": "POST"})
        found = self._servers.get(allowed)
        if found is None:
            return PlainTextResponse("Starting", status_code=503, headers={"Retry-After": "5"})
        access.used(store, allowed, now)
        return found


def address(request: Request) -> str:
    """The address to give an agent, as this request reached the app (through a proxy too)."""
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() or request.url.scheme
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip() or request.headers.get("host", "")
    return f"{proto}://{host}{access.PATH}"


def install(app: FastAPI, site: Site) -> None:
    access.ensure_tables(site.store)
    app.state.agents = agents = Agents(site)
    app.state.auth.open_prefixes.append(access.PATH)
    app.router.routes.append(Route(access.PATH, endpoint=agents, include_in_schema=False))
    made = access.TokenRequests()

    def view(request: Request) -> access.View:
        """What the Agents page and its row on Connections show."""
        now = site.now()
        shown = made.shown(site.store, request.query_params.get("agent_token"), now)
        return access.view(site.store, address(request), now, site.store.settings().zone(), shown)

    app.state.agents_view = view

    def scope_of(name: str) -> access.Scope:
        try:
            return access.Scope(name)
        except ValueError:
            raise HTTPException(404, "No such token.") from None

    @app.post("/settings/agents/private")
    async def agents_private(request: Request):
        form = await request.form()
        access.set_private_only(site.store, form.get("private_only") == "on")
        return RedirectResponse(SETTINGS, status_code=303)

    @app.post("/settings/agents/{name}/token")
    async def new_agent_token(request: Request, name: str):
        form = await request.form()
        shown_as = made.create(site.store, scope_of(name), str(form.get("request") or ""), site.now())
        return RedirectResponse(f"{SETTINGS}?agent_token={shown_as}", status_code=303)

    @app.post("/settings/agents/{name}/revoke")
    def revoke_agent_token(name: str):
        access.revoke(site.store, scope_of(name))
        return RedirectResponse(SETTINGS, status_code=303)

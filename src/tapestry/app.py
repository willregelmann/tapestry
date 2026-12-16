"""The server's web application: the OAuth endpoints and sign-in pages (`tapestry.signin`), the tools
at /mcp for any MCP host, the hooks' API at /v1, and the viewer at / and /api (`tapestry.server`).

Everything here translates HTTP onto `Server` and `Registry`, which hold the rules. Their work is
synchronous and each mind is used by one request at a time, so it runs in worker threads.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from typing import Any, Container
from urllib.parse import urlsplit

import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent
from mcp_types import Tool as MCPTool
from opentelemetry import propagate, trace
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from tapestry import tools, viewer
from tapestry.server import Server
from tapestry.signin import SCOPE, SESSION_COOKIE, Approvals, GitHub, Pages, cookies

logger = logging.getLogger("tapestry.server")
tracer = trace.get_tracer("tapestry.server")

# What a host that reaches only the tools is told in place of `guide.GUIDE`: it is shown nothing
# before a prompt, and nothing is drawn from its conversations.
INSTRUCTIONS = """\
You have long-term memory, tapestry, reached only through these tools. It keeps facts, not \
conversations. Nothing from it is shown to you unless you recall it, and nothing is drawn from \
this conversation afterwards: recall when an answer could depend on what you know about the user \
or their work, and note what is worth keeping, such as something the user asks you to remember or \
a correction to something you recalled.

Forgetting is complete and can't be undone, so before anything is forgotten, show the user \
what would go and wait for them to confirm."""


class Tools(MCPServer):
    """The agent's tools for an MCP host that connects here directly (docs/interfaces/TOOLS.md).
    They are declared by the JSON schemas every host shares (`tools.SCHEMAS`), which the SDK's
    decorator can't take, so listing, checking and calling are answered from those. Such a host
    shows Tapestry no session, so the topics it opens stay open for its key."""

    def __init__(self, server: Server, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.server = server
        self.schemas = {t["name"]: t for t in tools.SCHEMAS}

    async def list_tools(self) -> list[MCPTool]:
        return [MCPTool(name=t["name"], description=t["description"], input_schema=t["parameters"])
                for t in self.schemas.values()]

    def _tool_input_schema(self, name: str) -> dict[str, Any] | None:
        return (self.schemas.get(name) or {}).get("parameters")

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None) -> CallToolResult:
        token = get_access_token()
        key = self.server.registry.key(token.subject or "") if token else None
        if key is None:
            text = json.dumps({"error": "this connection's key has been revoked; nothing was searched or saved"})
        else:
            code, out = await run_in_threadpool(self.server.handle_key, key, "tool",
                                                {"conversation": key["id"], "name": name, "arguments": arguments})
            text = out["text"] if code == 200 else json.dumps({"error": f"{out['error']}; nothing was changed"})
        return CallToolResult(content=[TextContent(type="text", text=text)])


def create_app(server: Server, base_url: str, github: GitHub, allowed: Container[int]) -> Starlette:
    base_url = base_url.rstrip("/")
    resource = f"{base_url}/mcp"
    registry = server.registry
    auth = AuthSettings(issuer_url=base_url, resource_server_url=resource, validate_token_resource=True,
                        client_registration_options=ClientRegistrationOptions(
                            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
                        revocation_options=RevocationOptions(enabled=True), required_scopes=[SCOPE])
    mcp = Tools(server, name="tapestry", instructions=INSTRUCTIONS,
                auth_server_provider=Approvals(registry, base_url, resource), auth=auth)
    pages = Pages(registry, github, allowed, base_url, draws=lambda: server.drawer is not None)
    for path, methods, handler in (("/signin", ["GET"], pages.start),
                                   ("/signin/github", ["GET"], pages.github_returned),
                                   ("/signout", ["POST"], pages.sign_out),
                                   ("/approve", ["GET"], pages.approval),
                                   ("/approve", ["POST"], pages.decide)):
        mcp.custom_route(path, methods)(handler)

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    async def page(request: Request) -> Response:
        return HTMLResponse(viewer.page(), headers=viewer.headers())

    async def view(request: Request) -> Response:
        """The viewer's JSON. A change is refused unless it comes from this server's own page."""
        body: dict = {}
        if request.method == "POST":
            if not pages.same_site(request.headers.get("origin")):
                return _json(403, {"error": "only this server's own pages change a mind; nothing was changed"})
            try:
                body = json.loads(await request.body() or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("a request's body is a JSON object")
            except ValueError as e:
                return _json(400, {"error": f"{e}; nothing was changed"})
        session = cookies(request.headers.get("cookie")).get(SESSION_COOKIE)
        try:
            code, out = await run_in_threadpool(server.view, session, request.method, request.url.path,
                                                dict(request.query_params), body)
        except Exception as e:
            logger.exception("viewer request %s failed", request.url.path)
            code, out = 500, {"error": f"the mind couldn't be read ({type(e).__name__}: {e}); nothing was changed"}
        return _json(code, out)

    async def hook(request: Request) -> Response:
        """One of the hooks' requests, with an access token as the bearer."""
        try:
            body = json.loads(await request.body() or b"{}")
            if not isinstance(body, dict):
                raise ValueError("a request's body is a JSON object")
        except ValueError as e:
            return _json(400, {"error": f"{e}; nothing was changed"})
        auth = request.headers.get("authorization") or ""
        token = auth[7:] if auth.startswith("Bearer ") else None
        try:
            code, out = await run_in_threadpool(server.handle, token, request.path_params["what"], body)
        except Exception as e:
            logger.exception("request %s failed", request.url.path)
            code, out = 500, {"error": f"{type(e).__name__}: {e}; nothing was changed"}
        return _json(code, out)

    mcp.custom_route("/v1/health", ["GET"])(health)
    mcp.custom_route("/v1/{what}", ["POST"])(hook)
    mcp.custom_route("/", ["GET"])(page)
    mcp.custom_route("/api/{rest:path}", ["GET", "POST"])(view)
    host = urlsplit(base_url).netloc
    app = mcp.streamable_http_app(transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=[host], allowed_origins=[base_url]))
    return _observed(app)


def _json(code: int, out: dict) -> Response:
    return JSONResponse(out, status_code=code, headers=viewer.headers())


def _observed(app):
    """Each request is one span, continuing the trace the edge started, and one log line with its
    method, path, status and duration. Neither records the query: a sign-in's code travels there."""
    async def observed(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        method, path, status = scope["method"], scope["path"], {}

        async def sending(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)
        edge = propagate.extract({k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]})
        started = time.monotonic()
        with tracer.start_as_current_span(f"{method} {path}", context=edge, kind=trace.SpanKind.SERVER,
                                          attributes={"http.request.method": method, "url.path": path}) as span:
            try:
                await app(scope, receive, sending)
            finally:
                code = status.get("code")
                if code is not None:
                    span.set_attribute("http.response.status_code", code)
                if code is None or code >= 500:
                    span.set_status(trace.StatusCode.ERROR)
                logger.info("%s %s %s", method, path, code or "-", extra={
                    "method": method, "path": path, "status": code,
                    "duration_ms": round((time.monotonic() - started) * 1000, 1)})
    return observed


class JsonLines(logging.Formatter):
    """Each record as one line of JSON, the form Railway reads a log's level, message and attributes
    from, with the trace and span it was written in."""

    PLAIN = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        line = {"time": dt.datetime.fromtimestamp(record.created, dt.timezone.utc).isoformat(timespec="milliseconds"),
                "level": record.levelname.lower(), "logger": record.name, "message": record.getMessage()}
        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            line["trace_id"], line["span_id"] = f"{context.trace_id:032x}", f"{context.span_id:016x}"
        line.update((k, v) for k, v in vars(record).items() if k not in self.PLAIN)
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        return json.dumps(line, default=str)


def export_traces() -> str | None:
    """Send spans over OTLP to the endpoint OpenTelemetry's own variables name, and say where; None
    when OTEL_EXPORTER_OTLP_ENDPOINT names none, and then spans go nowhere."""
    if not (endpoint := os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")):
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    provider = TracerProvider(resource=Resource.create())
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return endpoint


def listen(app, host: str, port: int) -> uvicorn.Server:
    """No access log of uvicorn's own: it would record sign-in codes from query strings."""
    return uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=True, forwarded_allow_ips="*",
                                         log_config=None, access_log=False))

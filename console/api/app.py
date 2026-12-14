"""The console application.

    uvicorn console.api.app:app --host 127.0.0.1 --port 8787      (make console)

Guard rails that live here rather than in convention:

* The app refuses requests whose Host header is not a loopback name, AND requests whose peer
  address is not loopback, so a mis-set `--host` does not quietly publish the console: a LAN
  client that forges `Host: 127.0.0.1` is still refused (QC S-08). It sends nothing anywhere.
* Requests to /api/ that a browser marks as coming from another site are refused, reads included
  (writes also check Origin), and every response carries anti-framing and content-type headers and
  a Content-Security-Policy (QC S-09, S-10).
* The review-in-progress acknowledgement is a POST (`/api/ack`), so another site cannot forge
  one, and it is bound to the client that posted it (an HttpOnly, SameSite=Strict cookie holding a
  random token), so another browser or local page cannot borrow it; see `audit.require_ack`.
* Requests that carry proxy forwarding headers (`X-Forwarded-For`, `Forwarded`, ...) are refused:
  the console is never behind a proxy, and behind one the peer check would only see the proxy
  (QC R-S-11). One opt-in exception: with `CONSOLE_TAILNET_HOST` set, `tailscale serve` on this
  machine may relay requests whose Host is exactly that tailnet name. The peer must still be
  loopback (tailscaled connects from 127.0.0.1), so a LAN client is refused as before; plain
  loopback requests still may not carry forwarding headers.
* Every ClickHouse failure becomes a structured JSON error; the front end keeps rendering.
* The built front end is served from console/web/dist with an index.html fallback so every
  view state in the URL is deep-linkable.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool

from console.api import audit, autochain, db, jobs, memo
from console.api.deps import Ds
from console.api.routers import ROUTERS
from console.api.settings import ConsoleSettings

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Starlette's TestClient reports this name as the peer. It is not an address, so no socket peer can
# carry it; every real client is checked as an IP address.
TEST_PEER = "testclient"
# Opt-in, for the container image only (docker/entrypoint.sh): peer addresses treated as loopback.
# A port that compose publishes on the host's 127.0.0.1 reaches the container from the bridge gateway,
# so the entrypoint puts that one address here. Empty (the default): only real loopback peers.
# Comma-separated addresses or CIDRs. Fails closed: an entry that does not parse, or a network wider
# than /16 (IPv4) or /64 (IPv6), is ignored, never widened.
MIN_TRUSTED_PREFIX = {4: 16, 6: 64}


def parse_trusted_peers(value: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    nets = []
    for item in (value or "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            continue
        if net.prefixlen < MIN_TRUSTED_PREFIX[net.version]:
            continue
        nets.append(net)
    return tuple(nets)


TRUSTED_PEERS = parse_trusted_peers(os.environ.get("CONSOLE_TRUSTED_PEERS", ""))
HOST_RE = re.compile(r"^(?P<name>\[[0-9A-Fa-f:.]+\]|[^:\[\]]+)(?::(?P<port>[0-9]{1,5}))?$")


FORWARDING_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host", "x-forwarded-proto")


def host_name(header: str | None) -> str:
    """The name part of a Host header, '' when the header is not `name[:port]` with a numeric port
    between 1 and 65535."""
    m = HOST_RE.match(header or "")
    if not m:
        return ""
    if m.group("port") is not None and not 0 < int(m.group("port")) <= 65535:
        return ""
    return m.group("name")


def peer_is_loopback(request: Request) -> bool:
    host = request.client.host if request.client else ""
    if host == TEST_PEER:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback or any(addr in net for net in TRUSTED_PEERS)


def from_browser(request: Request) -> bool:
    """A browser marks its requests (Sec-Fetch-*, and a `Mozilla/` user agent since the 1990s)."""
    h = request.headers
    return any(k in h for k in ("sec-fetch-site", "sec-fetch-mode", "sec-fetch-dest")) or "mozilla/" in h.get("user-agent", "").lower()


_csp_cache: dict[str, tuple[float, str]] = {}


def inline_script_hashes(dist: Path) -> list[str]:
    """CSP hashes of the inline scripts in the built index.html (the theme bootstrap), recomputed
    when the file changes, so the policy needs no 'unsafe-inline' for scripts."""
    index = dist / "index.html"
    try:
        mtime = index.stat().st_mtime
    except OSError:
        return []
    hit = _csp_cache.get(str(index))
    if hit and hit[0] == mtime:
        return hit[1].split() if hit[1] else []
    html = index.read_text(encoding="utf-8", errors="replace")
    hashes = [f"'sha256-{base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()}'"
              for attrs, body in re.findall(r"<script(?P<a>[^>]*)>(?P<b>.*?)</script>", html, re.S | re.I)
              if "src=" not in attrs.lower() and body.strip()]
    _csp_cache[str(index)] = (mtime, " ".join(hashes))
    return hashes


def security_headers(dist: Path) -> dict[str, str]:
    script_src = " ".join(["'self'", *inline_script_hashes(dist)])
    csp = ("default-src 'self'; "
           f"script-src {script_src}; "
           "style-src 'self' 'unsafe-inline'; "  # React style props and the SQL editor's injected styles
           "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
           "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
    return {
        "Content-Security-Policy": csp,
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
    }


class AckBody(BaseModel):
    """`{"acknowledge": true}` records the acknowledgement; false withdraws it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    acknowledge: StrictBool


def cross_site(request: Request) -> str:
    """Why a state-changing request is refused as cross-site ('' when it is not).

    A browser sends `Sec-Fetch-Site` and, on writes, `Origin`. Either one saying the request did
    not come from this console's own page is enough. Clients that send neither (curl, tests) are
    not browsers and cannot be driven by another site.
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None and site.lower() not in ("same-origin", "none"):
        return f"Sec-Fetch-Site is {site}"
    origin = request.headers.get("origin")
    if origin is None:
        return ""
    host = request.headers.get("host") or ""
    if origin.lower() not in (f"http://{host}".lower(), f"https://{host}".lower()):
        return "Origin is not this console"
    return ""


def create_app(settings: ConsoleSettings | None = None) -> FastAPI:
    settings = settings or ConsoleSettings()

    @asynccontextmanager
    async def lifespan(app_: FastAPI):
        # Jobs an earlier console process started keep running (they are detached): follow them again.
        app_.state.jobs.reattach()
        # A launch that ended while no console was following it starts its after-run pipeline now.
        autochain.catch_up_in_background(settings, app_.state.jobs)
        yield
        db.POOL.close()

    app = FastAPI(title="When the Score Lies: console", version="0.1.0", docs_url=None,  # the docs UI loads its script from a CDN; the schema is at /api/openapi.json
                  openapi_url="/api/openapi.json", redoc_url=None, lifespan=lifespan)
    app.state.settings = settings
    app.state.jobs = jobs.Manager(settings)
    autochain.attach(app.state.jobs, settings)  # before reattach(): a launch it finishes is chained too
    memo.clear()  # a new app starts with nothing remembered

    tailnet_host = settings.tailnet_host

    def guard(request: Request) -> Response | None:
        name = host_name(request.headers.get("host")).lower()
        via_tailnet = bool(tailnet_host) and name == tailnet_host
        if name not in LOOPBACK_HOSTS and not via_tailnet:
            return JSONResponse({"detail": "the console is local only (127.0.0.1)"}, status_code=403)
        if not via_tailnet and any(h in request.headers for h in FORWARDING_HEADERS):
            return JSONResponse({"detail": "the console is local only: requests relayed by a proxy are refused"},
                                status_code=403)
        if not peer_is_loopback(request):
            return JSONResponse({"detail": "the console is local only: requests from another machine are refused"},
                                status_code=403)
        # Writes check Sec-Fetch-Site and Origin; reads of /api/ check them too, so another site can
        # neither forge an audit row with a GET nor pull an API response into its page.
        if request.method not in SAFE_METHODS or request.url.path.startswith("/api/"):
            why = cross_site(request)
            if why:
                return JSONResponse({"detail": f"cross-site request refused ({why})"}, status_code=403)
        return None

    # Compress JSON, JS and CSS above 1 kB (the tailnet pays for raw sizes otherwise). Registered
    # BEFORE the guard below, so it sits inside it: it sees each route's whole response (and can leave
    # small ones alone), and the guard's refusals and headers are untouched. No route streams (job
    # output is polled); Starlette leaves text/event-stream alone in any case.
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def loopback_only(request: Request, call_next):
        response = guard(request)
        if response is None:
            token = audit.FROM_BROWSER.set(from_browser(request))
            ack_token = audit.ACK_TOKEN.set(audit.valid_token(request.cookies.get(audit.ACK_COOKIE)))
            try:
                response = await call_next(request)
            finally:
                audit.ACK_TOKEN.reset(ack_token)
                audit.FROM_BROWSER.reset(token)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        for name, value in security_headers(settings.web_dist).items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError):
        # The submitted values are not echoed back: a lone surrogate in a field cannot be encoded as
        # UTF-8 (it would turn a 422 into a 500), and a refusal need not repeat what was sent.
        errors = [{k: v for k, v in err.items() if k in ("type", "loc", "msg")} for err in exc.errors()]
        return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)

    @app.exception_handler(db.ChUnavailable)
    async def ch_unavailable(_: Request, exc: db.ChUnavailable):
        return JSONResponse({"error": {"kind": "clickhouse_unreachable", "message": str(exc)}}, status_code=503)

    @app.exception_handler(db.ChQueryError)
    async def ch_query_error(_: Request, exc: db.ChQueryError):
        return JSONResponse({"error": {"kind": "clickhouse_error", **exc.as_dict()}}, status_code=502)

    @app.exception_handler(audit.ReviewInProgress)
    async def review_in_progress(_: Request, exc: audit.ReviewInProgress):
        return JSONResponse({"error": {"kind": "review_in_progress", "message": str(exc), "sets": exc.sets}}, status_code=409)

    for router in ROUTERS:
        app.include_router(router)

    @app.post("/api/ack", tags=["audit"])
    def post_ack(body: AckBody, ds: Ds, request: Request, response: Response) -> dict[str, Any]:
        """Record (or withdraw) THIS client's acknowledgement that a blind review of this dataset is
        incomplete.

        Written to ops.audit_log as `unblinded_ack` before it counts; 503 when it cannot be written.
        A browser must call this before its `ack=true` reads are served (QC S-10). The response sets
        the `console_ack` cookie (HttpOnly, SameSite=Strict, path /api): a random token that binds
        the acknowledgement to this client, so no other browser or local page is served under it
        (QC R-S-03). `{"acknowledge": false}` ends it for this client (the Review page sends it)."""
        token = audit.valid_token(request.cookies.get(audit.ACK_COOKIE))
        if not body.acknowledge:
            held = audit.withdraw_ack(ds.prefix, token)
            return {"acknowledged": False, "withdrawn": held, "review_incomplete": []}
        token = token or audit.new_token()
        hit = audit.record_ack(ds.prefix, token)
        if hit:
            response.set_cookie(audit.ACK_COOKIE, token, max_age=int(audit.ACK_TTL_S), path="/api", httponly=True,
                                samesite="strict")
        return {"acknowledged": True, "recorded": bool(hit), "review_incomplete": hit, "actor": audit.ACTOR}

    @app.get("/api/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str):
        raise HTTPException(status_code=404, detail=f"no such endpoint: /api/{rest}")

    dist: Path = settings.web_dist

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if not (dist / "index.html").is_file():
            return PlainTextResponse("The console front end is not built. Run `make console-build`.", status_code=503)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(dist.resolve()):
            headers = {"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else {}
            return FileResponse(candidate, headers=headers)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-store"})

    return app


app = create_app()

import re
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

LOCAL_AUTHORITY = re.compile(r"(localhost|127\.0\.0\.1)(?::([0-9]{1,5}))?", re.ASCII | re.IGNORECASE)
DEFAULT_PORT = {"http": 80, "https": 443}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
Origin = tuple[str, str, int]


def local_origin(scheme: str, authority: str) -> Origin | None:
    match = LOCAL_AUTHORITY.fullmatch(authority)
    if match is None or scheme not in DEFAULT_PORT:
        return None
    host, raw_port = match.groups()
    port = int(raw_port) if raw_port else DEFAULT_PORT[scheme]
    if not 1 <= port <= 65535:
        return None
    return scheme, host.lower(), port


def same_browser_origin(headers: Headers, target: Origin) -> bool:
    metadata = headers.getlist("sec-fetch-site")
    if metadata and metadata != ["same-origin"]:
        return False
    origins = headers.getlist("origin")
    if origins:
        if len(origins) != 1:
            return False
        scheme, _, authority = origins[0].partition("://")
        return local_origin(scheme, authority) == target
    referrers = headers.getlist("referer")
    if not referrers:
        # Existing command-line clients can omit browser headers.
        return True
    if len(referrers) != 1 or any(
        ord(char) <= 32 or char == "\\" or ord(char) == 127 for char in referrers[0]
    ):
        return False
    try:
        referrer = urlsplit(referrers[0])
    except ValueError:
        return False
    return local_origin(referrer.scheme, referrer.netloc) == target


class LocalHTTPMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            hosts = headers.getlist("host")
            target = local_origin(scope.get("scheme", "http"), hosts[0]) if len(hosts) == 1 else None
            if target is None:
                response = JSONResponse({"detail": "Invalid Host"}, status_code=400)
                await response(scope, receive, send)
                return
            if scope["method"] not in SAFE_METHODS and not same_browser_origin(headers, target):
                response = JSONResponse({"detail": "Request origin rejected"}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

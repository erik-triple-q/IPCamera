"""HTTP/WebSocket security headers, CSRF origin checks, rate limiting, and body caps."""

import posixpath
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

from fastapi import Request, Response, WebSocket

from ipcamera.delivery.schemas import parse_rtsp_url

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "worker-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "connect-src 'self' ws: wss:; "
    "font-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
_AUTH_HTML_PATHS = frozenset({"/", "/login", "/recordings", "/settings", "/info"})
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SINGLETON_ORIGIN_HEADERS = frozenset(
    {"sec-fetch-site", "origin", "referer", "host", "x-forwarded-host", "x-forwarded-proto"}
)
LOGIN_MAX_BODY_BYTES = 8 * 1024
WEBRTC_MAX_BODY_BYTES = 64 * 1024


class PayloadTooLargeError(Exception):
    """Raised when an HTTP request body exceeds the configured byte limit."""


def apply_security_headers(response: Response, path: str) -> None:
    """Attach security headers and CSP, plus no-store caching on auth HTML and API routes."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", CSP_POLICY)
    if path.startswith("/api/") or path in _AUTH_HTML_PATHS:
        response.headers.setdefault("Cache-Control", "no-store")


def _normalize_host_port(netloc: str, scheme: str = "") -> str:
    """Normalize host[:port] by lowercasing host and stripping default ports 80/443."""
    raw = netloc.strip()
    if not raw or "@" in raw:
        return ""
    try:
        parsed = urlsplit(f"//{raw}")
        port = parsed.port
    except ValueError:
        return ""
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return ""
    host = parsed.hostname
    if not host:
        return ""
    host_fmt = f"[{host}]" if ":" in host else host
    sch = scheme.strip().lower()
    if port is None:
        return host_fmt
    if (sch == "http" and port == 80) or (sch == "https" and port == 443):
        return host_fmt
    return f"{host_fmt}:{port}"


def _effective_request_host(
    headers: Mapping[str, str],
    fallback_host: str,
    default_scheme: str = "",
) -> str:
    """Return the normalized effective request host from proxy/Host headers or URL fallback."""
    forwarded = headers.get("x-forwarded-host", "")
    first_forwarded = forwarded.split(",")[0].strip()
    raw_host = first_forwarded or headers.get("host", "").strip() or fallback_host
    forwarded_proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    effective_scheme = forwarded_proto or default_scheme.strip().lower()
    return _normalize_host_port(raw_host, effective_scheme)


def is_same_origin_request(
    headers: Mapping[str, str],
    fallback_host: str,
    *,
    allow_none_fetch_site: bool = False,
    fallback_scheme: str = "",
) -> bool:
    """Validate Fetch Metadata, Origin, or Referer headers when present.

    Non-browser clients that omit all three headers are allowed.
    """
    lower: dict[str, str] = {}
    for raw_key, header_val in headers.items():
        key = raw_key.lower()
        if key in _SINGLETON_ORIGIN_HEADERS and key in lower:
            return False
        lower[key] = header_val

    fetch_site = lower.get("sec-fetch-site", "").strip().lower()
    if fetch_site:
        allowed = {"same-origin", "none"} if allow_none_fetch_site else {"same-origin"}
        if fetch_site not in allowed:
            return False

    forwarded_proto = lower.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    # Trust x-forwarded-proto over fallback_scheme for the single-hop Tailscale Serve proxy.
    if forwarded_proto in {"http", "https"}:
        expected_scheme = forwarded_proto
    else:
        norm_fallback_scheme = fallback_scheme.strip().lower()
        expected_scheme = norm_fallback_scheme if norm_fallback_scheme in {"http", "https"} else ""

    for header_name, reject_null in (("origin", True), ("referer", False)):
        raw_value = lower.get(header_name)
        if raw_value is None:
            continue
        clean_value = raw_value.strip()
        if not clean_value:
            return False
        if reject_null and clean_value.lower() == "null":
            if fetch_site == "same-origin":
                continue
            return False
        try:
            parsed = urlsplit(clean_value)
        except ValueError:
            return False
        parsed_scheme = parsed.scheme.lower()
        if parsed_scheme not in {"http", "https"}:
            return False
        if expected_scheme and parsed_scheme != expected_scheme:
            return False
        expected_host = _effective_request_host(lower, fallback_host, default_scheme=parsed_scheme)
        return bool(expected_host) and (
            _normalize_host_port(parsed.netloc, parsed_scheme) == expected_host
        )

    return True


def is_state_changing_method(method: str) -> bool:
    """Return True for HTTP methods that may mutate server state."""
    return method.upper() in _STATE_CHANGING_METHODS


def is_ws_origin_allowed(websocket: WebSocket) -> bool:
    """Validate Origin on browser WebSocket handshakes while allowing non-browser clients."""
    if "origin" not in websocket.headers:
        return True
    ws_scheme = websocket.url.scheme.lower()
    http_scheme = {"ws": "http", "wss": "https"}.get(ws_scheme, ws_scheme)
    return is_same_origin_request(
        websocket.headers,
        websocket.url.netloc,
        fallback_scheme=http_scheme,
    )


def is_public_static_path(path: str) -> bool:
    """Allow unauthenticated access to /static/offline.html and non-HTML static assets only."""
    if not path.startswith("/static/"):
        return False
    normalized = posixpath.normpath(path).lower()
    if not normalized.startswith("/static/"):
        return False
    if normalized == "/static/offline.html":
        return True
    return not normalized.endswith(".html")


async def read_limited_body(request: Request, max_bytes: int) -> bytes:
    """Read an HTTP request body up to max_bytes, raising PayloadTooLargeError if exceeded."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            declared = 0
        if declared > max_bytes:
            raise PayloadTooLargeError(f"Request body exceeds {max_bytes} bytes")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(f"Request body exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


class LoginRateLimiter:
    """Bounded in-memory sliding-window limiter for failed login attempts per IP."""

    def __init__(
        self,
        max_failures: int = 5,
        window_seconds: float = 300.0,
        max_tracked_ips: int = 4096,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._window_seconds = window_seconds
        self._max_tracked_ips = max_tracked_ips
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def _prune_ip(self, client_ip: str, now: float) -> deque[float] | None:
        bucket = self._failures.get(client_ip)
        if bucket is None:
            return None
        cutoff = now - self._window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            del self._failures[client_ip]
            return None
        return bucket

    def is_blocked(self, client_ip: str) -> bool:
        """Return True if client_ip has reached max_failures within the active window."""
        bucket = self._prune_ip(client_ip, self._clock())
        return bucket is not None and len(bucket) >= self._max_failures

    def record_failure(self, client_ip: str) -> None:
        """Record a failed login attempt for client_ip."""
        now = self._clock()
        bucket = self._prune_ip(client_ip, now)
        if bucket is None:
            if len(self._failures) >= self._max_tracked_ips:
                self._failures.popitem(last=False)
            bucket = deque(maxlen=self._max_failures)
            self._failures[client_ip] = bucket
        else:
            self._failures.move_to_end(client_ip)
        bucket.append(now)

    def reset(self, client_ip: str) -> None:
        """Clear recorded login failures for client_ip."""
        self._failures.pop(client_ip, None)


def same_camera_endpoint(existing_url: str, host: str, port: int, username: str) -> bool:
    """Return True if an RTSP target matches the existing camera host, port, and username."""
    try:
        existing_host, existing_port, _, existing_username, _ = parse_rtsp_url(existing_url)
    except ValueError:
        return False
    norm_existing = existing_host.strip().strip("[]").lower()
    norm_new = host.strip().strip("[]").lower()
    if not norm_existing or not norm_new:
        return False
    return norm_existing == norm_new and existing_port == port and existing_username == username


def same_http_origin(existing_url: str, new_url: str) -> bool:
    """Return True if two HTTP(S) URLs share the same scheme, host, and effective port."""
    try:
        first = urlsplit(existing_url.strip())
        second = urlsplit(new_url.strip())
    except ValueError:
        return False
    scheme_a = first.scheme.lower()
    scheme_b = second.scheme.lower()
    if scheme_a not in {"http", "https"} or scheme_a != scheme_b:
        return False
    host_a = (first.hostname or "").lower()
    host_b = (second.hostname or "").lower()
    if not host_a or host_a != host_b:
        return False
    try:
        port_a = first.port if first.port is not None else (443 if scheme_a == "https" else 80)
        port_b = second.port if second.port is not None else (443 if scheme_b == "https" else 80)
    except ValueError:
        return False
    return port_a == port_b


def same_smtp_endpoint(
    existing_host: str,
    existing_port: int,
    existing_username: str,
    host: str,
    port: int,
    username: str,
    *,
    existing_use_tls: bool = True,
    use_tls: bool = True,
) -> bool:
    """Return True if SMTP host, port, username match without downgrading TLS."""
    norm_existing = existing_host.strip().lower()
    norm_new = host.strip().lower()
    if not norm_existing or not norm_new:
        return False
    if existing_use_tls and not use_tls:
        return False
    return (
        norm_existing == norm_new
        and existing_port == port
        and existing_username.strip() == username.strip()
    )

"""SSRF network guard for validating outbound hosts and URLs."""

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

FORBIDDEN_LOOPBACK_PORTS: frozenset[int] = frozenset({1984, 8554})
_INVALID_HOST_CHARS: frozenset[str] = frozenset("@/\\?#")
_BLOCKED_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (ipaddress.IPv4Network("0.0.0.0/8"),)
_BLOCKED_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::/96"),
    ipaddress.IPv6Network("64:ff9b::/96"),
)

type HostResolver = Callable[[str, int], list[tuple[Any, ...]]]
type IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class OutboundTargetError(ValueError):
    """Raised when an outbound host or URL fails SSRF validation."""


def _has_whitespace_or_control(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _has_invalid_host_chars(host: str) -> bool:
    return _has_whitespace_or_control(host) or any(ch in _INVALID_HOST_CHARS for ch in host)


def is_ip_allowed(
    ip: IpAddress,
    port: int,
    allowed_loopback_ports: frozenset[int] = frozenset(),
) -> bool:
    """Return True when an IP and port are permitted for outbound connections.

    Blocks unspecified, link-local, multicast, ``0.0.0.0/8``, deprecated
    IPv4-compatible IPv6 (``::/96``), NAT64 (``64:ff9b::/96``), 6to4 addresses
    embedding blocked IPv4 targets, and loopback addresses (except explicitly
    allowlisted loopback ports, never including go2rtc ports). Private LAN,
    Tailscale CGNAT, RFC 5737 test ranges, and public IPs are allowed.
    """
    addr: IpAddress = (
        ip.ipv4_mapped
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None
        else ip
    )
    if addr.is_unspecified or addr.is_link_local or addr.is_multicast:
        return False
    if addr.is_loopback:
        return port in allowed_loopback_ports and port not in FORBIDDEN_LOOPBACK_PORTS
    if isinstance(addr, ipaddress.IPv4Address):
        return not any(addr in net for net in _BLOCKED_IPV4_NETWORKS)
    if any(addr in net for net in _BLOCKED_IPV6_NETWORKS):
        return False
    if addr.sixtofour is not None:
        return is_ip_allowed(addr.sixtofour, port, allowed_loopback_ports=frozenset())
    return True


async def validate_outbound_host(
    host: str,
    port: int,
    *,
    allowed_loopback_ports: frozenset[int] = frozenset(),
    resolver: HostResolver | None = None,
    allow_unresolved: bool = False,
) -> None:
    """Validate that a host (literal IP or DNS name) resolves only to allowed IPs.

    Note: this is a pre-flight check subject to DNS-rebinding TOCTOU unless the
    caller pins the resolved IP address at connect time.
    """
    if not (1 <= port <= 65535):
        msg = "Invalid outbound port"
        raise OutboundTargetError(msg)
    if not host or _has_invalid_host_chars(host):
        msg = "Invalid outbound host"
        raise OutboundTargetError(msg)

    is_bracketed = host.startswith("[") and host.endswith("]")
    clean = host[1:-1] if is_bracketed else host
    if not clean or "[" in clean or "]" in clean or clean.endswith("%"):
        msg = "Invalid outbound host"
        raise OutboundTargetError(msg)

    has_zone = "%" in clean
    ip_candidate = clean.split("%", 1)[0] if has_zone else clean
    if has_zone and (":" not in ip_candidate or clean.count("%") > 1):
        msg = "Invalid outbound host"
        raise OutboundTargetError(msg)

    literal_ip: IpAddress | None
    try:
        literal_ip = ipaddress.ip_address(ip_candidate)
    except ValueError:
        if is_bracketed or has_zone:
            msg = "Invalid outbound host"
            raise OutboundTargetError(msg) from None
        literal_ip = None

    if is_bracketed and not isinstance(literal_ip, ipaddress.IPv6Address):
        msg = "Bracketed host must be a valid IPv6 literal"
        raise OutboundTargetError(msg)

    if literal_ip is not None:
        if not is_ip_allowed(literal_ip, port, allowed_loopback_ports=allowed_loopback_ports):
            logger.warning("Blocked outbound connection to disallowed literal IP (port=%d)", port)
            msg = "Outbound target address is not allowed"
            raise OutboundTargetError(msg)
        return

    try:
        socket.inet_aton(clean)
    except OSError:
        pass
    else:
        msg = "Non-canonical IPv4 literal is not allowed"
        raise OutboundTargetError(msg)

    normalized_name = clean.lower().rstrip(".")
    if normalized_name == "localhost" or normalized_name.endswith(".localhost"):
        if not is_ip_allowed(
            ipaddress.IPv4Address("127.0.0.1"),
            port,
            allowed_loopback_ports=allowed_loopback_ports,
        ):
            logger.warning("Blocked outbound connection to localhost (port=%d)", port)
            msg = "Outbound target address is not allowed"
            raise OutboundTargetError(msg)
        return

    try:
        if resolver is not None:
            infos = resolver(clean, port)
        else:
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(clean, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        if allow_unresolved:
            return
        msg = "Could not resolve outbound host"
        raise OutboundTargetError(msg) from exc

    if not infos:
        msg = "Outbound host resolved to no addresses"
        raise OutboundTargetError(msg)

    for info in infos:
        raw_ip = str(info[4][0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            msg = "Outbound host resolved to an invalid IP address"
            raise OutboundTargetError(msg) from exc
        if not is_ip_allowed(resolved_ip, port, allowed_loopback_ports=allowed_loopback_ports):
            logger.warning("Blocked outbound connection to disallowed resolved IP (port=%d)", port)
            msg = "Outbound target address is not allowed"
            raise OutboundTargetError(msg)


async def validate_outbound_url(
    url: str,
    *,
    allowed_loopback_ports: frozenset[int] = frozenset(),
    resolver: HostResolver | None = None,
    allow_unresolved: bool = False,
) -> None:
    """Validate that an HTTP(S) URL targets only allowed outbound addresses.

    Note: this is a pre-flight check subject to DNS-rebinding TOCTOU unless the
    caller pins the resolved IP address at connect time.
    """
    if not url or _has_whitespace_or_control(url):
        msg = "Invalid outbound URL"
        raise OutboundTargetError(msg)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        msg = "Invalid outbound URL"
        raise OutboundTargetError(msg) from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        msg = f"Unsupported outbound URL scheme: {parsed.scheme!r}"
        raise OutboundTargetError(msg)
    if (
        "\\" in parsed.netloc
        or "@" in parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        msg = "Outbound URL must not contain userinfo or backslashes"
        raise OutboundTargetError(msg)
    host = parsed.hostname
    if not host:
        msg = "Outbound URL must include a hostname"
        raise OutboundTargetError(msg)
    if port is not None and not (1 <= port <= 65535):
        msg = "Invalid outbound port"
        raise OutboundTargetError(msg)

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    await validate_outbound_host(
        host,
        effective_port,
        allowed_loopback_ports=allowed_loopback_ports,
        resolver=resolver,
        allow_unresolved=allow_unresolved,
    )

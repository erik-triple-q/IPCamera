"""Tests for SSRF network guard and strict camera/notification input validation."""

import ipaddress
import socket
from typing import Any

import pytest
from pydantic import ValidationError

from ipcamera.delivery.schemas import (
    NotificationSettingsUpdateIn,
    SetupCameraCreateIn,
    SetupTestIn,
    build_rtsp_url,
)
from ipcamera.domain.models import Camera
from ipcamera.infrastructure.network_guard import (
    OutboundTargetError,
    is_ip_allowed,
    validate_outbound_host,
    validate_outbound_url,
)


def _addrinfo(ip: str, port: int = 0) -> tuple[Any, ...]:
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (ip, port))


@pytest.mark.parametrize(
    ("ip_str", "port", "allowlist", "expected"),
    [
        ("127.0.0.1", 8080, frozenset(), False),
        ("127.0.0.1", 8123, frozenset({8123}), True),
        ("127.0.0.1", 1984, frozenset({1984}), False),
        ("127.0.0.1", 8554, frozenset({8554}), False),
        ("::1", 8080, frozenset(), False),
        ("::ffff:127.0.0.1", 8080, frozenset(), False),
        ("0.0.0.0", 80, frozenset(), False),
        ("169.254.169.254", 80, frozenset(), False),
        ("fe80::1", 80, frozenset(), False),
        ("224.0.0.1", 80, frozenset(), False),
        ("0.1.2.3", 80, frozenset(), False),
        ("::ffff:169.254.169.254", 80, frozenset(), False),
        ("::7f00:1", 80, frozenset(), False),
        ("64:ff9b::127.0.0.1", 80, frozenset(), False),
        ("2002:7f00:0001::", 80, frozenset(), False),
        ("2002:7f00:0001::", 8123, frozenset({8123}), False),
        ("::1", 8123, frozenset({8123}), True),
        ("192.168.1.50", 554, frozenset(), True),
        ("100.64.0.10", 443, frozenset(), True),
        ("192.0.2.100", 554, frozenset(), True),
        ("93.184.216.34", 443, frozenset(), True),
    ],
)
def test_is_ip_allowed_matrix(
    ip_str: str,
    port: int,
    allowlist: frozenset[int],
    expected: bool,
) -> None:
    ip = ipaddress.ip_address(ip_str)
    assert is_ip_allowed(ip, port, allowed_loopback_ports=allowlist) is expected


async def test_validate_outbound_host_and_url_check_resolved_ips() -> None:
    def resolve_map(host: str, port: int) -> list[tuple[Any, ...]]:
        table = {
            "loop.local": [_addrinfo("127.0.0.1", port)],
            "evil.local": [_addrinfo("127.0.0.1", port)],
            "lan.local": [_addrinfo("192.168.1.25", port)],
            "hook.local": [_addrinfo("192.168.1.25", port)],
            "empty.local": [],
            "mixed.local": [
                _addrinfo("192.168.1.25", port),
                _addrinfo("127.0.0.1", port),
            ],
            "scoped.local": [_addrinfo("fe80::1%eth0", port)],
        }
        return table[host]

    # Rejects loopback resolved IP without leaking the resolved IP in the message
    with pytest.raises(OutboundTargetError) as loop_exc:
        await validate_outbound_host("loop.local", 8080, resolver=resolve_map)
    assert "127.0.0.1" not in str(loop_exc.value)

    # Rejects blocked literal IP without leaking it in the message
    with pytest.raises(OutboundTargetError) as lit_exc:
        await validate_outbound_host("127.0.0.1", 8080, resolver=resolve_map)
    assert "127.0.0.1" not in str(lit_exc.value)

    # Allows private LAN resolved IP
    await validate_outbound_host("lan.local", 554, resolver=resolve_map)

    # Rejects non-HTTP(S) URL schemes and authority-confusion / userinfo URLs
    for bad_url in (
        "file:///etc/passwd",
        "http://127.0.0.1\\@public.example/hook",
        "http://user:pass@public.example/hook",
        "http://evil.local\x85/hook",
        "http://evil.local:0/hook",
        "http://evil.local:65536/hook",
        "http://[invalid",
    ):
        with pytest.raises(OutboundTargetError):
            await validate_outbound_url(bad_url, resolver=resolve_map)

    # Rejects HTTP URL resolving to loopback
    with pytest.raises(OutboundTargetError):
        await validate_outbound_url("http://evil.local/hook", resolver=resolve_map)

    # Allows HTTPS URL resolving to private LAN IP
    await validate_outbound_url("https://hook.local/event", resolver=resolve_map)

    # Rejects empty DNS resolution
    with pytest.raises(OutboundTargetError):
        await validate_outbound_host("empty.local", 443, resolver=resolve_map)

    # Rejects invalid host characters, non-canonical IPv4 literals, and invalid brackets/zones
    for bad_host in (
        "",
        "user@192.168.1.10",
        "192.168.1.10/path",
        "192.168.1.10\\path",
        "192.168.1.10?x=1",
        "192.168.1.10#frag",
        "192.168.1.10 bad",
        "192.168.1.10\u00a0",
        "192.168.1.10\n",
        "192.168.1.10\x00",
        "192.168.1.10\x85",
        "192.168.1.1%evil",
        "192.168.1.1%x:y",
        "fe80::1%",
        "2130706433",
        "0177.0.0.1",
        "0x7f000001",
        "127.1",
        "[::1]",
        "[192.0.2.1]",
    ):
        with pytest.raises(OutboundTargetError):
            await validate_outbound_host(bad_host, 554, resolver=resolve_map)

    # Rejects invalid ports
    for bad_port in (0, -1, 65536):
        with pytest.raises(OutboundTargetError):
            await validate_outbound_host("192.0.2.10", bad_port, resolver=resolve_map)

    # Rejects mixed DNS response containing a loopback IP
    with pytest.raises(OutboundTargetError):
        await validate_outbound_host("mixed.local", 443, resolver=resolve_map)

    # Rejects scoped IPv6 link-local address from resolver
    with pytest.raises(OutboundTargetError):
        await validate_outbound_host("scoped.local", 443, resolver=resolve_map)

    # Respects explicit allowed_loopback_ports (while still forbidding go2rtc ports)
    await validate_outbound_url(
        "http://loop.local:8123/api",
        allowed_loopback_ports=frozenset({8123}),
        resolver=resolve_map,
    )
    with pytest.raises(OutboundTargetError):
        await validate_outbound_url(
            "http://loop.local:1984/api",
            allowed_loopback_ports=frozenset({1984}),
            resolver=resolve_map,
        )


async def test_validate_outbound_blocks_localhost_rfc6761_before_dns() -> None:
    def fail_if_called(host: str, port: int) -> list[tuple[Any, ...]]:
        raise AssertionError(f"DNS resolver must not be called for {host}:{port}")

    for hostname in ("localhost", "LOCALHOST", "localhost.", "foo.localhost", "sub.foo.localhost."):
        with pytest.raises(OutboundTargetError):
            await validate_outbound_host(
                hostname, 8080, allow_unresolved=True, resolver=fail_if_called
            )
        with pytest.raises(OutboundTargetError):
            await validate_outbound_url(
                f"http://{hostname}:8080/hook",
                allow_unresolved=True,
                resolver=fail_if_called,
            )

    await validate_outbound_host(
        "localhost",
        8123,
        allowed_loopback_ports=frozenset({8123}),
        resolver=fail_if_called,
    )
    with pytest.raises(OutboundTargetError):
        await validate_outbound_host(
            "foo.localhost",
            1984,
            allowed_loopback_ports=frozenset({1984}),
            resolver=fail_if_called,
        )


async def test_validate_outbound_allow_unresolved_behavior() -> None:
    def dns_failure(host: str, port: int) -> list[tuple[Any, ...]]:
        raise socket.gaierror("temporary failure in name resolution")

    def resolve_loopback(host: str, port: int) -> list[tuple[Any, ...]]:
        return [_addrinfo("127.0.0.1", port)]

    with pytest.raises(OutboundTargetError):
        await validate_outbound_host("offline.example", 554, resolver=dns_failure)
    with pytest.raises(OutboundTargetError):
        await validate_outbound_url("https://offline.example/hook", resolver=dns_failure)

    await validate_outbound_host(
        "offline.example", 554, allow_unresolved=True, resolver=dns_failure
    )
    await validate_outbound_url(
        "https://offline.example/hook", allow_unresolved=True, resolver=dns_failure
    )

    for blocked in ("127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "2130706433"):
        with pytest.raises(OutboundTargetError):
            await validate_outbound_host(
                blocked, 80, allow_unresolved=True, resolver=dns_failure
            )
    with pytest.raises(OutboundTargetError):
        await validate_outbound_host(
            "evil.example", 80, allow_unresolved=True, resolver=resolve_loopback
        )


def test_camera_and_schema_reject_injection_chars_and_leading_dash() -> None:
    with pytest.raises(ValidationError):
        Camera(
            id="-bad",
            name="Bad",
            vendor="generic",
            model="M1",
            rtsp_url="rtsp://192.0.2.10:554/s1",
        )

    for bad_rtsp_url in (
        "http://192.0.2.10:80/s1",
        "rtsp://192.0.2.10:554/s1 bad",
        "rtsp://",
        "rtsp:///s1",
        "rtsp://192.0.2.1:99999/s1",
        "rtsp://192.0.2.1:0/s1",
        "rtsp://[bad/s1",
        "rtsp://192.0.2.1\\@evil:554/s1",
    ):
        with pytest.raises(ValidationError):
            Camera(
                id="ok_cam",
                name="Bad URL",
                vendor="generic",
                model="M1",
                rtsp_url=bad_rtsp_url,
            )

    # RTSP credentials remain allowed on Camera
    cam = Camera(
        id="ok_cam",
        name="With Creds",
        vendor="generic",
        model="M1",
        rtsp_url="rtsp://admin:s3cr3t@192.0.2.10:554/s1",
    )
    assert cam.id == "ok_cam"

    for bad_host in (
        "192.0.2.10#frag",
        "192.0.2.10:554",
        "[192.0.2.10]",
        "[::1",
        "192.0.2.10%evil",
    ):
        with pytest.raises(ValidationError):
            SetupCameraCreateIn(
                id="ok_cam",
                name="Front",
                vendor="generic",
                model="M1",
                enabled=True,
                host=bad_host,
                path="/s1",
            )

    with pytest.raises(ValidationError):
        SetupTestIn(host="192.0.2.10@evil", path="/s1")

    for bad_http_url in (
        "file:///etc/passwd",
        "http://127.0.0.1\\@public.example/hook",
        "http://user:pass@public.example/hook",
        "http://public.example\x85/hook",
        "http://public.example:0/hook",
    ):
        with pytest.raises(ValidationError):
            NotificationSettingsUpdateIn(webhook_url=bad_http_url)

    with pytest.raises(ValidationError):
        NotificationSettingsUpdateIn(ntfy_url="ftp://example.com")

    with pytest.raises(ValidationError):
        NotificationSettingsUpdateIn(smtp_host="mail.example.com\nX-Injected: 1")

    assert NotificationSettingsUpdateIn(smtp_host=" smtp.example.com ").smtp_host == (
        "smtp.example.com"
    )

    assert build_rtsp_url("fe80::1", 554, "/s1", "u", "p") == "rtsp://u:p@[fe80::1]:554/s1"
    assert build_rtsp_url("[fe80::1]", 554, "/s1", "u", "p") == "rtsp://u:p@[fe80::1]:554/s1"
    assert (
        build_rtsp_url("fe80::1", 554, "/s1", "u@1", "p:2/3")
        == "rtsp://u%401:p%3A2%2F3@[fe80::1]:554/s1"
    )
    for bad_args in (
        ("192.0.2.10:554", 554, "/s1"),
        ("[192.0.2.10]", 554, "/s1"),
        ("192.0.2.10%eth0", 554, "/s1"),
        ("192.0.2.10", 0, "/s1"),
        ("192.0.2.10", 65536, "/s1"),
        ("192.0.2.10", 554, ""),
        ("192.0.2.10", 554, "/s1 bad"),
    ):
        with pytest.raises(ValueError):
            build_rtsp_url(bad_args[0], bad_args[1], bad_args[2], "u", "p")

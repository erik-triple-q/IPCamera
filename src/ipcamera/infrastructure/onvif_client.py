"""Zero-dependency SSRF-guarded SOAP 1.2 ONVIF PullPoint event client."""

import base64
import contextlib
import hashlib
import logging
import secrets
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, unquote, urlsplit
from xml.sax.saxutils import escape as xml_escape

import httpx

from ipcamera.domain.models import Camera
from ipcamera.domain.onvif_events import (
    MAX_ONVIF_XML_BYTES,
    OnvifEventType,
    OnvifNotificationEvent,
    OnvifProbeResult,
    OnvifXmlError,
    classify_onvif_topic,
    extract_events_xaddr,
    extract_soap_fault,
    extract_subscription_address,
    parse_event_topics,
    parse_pull_messages,
    parse_system_utc_time,
)
from ipcamera.infrastructure.network_guard import (
    HostResolver,
    OutboundTargetError,
    validate_outbound_url,
)

logger = logging.getLogger(__name__)

_SOAP_CONTENT_TYPE = "application/soap+xml; charset=utf-8"
_GET_TIME_BODY = (
    '<tds:GetSystemDateAndTime xmlns:tds="http://www.onvif.org/ver10/device/wsdl" />'
)
_GET_SERVICES_BODY = (
    '<tds:GetServices xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
    "<tds:IncludeCapability>false</tds:IncludeCapability>"
    "</tds:GetServices>"
)
_GET_CAPS_BODY = (
    '<tds:GetCapabilities xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
    "<tds:Category>All</tds:Category>"
    "</tds:GetCapabilities>"
)
_GET_EVENT_PROPS_BODY = (
    '<tev:GetEventProperties xmlns:tev="http://www.onvif.org/ver10/events/wsdl" />'
)
_UNSUBSCRIBE_BODY = '<wsnt:Unsubscribe xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2" />'

_ACTION_CREATE_SUB = (
    "http://www.onvif.org/ver10/events/wsdl/EventPortType/CreatePullPointSubscriptionRequest"
)
_ACTION_PULL = (
    "http://www.onvif.org/ver10/events/wsdl/PullPointSubscription/PullMessagesRequest"
)
_ACTION_RENEW = "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/RenewRequest"
_ACTION_UNSUBSCRIBE = (
    "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/UnsubscribeRequest"
)


class OnvifClientError(RuntimeError):
    """Raised when an ONVIF SOAP exchange fails."""


def _extract_rtsp_endpoint(rtsp_url: str) -> tuple[str, str, str]:
    parsed = urlsplit(rtsp_url)
    host = parsed.hostname or ""
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    return host, username, password


def _format_host(host: str) -> str:
    clean = host.strip()
    if ":" in clean and not clean.startswith("["):
        return f"[{clean}]"
    return clean


def _normalize_host(host: str) -> str:
    clean = host.strip().lower().rstrip(".")
    if clean.startswith("[") and clean.endswith("]"):
        return clean[1:-1]
    return clean


def _scrub_password(text: str, password: str) -> str:
    clean = password.strip()
    if not clean:
        return text
    return text.replace(clean, "***").replace(quote(clean, safe=""), "***")


def _format_soap_error(status: int, body: bytes) -> str:
    subcode, reason = extract_soap_fault(body)
    subcode_low = subcode.lower() if subcode else ""
    if status == 401 or "notauthorized" in subcode_low:
        return "Authenticatie geweigerd (HTTP 401)"
    if "actionnotsupported" in subcode_low:
        return "Camera ondersteunt geen ONVIF PullPoint-events (ActionNotSupported)"
    if subcode and reason:
        return f"ONVIF fout ({subcode}): {reason}"
    if reason:
        return f"ONVIF fout (HTTP {status}): {reason}"
    if subcode:
        return f"ONVIF fout ({subcode}, HTTP {status})"
    return f"ONVIF HTTP {status}"


def build_wsse_header(
    username: str,
    password: str,
    now_utc: datetime,
    *,
    nonce: bytes | None = None,
) -> str:
    """Build an ONVIF WS-Security UsernameToken PasswordDigest SOAP header."""
    raw_nonce = nonce if nonce is not None else secrets.token_bytes(16)
    created_str = now_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = hashlib.sha1(  # noqa: S324 - mandated by ONVIF WS-UsernameToken spec
        raw_nonce + created_str.encode("utf-8") + password.encode("utf-8")
    ).digest()
    nonce_b64 = base64.b64encode(raw_nonce).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    safe_user = xml_escape(username)
    wsse_ns = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
    wsu_ns = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
    pwd_type = (
        "http://docs.oasis-open.org/wss/2004/01/"
        "oasis-200401-wss-username-token-profile-1.0#PasswordDigest"
    )
    nonce_enc = (
        "http://docs.oasis-open.org/wss/2004/01/"
        "oasis-200401-wss-soap-message-security-1.0#Base64Binary"
    )
    return (
        '<wsse:Security s:mustUnderstand="1" '
        f'xmlns:wsse="{wsse_ns}" '
        f'xmlns:wsu="{wsu_ns}">'
        "<wsse:UsernameToken>"
        f"<wsse:Username>{safe_user}</wsse:Username>"
        f'<wsse:Password Type="{pwd_type}">'
        f"{digest_b64}"
        "</wsse:Password>"
        f'<wsse:Nonce EncodingType="{nonce_enc}">'
        f"{nonce_b64}"
        "</wsse:Nonce>"
        f"<wsu:Created>{created_str}</wsu:Created>"
        "</wsse:UsernameToken>"
        "</wsse:Security>"
    )


def _build_soap_envelope(
    body_xml: str,
    *,
    security_header: str = "",
    action: str | None = None,
    to_url: str | None = None,
) -> bytes:
    wsa_parts: list[str] = []
    if action:
        wsa_parts.append(
            '<wsa:Action s:mustUnderstand="1">'
            f"{xml_escape(action)}"
            "</wsa:Action>"
        )
    if to_url:
        wsa_parts.append(f'<wsa:To s:mustUnderstand="1">{xml_escape(to_url)}</wsa:To>')
    header_inner = f"{''.join(wsa_parts)}{security_header}"
    header_xml = f"<s:Header>{header_inner}</s:Header>" if header_inner else ""
    wsa_ns = ' xmlns:wsa="http://www.w3.org/2005/08/addressing"' if wsa_parts else ""
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"{wsa_ns}>'
        f"{header_xml}"
        f"<s:Body>{body_xml}</s:Body>"
        "</s:Envelope>"
    )
    return envelope.encode("utf-8")


async def _read_bounded_body(response: httpx.Response, limit: int = MAX_ONVIF_XML_BYTES) -> bytes:
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        buf.extend(chunk)
        if len(buf) > limit:
            msg = "ONVIF XML response exceeds maximum allowed size"
            raise OnvifXmlError(msg)
    return bytes(buf)


class OnvifPullPointClient:
    """Connects to IP cameras over ONVIF SOAP 1.2 WS-BaseNotification PullPoint."""

    def __init__(
        self,
        *,
        allowed_loopback_ports: frozenset[int] = frozenset(),
        resolver: HostResolver | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        clock_fn: Callable[[], datetime] | None = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        pull_timeout_seconds: int = 10,
        renew_interval_seconds: float = 30.0,
    ) -> None:
        self._allowed_loopback_ports = allowed_loopback_ports
        self._resolver = resolver
        self._transport = http_transport
        self._clock_fn = clock_fn or (lambda: datetime.now(UTC))
        self._monotonic_fn = monotonic_fn
        self._pull_timeout_seconds = max(1, min(pull_timeout_seconds, 60))
        self._renew_interval_seconds = max(5.0, renew_interval_seconds)

    async def _validate_target_url(self, url: str, expected_host: str) -> str:
        await validate_outbound_url(
            url,
            allowed_loopback_ports=self._allowed_loopback_ports,
            resolver=self._resolver,
        )
        target_host = urlsplit(url).hostname or ""
        if _normalize_host(target_host) != _normalize_host(expected_host):
            msg = "ONVIF redirect host mismatch"
            raise OutboundTargetError(msg)
        return url

    async def _send_once(
        self,
        client: httpx.AsyncClient,
        url: str,
        payload: bytes,
        *,
        request_timeout: float,
        action: str | None,
        auth: httpx.Auth | None = None,
    ) -> tuple[int, bytes]:
        content_type = f'{_SOAP_CONTENT_TYPE}; action="{action}"' if action else _SOAP_CONTENT_TYPE
        headers = {"Content-Type": content_type}
        async with client.stream(
            "POST",
            url,
            content=payload,
            headers=headers,
            timeout=request_timeout,
            auth=auth if auth is not None else httpx.USE_CLIENT_DEFAULT,
        ) as response:
            body = await _read_bounded_body(response)
            return response.status_code, body

    async def _post_soap(
        self,
        client: httpx.AsyncClient,
        url: str,
        expected_host: str,
        body_xml: str,
        *,
        username: str,
        password: str,
        clock_offset: float,
        request_timeout: float = 8.0,
        action: str | None = None,
        include_auth: bool = True,
        to_url: str | None = None,
    ) -> bytes:
        await self._validate_target_url(url, expected_host)
        use_wsse = include_auth and bool(username or password)
        sec_header = (
            build_wsse_header(
                username,
                password,
                self._clock_fn() + timedelta(seconds=clock_offset),
            )
            if use_wsse
            else ""
        )
        payload = _build_soap_envelope(
            body_xml,
            security_header=sec_header,
            action=action,
            to_url=to_url,
        )
        status, body = await self._send_once(
            client, url, payload, request_timeout=request_timeout, action=action
        )
        if status == 401 and include_auth and (username or password):
            plain_payload = _build_soap_envelope(body_xml, action=action, to_url=to_url)
            status, body = await self._send_once(
                client,
                url,
                plain_payload,
                request_timeout=request_timeout,
                action=action,
                auth=httpx.DigestAuth(username, password),
            )
        if status >= 400:
            msg = _format_soap_error(status, body)
            raise OnvifClientError(msg)
        return body

    async def _sync_clock_offset(
        self,
        client: httpx.AsyncClient,
        device_url: str,
        expected_host: str,
    ) -> float:
        try:
            body = await self._post_soap(
                client,
                device_url,
                expected_host,
                _GET_TIME_BODY,
                username="",
                password="",
                clock_offset=0.0,
                request_timeout=3.0,
                include_auth=False,
            )
            cam_utc = parse_system_utc_time(body)
        except Exception:
            return 0.0
        if cam_utc is None:
            return 0.0
        return (cam_utc - self._clock_fn().astimezone(UTC)).total_seconds()

    async def _discover_events_url(
        self,
        client: httpx.AsyncClient,
        device_url: str,
        expected_host: str,
        username: str,
        password: str,
        clock_offset: float,
    ) -> str:
        xaddr: str | None = None
        try:
            services_xml = await self._post_soap(
                client,
                device_url,
                expected_host,
                _GET_SERVICES_BODY,
                username=username,
                password=password,
                clock_offset=clock_offset,
            )
            xaddr = extract_events_xaddr(services_xml)
        except (OnvifClientError, OnvifXmlError):
            xaddr = None

        if not xaddr:
            caps_xml = await self._post_soap(
                client,
                device_url,
                expected_host,
                _GET_CAPS_BODY,
                username=username,
                password=password,
                clock_offset=clock_offset,
            )
            xaddr = extract_events_xaddr(caps_xml)

        if not xaddr:
            msg = "ONVIF-camera meldt geen Events-service"
            raise OnvifClientError(msg)
        return await self._validate_target_url(xaddr, expected_host)

    async def _create_subscription(
        self,
        client: httpx.AsyncClient,
        events_url: str,
        expected_host: str,
        username: str,
        password: str,
        clock_offset: float,
        *,
        initial_termination: str = "PT60S",
    ) -> str:
        body_xml = (
            '<tev:CreatePullPointSubscription xmlns:tev="http://www.onvif.org/ver10/events/wsdl">'
            f"<tev:InitialTerminationTime>{initial_termination}</tev:InitialTerminationTime>"
            "</tev:CreatePullPointSubscription>"
        )
        response_xml = await self._post_soap(
            client,
            events_url,
            expected_host,
            body_xml,
            username=username,
            password=password,
            clock_offset=clock_offset,
            action=_ACTION_CREATE_SUB,
            to_url=events_url,
        )
        sub_url = extract_subscription_address(response_xml)
        if not sub_url:
            msg = "ONVIF PullPoint-abonnement gaf geen geldig adres terug"
            raise OnvifClientError(msg)
        return await self._validate_target_url(sub_url, expected_host)

    async def _unsubscribe(
        self,
        client: httpx.AsyncClient,
        sub_url: str,
        expected_host: str,
        username: str,
        password: str,
        clock_offset: float,
    ) -> None:
        with contextlib.suppress(Exception):
            await self._post_soap(
                client,
                sub_url,
                expected_host,
                _UNSUBSCRIBE_BODY,
                username=username,
                password=password,
                clock_offset=clock_offset,
                request_timeout=2.0,
                action=_ACTION_UNSUBSCRIBE,
                to_url=sub_url,
            )

    async def probe(
        self,
        camera: Camera,
        *,
        port_override: int | None = None,
    ) -> OnvifProbeResult:
        """Probe ONVIF event capabilities and verify PullPoint subscription support."""
        host, username, password = _extract_rtsp_endpoint(camera.rtsp_url)
        port = port_override if port_override is not None else camera.onvif.port
        device_url = f"http://{_format_host(host)}:{port}/onvif/device_service"
        sub_url: str | None = None
        events_url: str | None = None
        topics: tuple[str, ...] = ()
        supported_types: tuple[OnvifEventType, ...] = ()
        clock_offset = 0.0

        try:
            await self._validate_target_url(device_url, host)
            async with httpx.AsyncClient(
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                clock_offset = await self._sync_clock_offset(client, device_url, host)
                events_url = await self._discover_events_url(
                    client,
                    device_url,
                    host,
                    username,
                    password,
                    clock_offset,
                )
                try:
                    props_xml = await self._post_soap(
                        client,
                        events_url,
                        host,
                        _GET_EVENT_PROPS_BODY,
                        username=username,
                        password=password,
                        clock_offset=clock_offset,
                    )
                    topics = parse_event_topics(props_xml)
                    seen_types: set[OnvifEventType] = set()
                    ordered_types: list[OnvifEventType] = []
                    for topic in topics:
                        event_type = classify_onvif_topic(topic)
                        if event_type is not None and event_type not in seen_types:
                            seen_types.add(event_type)
                            ordered_types.append(event_type)
                    supported_types = tuple(ordered_types)
                except (OnvifClientError, OnvifXmlError):
                    topics = ()
                    supported_types = ()

                sub_url = await self._create_subscription(
                    client,
                    events_url,
                    host,
                    username,
                    password,
                    clock_offset,
                    initial_termination="PT30S",
                )
                await self._unsubscribe(client, sub_url, host, username, password, clock_offset)
        except (OutboundTargetError, OnvifXmlError, OnvifClientError, httpx.HTTPError) as exc:
            detail = _scrub_password(str(exc), password) or "ONVIF-verbinding mislukt"
            logger.warning("ONVIF probe failed for %s: %s", camera.id, detail)
            return OnvifProbeResult(ok=False, detail=detail, events_url=events_url)

        count_msg = (
            f"{len(topics)} topics gevonden"
            if topics
            else "PullPoint actief (geen topiclijst gemeld)"
        )
        return OnvifProbeResult(
            ok=True,
            detail=f"ONVIF PullPoint verbonden — {count_msg}",
            events_url=events_url,
            topics=topics,
            supported_types=supported_types,
        )

    async def stream_events(self, camera: Camera) -> AsyncIterator[list[OnvifNotificationEvent]]:
        """Yield parsed ONVIF event batches from a long-lived PullPoint subscription."""
        host, username, password = _extract_rtsp_endpoint(camera.rtsp_url)
        port = camera.onvif.port
        device_url = f"http://{_format_host(host)}:{port}/onvif/device_service"
        await self._validate_target_url(device_url, host)

        pull_body = (
            '<tev:PullMessages xmlns:tev="http://www.onvif.org/ver10/events/wsdl">'
            f"<tev:Timeout>PT{self._pull_timeout_seconds}S</tev:Timeout>"
            "<tev:MessageLimit>16</tev:MessageLimit>"
            "</tev:PullMessages>"
        )
        renew_body = (
            '<wsnt:Renew xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2">'
            "<wsnt:TerminationTime>PT60S</wsnt:TerminationTime>"
            "</wsnt:Renew>"
        )

        sub_url: str | None = None
        clock_offset = 0.0
        async with httpx.AsyncClient(
            follow_redirects=False,
            transport=self._transport,
        ) as client:
            clock_offset = await self._sync_clock_offset(client, device_url, host)
            events_url = await self._discover_events_url(
                client,
                device_url,
                host,
                username,
                password,
                clock_offset,
            )
            sub_url = await self._create_subscription(
                client,
                events_url,
                host,
                username,
                password,
                clock_offset,
                initial_termination="PT60S",
            )
            last_renew = self._monotonic_fn()
            try:
                while True:
                    now_mono = self._monotonic_fn()
                    if now_mono - last_renew >= self._renew_interval_seconds:
                        await self._post_soap(
                            client,
                            sub_url,
                            host,
                            renew_body,
                            username=username,
                            password=password,
                            clock_offset=clock_offset,
                            request_timeout=6.0,
                            action=_ACTION_RENEW,
                            to_url=sub_url,
                        )
                        last_renew = self._monotonic_fn()

                    response_xml = await self._post_soap(
                        client,
                        sub_url,
                        host,
                        pull_body,
                        username=username,
                        password=password,
                        clock_offset=clock_offset,
                        request_timeout=float(self._pull_timeout_seconds) + 8.0,
                        action=_ACTION_PULL,
                        to_url=sub_url,
                    )
                    yield parse_pull_messages(response_xml)
            finally:
                if sub_url is not None:
                    await self._unsubscribe(
                        client,
                        sub_url,
                        host,
                        username,
                        password,
                        clock_offset,
                    )

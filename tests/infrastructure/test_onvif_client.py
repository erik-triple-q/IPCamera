"""Unit tests for the zero-dependency SOAP 1.2 ONVIF PullPoint client."""

import base64
import hashlib
from datetime import UTC, datetime
from xml.etree import ElementTree as ET

import httpx
import pytest

from ipcamera.domain.models import Camera
from ipcamera.domain.onvif_events import MAX_ONVIF_XML_BYTES, OnvifConfig, OnvifEventType
from ipcamera.infrastructure.network_guard import OutboundTargetError
from ipcamera.infrastructure.onvif_client import OnvifPullPointClient, build_wsse_header

_DATETIME_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
            xmlns:tt="http://www.onvif.org/ver10/schema">
  <s:Body>
    <tds:GetSystemDateAndTimeResponse>
      <tds:SystemDateAndTime>
        <tt:UTCDateTime>
          <tt:Time><tt:Hour>12</tt:Hour><tt:Minute>5</tt:Minute><tt:Second>0</tt:Second></tt:Time>
          <tt:Date><tt:Year>2026</tt:Year><tt:Month>12</tt:Month><tt:Day>30</tt:Day></tt:Date>
        </tt:UTCDateTime>
      </tds:SystemDateAndTime>
    </tds:GetSystemDateAndTimeResponse>
  </s:Body>
</s:Envelope>
"""

_SERVICES_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tds="http://www.onvif.org/ver10/device/wsdl">
  <s:Body>
    <tds:GetServicesResponse>
      <tds:Service>
        <tds:Namespace>http://www.onvif.org/ver10/events/wsdl</tds:Namespace>
        <tds:XAddr>http://192.0.2.10:8000/onvif/event_service</tds:XAddr>
      </tds:Service>
    </tds:GetServicesResponse>
  </s:Body>
</s:Envelope>
"""

_SERVICES_NO_EVENTS_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tds="http://www.onvif.org/ver10/device/wsdl">
  <s:Body><tds:GetServicesResponse /></s:Body>
</s:Envelope>
"""

_CAPS_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
            xmlns:tt="http://www.onvif.org/ver10/schema">
  <s:Body>
    <tds:GetCapabilitiesResponse>
      <tds:Capabilities>
        <tt:Events><tt:XAddr>http://192.0.2.10:8000/onvif/events</tt:XAddr></tt:Events>
      </tds:Capabilities>
    </tds:GetCapabilitiesResponse>
  </s:Body>
</s:Envelope>
"""

_PROPS_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
            xmlns:wstop="http://docs.oasis-open.org/wsn/t-1"
            xmlns:tns1="http://www.onvif.org/ver10/topics">
  <s:Body>
    <tev:GetEventPropertiesResponse>
      <wstop:TopicSet>
        <tns1:RuleEngine>
          <CellMotionDetector><Motion wstop:topic="true" /></CellMotionDetector>
          <PeopleDetect><People wstop:topic="true" /></PeopleDetect>
        </tns1:RuleEngine>
      </wstop:TopicSet>
    </tev:GetEventPropertiesResponse>
  </s:Body>
</s:Envelope>
"""

_SUB_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
            xmlns:wsa="http://www.w3.org/2005/08/addressing">
  <s:Body>
    <tev:CreatePullPointSubscriptionResponse>
      <tev:SubscriptionReference>
        <wsa:Address>http://192.0.2.10:8000/onvif/event_service?sub=42</wsa:Address>
      </tev:SubscriptionReference>
    </tev:CreatePullPointSubscriptionResponse>
  </s:Body>
</s:Envelope>
"""

_PULL_XML = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
            xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
            xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2"
            xmlns:tt="http://www.onvif.org/ver10/schema">
  <s:Body>
    <tev:PullMessagesResponse>
      <wsnt:NotificationMessage>
        <wsnt:Topic>tns1:RuleEngine/CellMotionDetector/Motion</wsnt:Topic>
        <wsnt:Message>
          <tt:Message PropertyOperation="Changed">
            <tt:Data><tt:SimpleItem Name="IsMotion" Value="true" /></tt:Data>
          </tt:Message>
        </wsnt:Message>
      </wsnt:NotificationMessage>
    </tev:PullMessagesResponse>
  </s:Body>
</s:Envelope>
"""

_EMPTY_OK = b"""
<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">
  <s:Body />
</s:Envelope>
"""


def _camera(
    rtsp_url: str = "rtsp://admin:supersecret@192.0.2.10:554/stream1",
    port: int = 8000,
) -> Camera:
    return Camera(
        id="cam1",
        name="Front",
        vendor="generic",
        model="cam",
        rtsp_url=rtsp_url,
        onvif=OnvifConfig(enabled=True, port=port),
    )


def _resolver(host: str, port: int) -> list[tuple[object, ...]]:
    return [(None, None, None, None, (host, port))]


def test_build_wsse_header_digest_matches_spec() -> None:
    nonce = b"0123456789abcdef"
    created = datetime(2026, 12, 30, 12, 5, 0, tzinfo=UTC)
    header_xml = build_wsse_header("admin", "secret", created, nonce=nonce)
    root = ET.fromstring(
        f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">{header_xml}</s:Envelope>'
    )
    created_str = created.strftime("%Y-%m-%dT%H:%M:%SZ")
    expected = base64.b64encode(
        hashlib.sha1(nonce + created_str.encode("utf-8") + b"secret").digest()
    ).decode("ascii")
    password_el = next(el for el in root.iter() if el.tag.endswith("Password"))
    assert password_el.text == expected


async def test_probe_happy_path_lists_topics_and_unsubscribes() -> None:
    calls: list[str] = []
    created_values: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            calls.append("GetSystemDateAndTime")
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            calls.append("GetServices")
            root = ET.fromstring(body)
            created_el = next(el for el in root.iter() if el.tag.endswith("Created"))
            created_values.append(created_el.text or "")
            return httpx.Response(200, content=_SERVICES_XML)
        if "GetEventProperties" in body:
            calls.append("GetEventProperties")
            return httpx.Response(200, content=_PROPS_XML)
        if "CreatePullPointSubscription" in body:
            calls.append("CreatePullPointSubscription")
            return httpx.Response(200, content=_SUB_XML)
        if "Unsubscribe" in body:
            calls.append("Unsubscribe")
            return httpx.Response(200, content=_EMPTY_OK)
        return httpx.Response(404)

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
        clock_fn=lambda: datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC),
    )
    result = await client.probe(_camera())
    assert result.ok is True
    assert result.events_url == "http://192.0.2.10:8000/onvif/event_service"
    assert "RuleEngine/CellMotionDetector/Motion" in result.topics
    assert set(result.supported_types) == {OnvifEventType.MOTION, OnvifEventType.PERSON}
    assert calls == [
        "GetSystemDateAndTime",
        "GetServices",
        "GetEventProperties",
        "CreatePullPointSubscription",
        "Unsubscribe",
    ]
    # Clock offset (+5m) must be applied to WS-Security Created timestamp.
    assert created_values == ["2026-12-30T12:05:00Z"]


async def test_probe_succeeds_when_event_properties_faults() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            return httpx.Response(200, content=_SERVICES_XML)
        if "GetEventProperties" in body:
            return httpx.Response(500, content=b"<s:Fault/>")
        if "CreatePullPointSubscription" in body:
            return httpx.Response(200, content=_SUB_XML)
        if "Unsubscribe" in body:
            return httpx.Response(200, content=_EMPTY_OK)
        return httpx.Response(404)

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
    )
    result = await client.probe(_camera())
    assert result.ok is True
    assert result.topics == ()
    assert result.supported_types == ()


async def test_probe_falls_back_to_capabilities_and_http_digest() -> None:
    saw_digest_header = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal saw_digest_header
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            if "Digest " in request.headers.get("authorization", ""):
                saw_digest_header = True
                return httpx.Response(200, content=_SERVICES_NO_EVENTS_XML)
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Digest realm="cam", nonce="abc123", qop="auth"'},
            )
        if "GetCapabilities" in body:
            return httpx.Response(200, content=_CAPS_XML)
        if "GetEventProperties" in body:
            return httpx.Response(200, content=_PROPS_XML)
        if "CreatePullPointSubscription" in body:
            return httpx.Response(200, content=_SUB_XML)
        if "Unsubscribe" in body:
            return httpx.Response(200, content=_EMPTY_OK)
        return httpx.Response(404)

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
    )
    result = await client.probe(_camera())
    assert result.ok is True
    assert saw_digest_header is True
    assert result.events_url == "http://192.0.2.10:8000/onvif/events"


@pytest.mark.parametrize(
    "bad_xaddr",
    [
        "http://127.0.0.1:1984/api/streams",
        "http://192.0.2.99:8000/onvif/event_service",
    ],
)
async def test_probe_blocks_ssrf_and_cross_host_xaddr(bad_xaddr: str) -> None:
    services_xml = f"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tds="http://www.onvif.org/ver10/device/wsdl">
      <s:Body>
        <tds:GetServicesResponse>
          <tds:Service>
            <tds:Namespace>http://www.onvif.org/ver10/events/wsdl</tds:Namespace>
            <tds:XAddr>{bad_xaddr}</tds:XAddr>
          </tds:Service>
        </tds:GetServicesResponse>
      </s:Body>
    </s:Envelope>
    """.encode()

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            return httpx.Response(200, content=services_xml)
        raise AssertionError(f"Unexpected request to {request.url}")

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
    )
    result = await client.probe(_camera())
    assert result.ok is False
    assert "supersecret" not in result.detail


async def test_stream_events_pulls_renews_and_unsubscribes_in_finally() -> None:
    calls: list[str] = []
    now_mono = [0.0]

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            calls.append("GetSystemDateAndTime")
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            calls.append("GetServices")
            return httpx.Response(200, content=_SERVICES_XML)
        if "CreatePullPointSubscription" in body:
            calls.append("CreatePullPointSubscription")
            return httpx.Response(200, content=_SUB_XML)
        if "PullMessages" in body:
            calls.append("PullMessages")
            now_mono[0] += 35.0
            return httpx.Response(200, content=_PULL_XML)
        if "Renew" in body:
            calls.append("Renew")
            return httpx.Response(200, content=_EMPTY_OK)
        if "Unsubscribe" in body:
            calls.append("Unsubscribe")
            return httpx.Response(200, content=_EMPTY_OK)
        return httpx.Response(404)

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
        monotonic_fn=lambda: now_mono[0],
        renew_interval_seconds=30.0,
    )
    gen = client.stream_events(_camera())
    first = await anext(gen)
    assert len(first) == 1
    assert first[0].event_type is OnvifEventType.MOTION
    second = await anext(gen)
    assert len(second) == 1
    await gen.aclose()

    assert "Renew" in calls
    assert calls[-1] == "Unsubscribe"


async def test_probe_rejects_oversized_response_and_scrubs_password() -> None:
    huge_xml = b"<s:Envelope>" + b"A" * (MAX_ONVIF_XML_BYTES + 1024) + b"</s:Envelope>"

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            return httpx.Response(200, content=huge_xml)
        return httpx.Response(500, content=b"auth failed for supersecret")

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
    )
    result = await client.probe(_camera())
    assert result.ok is False
    assert "supersecret" not in result.detail


async def test_probe_blocks_loopback_camera_host_without_allowlist() -> None:
    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(lambda _r: httpx.Response(200)),
        resolver=_resolver,
    )
    result = await client.probe(
        _camera("rtsp://admin:supersecret@127.0.0.1:554/stream1", port=1984)
    )
    assert result.ok is False
    assert "supersecret" not in result.detail
    with pytest.raises(OutboundTargetError):
        await client._validate_target_url("http://127.0.0.1:1984/onvif/device_service", "127.0.0.1")


async def test_probe_uses_capabilities_all_and_surfaces_action_not_supported_fault() -> None:
    saw_all_category = False
    fault_xml = b"""
    <SOAP-ENV:Envelope xmlns:SOAP-ENV="http://www.w3.org/2003/05/soap-envelope">
      <SOAP-ENV:Body>
        <SOAP-ENV:Fault>
          <SOAP-ENV:Code>
            <SOAP-ENV:Value>SOAP-ENV:Receiver</SOAP-ENV:Value>
            <SOAP-ENV:Subcode>
              <SOAP-ENV:Value>ter:ActionNotSupported</SOAP-ENV:Value>
            </SOAP-ENV:Subcode>
          </SOAP-ENV:Code>
          <SOAP-ENV:Reason>
            <SOAP-ENV:Text xml:lang="en">Optional Action Not Implemented</SOAP-ENV:Text>
          </SOAP-ENV:Reason>
        </SOAP-ENV:Fault>
      </SOAP-ENV:Body>
    </SOAP-ENV:Envelope>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal saw_all_category
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, content=_DATETIME_XML)
        if "GetServices" in body:
            return httpx.Response(200, content=_SERVICES_NO_EVENTS_XML)
        if "GetCapabilities" in body:
            assert "<tds:Category>All</tds:Category>" in body
            saw_all_category = True
            return httpx.Response(200, content=_CAPS_XML)
        if "GetEventProperties" in body:
            return httpx.Response(400, content=fault_xml)
        if "CreatePullPointSubscription" in body:
            return httpx.Response(400, content=fault_xml)
        return httpx.Response(404)

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
    )
    result = await client.probe(_camera())
    assert saw_all_category is True
    assert result.ok is False
    assert "ActionNotSupported" in result.detail
    assert "ondersteunt geen ONVIF PullPoint" in result.detail


async def test_probe_surfaces_http_401_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        if "GetSystemDateAndTime" in body:
            return httpx.Response(200, content=_DATETIME_XML)
        return httpx.Response(
            401,
            headers={"WWW-Authenticate": 'Digest realm="cam", nonce="abc123", qop="auth"'},
        )

    client = OnvifPullPointClient(
        http_transport=httpx.MockTransport(handler),
        resolver=_resolver,
    )
    result = await client.probe(_camera())
    assert result.ok is False
    assert result.detail == "Authenticatie geweigerd (HTTP 401)"

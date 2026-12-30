# ONVIF Event Integration (P3) Implementation Plan

> **For agentic workers:** Execute this plan **inline** in the active T3 Code session (per `~/.gemini/GEMINI.md` — no background subagents). Steps use checkbox (`- [ ]`) syntax for tracking. **Do NOT run `git commit` or `git push`** unless Erik explicitly asks later.

**Goal:** Add optional per-camera ONVIF WS-BaseNotification PullPoint event integration (`motion`, `person`, `pet`, `vehicle`) using a zero-dependency SSRF-guarded SOAP 1.2 client over `httpx`, independent `holder="onvif"` recording coordination, live UI badges, and a `/settings` ONVIF tab with `"Test ONVIF"`.

**Architecture:** Mirror `VisionMonitorService` with a standalone 3-layer design: pure domain models, topic classifier, and safe stdlib XML parsers in `domain/onvif_events.py`; an `OnvifEventSource` protocol in `application/ports.py` implemented by `OnvifPullPointClient` in `infrastructure/onvif_client.py` (WS-UsernameToken Digest with clock-skew sync, HTTP Digest fallback, same-host pinning, 512 KiB cap); and `OnvifEventMonitorService` in `application/onvif_monitor.py` with a 1s watcher active only during recordings. Zero changes to existing Audio/Vision trigger pipelines (Rule of Three).

**Tech Stack:** Python 3.14 (`uv`), FastAPI, Pydantic v2, `httpx`, stdlib `xml.etree.ElementTree`, Vanilla ES2022 JS (zero build), CSS3, Service Worker, `pytest`, `ruff`, `mypy`, Node.js 22 (`node --check`, `node --test`).

**Design Spec:** [`docs/plans/2026-12-30-onvif-event-integration-design.md`](2026-12-30-onvif-event-integration-design.md)

---

## Important Codebase Pitfalls (Read Before Editing)

1. **`.settings-tabs` is hardcoded to 3 columns (`src/ipcamera/delivery/static/styles.css:3343`):** Update `grid-template-columns: repeat(3, minmax(0, 1fr))` to `repeat(4, minmax(0, 1fr))` with a `@container (max-width: 420px)` 2×2 fallback. Bump `styles.css?v=67` → `?v=68` across all 5 HTML pages (`index.html`, `recordings.html`, `settings.html`, `info.html`, `login.html`), update `tests/delivery/test_api.py:704` accordingly, and bump `sw.js` `CACHE_NAME` to `ipcamera-shell-v6`.
2. **`"triggers uit"` checks in `src/ipcamera/delivery/static/app.js`:** `renderCameraCard`, `syncCameraTriggerUi`, and `ws.onmessage` currently check only `audioActive`/`visionActive` (and `cam.vision.enabled`). Add `onvifActive` (`triggersOn && Boolean(cam.onvif && cam.onvif.enabled)`) in all three places so an ONVIF-only camera never shows `"triggers uit"`.
3. **Recording stop timing vs. 10s `PullMessages` long-poll:** Do not wait for the next `PullMessages` response to stop a finished clip. Spawn a lightweight 1s `_recording_watcher(camera_id)` task only while `camera_id` is actively recording and cancel it on stop/finalize.
4. **Initial ONVIF status burst (`PropertyOperation="Initialized"`):** Cameras emit current topic states immediately after `CreatePullPointSubscription`. Never trigger a recording for `property_operation == "Initialized"` or `active is False`.
5. **SSRF & same-host pinning:** Validate `device_service`, `events_url`, and `subscription_url` with `validate_outbound_url(..., allowed_loopback_ports=..., resolver=...)` AND verify the target hostname matches the camera's configured RTSP hostname (case-insensitive). Always set `follow_redirects=False` and enforce the 512 KiB streaming response cap before XML parsing.
6. **Clean Architecture dependency direction:** `parse_rtsp_url` currently lives in `src/ipcamera/delivery/schemas.py`. Do NOT import it from `infrastructure/onvif_client.py` — parse `rtsp_url` directly with stdlib `urllib.parse.urlsplit` and `unquote` inside `onvif_client.py` so dependencies strictly point inward.
7. **`lifespan` shutdown order (`src/ipcamera/delivery/app.py`):** Stop `onvif_monitor.stop_all()` right alongside `vision_monitor.stop_all()` **before** `monitor.stop_all()`, `clip_transcoder.close()`, and `go2rtc.close()`.
8. **No real hardware identifiers in repository files:** Use generic camera names (`cam1`, `cam_front`, `front_door`) and RFC 5737 test IP addresses (`192.0.2.10`) in code, tests, and docs.

---

## File Map

| File | Action | Responsibility |
| --- | --- | --- |
| `src/ipcamera/domain/onvif_events.py` | Create | `OnvifEventType`, `OnvifConfig`, `OnvifNotificationEvent`, `OnvifProbeResult`, `classify_onvif_topic`, safe XML parsers. |
| `src/ipcamera/domain/models.py` | Modify | Add backward-compatible `onvif: OnvifConfig` field to `Camera`. |
| `src/ipcamera/application/ports.py` | Modify | Add `OnvifEventSource` protocol (`probe`, `stream_events`). |
| `src/ipcamera/infrastructure/onvif_client.py` | Create | Zero-dependency SSRF-guarded SOAP 1.2 PullPoint client (`OnvifPullPointClient`). |
| `src/ipcamera/application/onvif_monitor.py` | Create | `OnvifStatusEvent` and `OnvifEventMonitorService` (`holder="onvif"` + 1s recording watcher). |
| `src/ipcamera/infrastructure/notifier.py` | Modify | Add Dutch `_REASON_LABELS` for `motion`, `pet`, and `vehicle`. |
| `src/ipcamera/delivery/schemas.py` | Modify | Add `onvif` to `CameraOut`/`SetupCameraOut`; add `OnvifUpdateIn`, `OnvifTestIn`, `OnvifTestOut`. |
| `src/ipcamera/delivery/broadcaster.py` | Modify | Add `publish_onvif(event: OnvifStatusEvent)`. |
| `src/ipcamera/delivery/context.py` | Modify | Add `onvif_monitor` and `onvif_client` fields to `AppContext`. |
| `src/ipcamera/delivery/routers/cameras.py` | Modify | Add `PATCH /api/cameras/{camera_id}/onvif`; sync `onvif_monitor` on `toggle_camera_triggers`. |
| `src/ipcamera/delivery/routers/setup.py` | Modify | Add `POST /api/setup/cameras/{camera_id}/onvif/test`; sync `onvif_monitor` on camera CRUD. |
| `src/ipcamera/delivery/app.py` | Modify | Wire `OnvifPullPointClient` and `OnvifEventMonitorService` into composition root and `lifespan`. |
| `src/ipcamera/delivery/static/settings.js` | Modify | Add 4th `ONVIF` tab, brand port presets, `"Test ONVIF"`, autosave controls, summaries. |
| `src/ipcamera/delivery/static/app.js` | Modify | Add `detect-onvif` icon, `.onvif-tag` badge, `onvif` WS handler, `onvifActive` guards. |
| `src/ipcamera/delivery/static/recordings.js` | Modify | Add `motion`, `pet`, `vehicle` labels in `formatTriggerReason`. |
| `src/ipcamera/delivery/static/styles.css` | Modify | 4-column responsive `.settings-tabs`, `.onvif-tag`, `.clip-trigger-onvif`, ONVIF test output styling. |
| `src/ipcamera/delivery/static/{index,recordings,settings,info,login}.html` | Modify | Bump `?v=` cache-busting query strings (`styles.css?v=68`, `app.js?v=73`, `settings.js?v=46`, `recordings.js?v=34`). |
| `src/ipcamera/delivery/static/sw.js` | Modify | Bump `CACHE_NAME` to `ipcamera-shell-v6`. |
| `tests/domain/test_onvif_events.py` | Create | Unit tests for `OnvifConfig`, topic classifier, XML parsers, XXE/size guards. |
| `tests/infrastructure/test_onvif_client.py` | Create | Mock transport tests for auth, clock-skew, discovery, probe, stream lifecycle, SSRF/pinning, size cap. |
| `tests/application/test_onvif_monitor.py` | Create | Service tests for filtering, `Initialized` suppression, extend/cap/cooldown, watcher stop, backoff. |
| `tests/delivery/test_api.py` | Modify | API tests for `PATCH /onvif`, `POST /onvif/test`, trigger toggle sync, and `styles.css?v=68`. |
| `docs/configuration.md` | Modify | Document `onvif` camera YAML fields and port presets. |
| `docs/ROADMAP.md` | Modify | Move `ONVIF Event Integration` from Backlog to Completed Sprints. |
| `CHANGELOG.md` | Modify | Add Dutch bullet under `[Unreleased]` summarizing ONVIF Event Integration. |

---

### Task 1: Domain ONVIF Event Model, Topic Classifier & Safe XML Parsers

**Files:**
- Create: `src/ipcamera/domain/onvif_events.py`
- Modify: `src/ipcamera/domain/models.py`
- Test: `tests/domain/test_onvif_events.py`

- [ ] **Step 1: Write the failing domain tests**

Create `tests/domain/test_onvif_events.py`:

```python
"""Unit tests for ONVIF event domain models, topic classification, and safe XML parsing."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ipcamera.domain.models import Camera
from ipcamera.domain.onvif_events import (
    MAX_ONVIF_XML_BYTES,
    OnvifConfig,
    OnvifEventType,
    OnvifXmlError,
    classify_onvif_topic,
    extract_events_xaddr,
    extract_subscription_address,
    parse_event_topics,
    parse_pull_messages,
    parse_system_utc_time,
)


def test_onvif_config_defaults_and_validation() -> None:
    cfg = OnvifConfig()
    assert cfg.enabled is False
    assert cfg.port == 8000
    assert cfg.events == [OnvifEventType.MOTION]
    assert cfg.record_duration_seconds == 30.0
    assert cfg.max_duration_seconds == 120.0

    with pytest.raises(ValidationError):
        OnvifConfig(record_duration_seconds=60.0, max_duration_seconds=30.0)

    cam = Camera(
        id="cam1",
        name="Front",
        vendor="generic",
        model="test",
        rtsp_url="rtsp://192.0.2.10:554/stream1",
    )
    assert cam.onvif == OnvifConfig()


@pytest.mark.parametrize(
    ("topic", "expected"),
    [
        ("tns1:RuleEngine/CellMotionDetector/Motion", OnvifEventType.MOTION),
        ("tns1:VideoSource/MotionAlarm", OnvifEventType.MOTION),
        ("tns1:RuleEngine/MyRuleDetector/Motion", OnvifEventType.MOTION),
        ("tns1:RuleEngine/MotionDetection", OnvifEventType.MOTION),
        ("tns1:RuleEngine/PeopleDetect/People", OnvifEventType.PERSON),
        ("tns1:RuleEngine/MyRuleDetector/PersonDetect", OnvifEventType.PERSON),
        ("tns1:RuleEngine/HumanDetect/State", OnvifEventType.PERSON),
        ("tns1:RuleEngine/HumanShape", OnvifEventType.PERSON),
        ("tns1:RuleEngine/DogCatDetect/DogCat", OnvifEventType.PET),
        ("tns1:RuleEngine/PetDetect", OnvifEventType.PET),
        ("tns1:RuleEngine/AnimalDetect", OnvifEventType.PET),
        ("tns1:RuleEngine/VehicleDetect/Vehicle", OnvifEventType.VEHICLE),
        ("tns1:RuleEngine/CarDetect", OnvifEventType.VEHICLE),
        ("tns1:Device/Trigger/DigitalInput", None),
    ],
)
def test_classify_onvif_topic(topic: str, expected: OnvifEventType | None) -> None:
    assert classify_onvif_topic(topic) is expected


def test_parse_system_utc_time() -> None:
    xml = b"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
                xmlns:tt="http://www.onvif.org/ver10/schema">
      <s:Body>
        <tds:GetSystemDateAndTimeResponse>
          <tds:SystemDateAndTime>
            <tt:UTCDateTime>
              <tt:Time><tt:Hour>14</tt:Hour><tt:Minute>22</tt:Minute><tt:Second>5</tt:Second></tt:Time>
              <tt:Date><tt:Year>2026</tt:Year><tt:Month>12</tt:Month><tt:Day>30</tt:Day></tt:Date>
            </tt:UTCDateTime>
          </tds:SystemDateAndTime>
        </tds:GetSystemDateAndTimeResponse>
      </s:Body>
    </s:Envelope>
    """
    assert parse_system_utc_time(xml) == datetime(2026, 12, 30, 14, 22, 5, tzinfo=UTC)


def test_extract_events_xaddr_from_services_and_capabilities() -> None:
    services_xml = b"""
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
    caps_xml = b"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tds="http://www.onvif.org/ver10/device/wsdl"
                xmlns:tt="http://www.onvif.org/ver10/schema">
      <s:Body>
        <tds:GetCapabilitiesResponse>
          <tds:Capabilities>
            <tt:Events>
              <tt:XAddr>http://192.0.2.10:888/onvif/event_service</tt:XAddr>
            </tt:Events>
          </tds:Capabilities>
        </tds:GetCapabilitiesResponse>
      </s:Body>
    </s:Envelope>
    """
    assert extract_events_xaddr(services_xml) == "http://192.0.2.10:8000/onvif/event_service"
    assert extract_events_xaddr(caps_xml) == "http://192.0.2.10:888/onvif/event_service"


def test_extract_subscription_address_and_topics() -> None:
    sub_xml = b"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
                xmlns:wsa="http://www.w3.org/2005/08/addressing">
      <s:Body>
        <tev:CreatePullPointSubscriptionResponse>
          <tev:SubscriptionReference>
            <wsa:Address>http://192.0.2.10:8000/onvif/event_service?sub=1</wsa:Address>
          </tev:SubscriptionReference>
        </tev:CreatePullPointSubscriptionResponse>
      </s:Body>
    </s:Envelope>
    """
    props_xml = b"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
                xmlns:wstop="http://docs.oasis-open.org/wsn/t-1"
                xmlns:tns1="http://www.onvif.org/ver10/topics">
      <s:Body>
        <tev:GetEventPropertiesResponse>
          <wstop:TopicSet>
            <tns1:RuleEngine>
              <CellMotionDetector>
                <Motion wstop:topic="true" />
              </CellMotionDetector>
              <PeopleDetect>
                <People wstop:topic="true" />
              </PeopleDetect>
            </tns1:RuleEngine>
          </wstop:TopicSet>
        </tev:GetEventPropertiesResponse>
      </s:Body>
    </s:Envelope>
    """
    assert (
        extract_subscription_address(sub_xml)
        == "http://192.0.2.10:8000/onvif/event_service?sub=1"
    )
    topics = parse_event_topics(props_xml)
    assert "RuleEngine/CellMotionDetector/Motion" in topics
    assert "RuleEngine/PeopleDetect/People" in topics


def test_parse_pull_messages_preserves_property_operation_and_state() -> None:
    xml = b"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
                xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2"
                xmlns:tt="http://www.onvif.org/ver10/schema">
      <s:Body>
        <tev:PullMessagesResponse>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:RuleEngine/CellMotionDetector/Motion</wsnt:Topic>
            <wsnt:Message>
              <tt:Message PropertyOperation="Initialized">
                <tt:Data><tt:SimpleItem Name="IsMotion" Value="true" /></tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:RuleEngine/PeopleDetect/People</wsnt:Topic>
            <wsnt:Message>
              <tt:Message PropertyOperation="Changed">
                <tt:Data><tt:SimpleItem Name="State" Value="true" /></tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:VideoSource/MotionAlarm</wsnt:Topic>
            <wsnt:Message>
              <tt:Message PropertyOperation="Changed">
                <tt:Data><tt:SimpleItem Name="State" Value="false" /></tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
          <wsnt:NotificationMessage>
            <wsnt:Topic>tns1:RuleEngine/VehicleDetect/Vehicle</wsnt:Topic>
            <wsnt:Message>
              <tt:Message>
                <tt:Data><tt:SimpleItem Name="Value" Value="1" /></tt:Data>
              </tt:Message>
            </wsnt:Message>
          </wsnt:NotificationMessage>
        </tev:PullMessagesResponse>
      </s:Body>
    </s:Envelope>
    """
    events = parse_pull_messages(xml)
    assert len(events) == 4
    assert events[0].event_type is OnvifEventType.MOTION
    assert events[0].active is True
    assert events[0].property_operation == "Initialized"
    assert events[1].event_type is OnvifEventType.PERSON
    assert events[1].active is True
    assert events[1].property_operation == "Changed"
    assert events[2].event_type is OnvifEventType.MOTION
    assert events[2].active is False
    assert events[3].event_type is OnvifEventType.VEHICLE
    assert events[3].active is True
    assert events[3].property_operation is None


@pytest.mark.parametrize(
    "payload",
    [
        b"<!DOCTYPE foo [<!ENTITY xxe 'bar'>]><root>&xxe;</root>",
        b"<root><!ENTITY a 'b'></root>",
        b"<a>" + b"x" * MAX_ONVIF_XML_BYTES + b"</a>",
    ],
)
def test_xml_parsers_reject_unsafe_or_oversized_payloads(payload: bytes) -> None:
    with pytest.raises(OnvifXmlError):
        parse_pull_messages(payload)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/domain/test_onvif_events.py -v`  
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.domain.onvif_events'`.

- [ ] **Step 3: Implement `src/ipcamera/domain/onvif_events.py` and add `Camera.onvif`**

Create `src/ipcamera/domain/onvif_events.py`:

```python
"""Pure ONVIF event domain models, topic classification, and safe XML parsers."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from xml.etree import ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_ONVIF_XML_BYTES = 512 * 1024
_EVENTS_NAMESPACE = "http://www.onvif.org/ver10/events/wsdl"
_BOOL_ITEM_NAMES = frozenset(
    {"ismotion", "state", "value", "ispeople", "isvehicle", "ispet", "active", "motion"}
)


class OnvifEventType(StrEnum):
    """Normalized camera-side ONVIF event categories."""

    MOTION = "motion"
    PERSON = "person"
    PET = "pet"
    VEHICLE = "vehicle"


_TOPIC_KEYWORDS: tuple[tuple[OnvifEventType, tuple[str, ...]], ...] = (
    (OnvifEventType.PERSON, ("peopledetect", "persondetect", "humandetect", "humanshape")),
    (
        OnvifEventType.PET,
        ("dogcatdetect", "petdetect", "animaldetect", "dogdetect", "catdetect"),
    ),
    (OnvifEventType.VEHICLE, ("vehicledetect", "cardetect", "vehicledetection")),
    (
        OnvifEventType.MOTION,
        ("cellmotiondetector/motion", "motionalarm", "myruledetector/motion", "motiondetection"),
    ),
)


class OnvifXmlError(ValueError):
    """Raised when an ONVIF XML payload is malformed, unsafe, or too large."""


class OnvifConfig(BaseModel):
    """Configurable per-camera ONVIF PullPoint event trigger parameters."""

    model_config = ConfigDict(strict=True, frozen=True)

    enabled: bool = False
    port: int = Field(default=8000, ge=1, le=65535)
    events: list[OnvifEventType] = Field(default_factory=lambda: [OnvifEventType.MOTION])
    record_duration_seconds: float = Field(default=30.0, gt=0.0, le=3600.0)
    extend_tail_seconds: float = Field(default=15.0, ge=0.0, le=600.0)
    max_duration_seconds: float = Field(default=120.0, gt=0.0, le=7200.0)
    cooldown_seconds: float = Field(default=5.0, ge=0.0, le=300.0)
    extend_on_retrigger: bool = True

    @model_validator(mode="after")
    def _validate_max_duration(self) -> OnvifConfig:
        if self.max_duration_seconds < self.record_duration_seconds:
            msg = "max_duration_seconds must be >= record_duration_seconds"
            raise ValueError(msg)
        return self


@dataclass(frozen=True, slots=True)
class OnvifNotificationEvent:
    """Single parsed event from an ONVIF PullMessages response."""

    topic: str
    event_type: OnvifEventType
    active: bool
    property_operation: str | None = None


@dataclass(frozen=True, slots=True)
class OnvifProbeResult:
    """Outcome of a live ONVIF PullPoint capability probe."""

    ok: bool
    detail: str
    events_url: str | None = None
    topics: tuple[str, ...] = ()
    supported_types: tuple[OnvifEventType, ...] = ()


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _parse_xml_safely(xml_bytes: bytes) -> ET.Element:
    if len(xml_bytes) > MAX_ONVIF_XML_BYTES:
        msg = "ONVIF XML response exceeds maximum allowed size"
        raise OnvifXmlError(msg)
    upper = xml_bytes.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        msg = "ONVIF XML response contains disallowed DTD/entity declarations"
        raise OnvifXmlError(msg)
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        msg = f"Invalid ONVIF XML payload: {exc}"
        raise OnvifXmlError(msg) from exc


def _parse_bool_value(raw: str | None) -> bool | None:
    if raw is None:
        return None
    val = raw.strip().lower()
    if val in {"true", "1", "yes"}:
        return True
    if val in {"false", "0", "no"}:
        return False
    return None


def classify_onvif_topic(topic: str) -> OnvifEventType | None:
    """Map a raw ONVIF topic string to a normalized event type, if recognized."""
    normalized = topic.strip().lower()
    if not normalized:
        return None
    # Strip any namespace prefixes (e.g. tns1:) segment by segment.
    segments = [seg.split(":", 1)[-1] for seg in normalized.split("/") if seg]
    clean = "/".join(segments)
    for event_type, keywords in _TOPIC_KEYWORDS:
        if any(keyword in clean for keyword in keywords):
            return event_type
    return None


def parse_system_utc_time(xml_bytes: bytes) -> datetime | None:
    """Extract UTC datetime from a GetSystemDateAndTime SOAP response."""
    root = _parse_xml_safely(xml_bytes)
    utc_el = next((el for el in root.iter() if _local_name(el.tag) == "UTCDateTime"), None)
    if utc_el is None:
        return None

    values: dict[str, int] = {}
    for el in utc_el.iter():
        name = _local_name(el.tag)
        if name in {"Year", "Month", "Day", "Hour", "Minute", "Second"} and el.text:
            try:
                values[name] = int(el.text.strip())
            except ValueError:
                return None
    required = {"Year", "Month", "Day", "Hour", "Minute", "Second"}
    if not required.issubset(values):
        return None
    try:
        return datetime(
            values["Year"],
            values["Month"],
            values["Day"],
            values["Hour"],
            values["Minute"],
            values["Second"],
            tzinfo=UTC,
        )
    except ValueError:
        return None


def extract_events_xaddr(xml_bytes: bytes) -> str | None:
    """Extract the ONVIF Events service XAddr from GetServices or GetCapabilities."""
    root = _parse_xml_safely(xml_bytes)
    for service_el in root.iter():
        if _local_name(service_el.tag) != "Service":
            continue
        namespace = ""
        xaddr = ""
        for child in service_el:
            child_name = _local_name(child.tag)
            if child_name == "Namespace" and child.text:
                namespace = child.text.strip().rstrip("/")
            elif child_name == "XAddr" and child.text:
                xaddr = child.text.strip()
        if namespace == _EVENTS_NAMESPACE and xaddr:
            return xaddr

    for events_el in root.iter():
        if _local_name(events_el.tag) != "Events":
            continue
        for child in events_el:
            if _local_name(child.tag) == "XAddr" and child.text:
                return child.text.strip()
    return None


def extract_subscription_address(xml_bytes: bytes) -> str | None:
    """Extract the PullPoint subscription Address URL from CreatePullPointSubscription."""
    root = _parse_xml_safely(xml_bytes)
    for sub_el in root.iter():
        if _local_name(sub_el.tag) != "SubscriptionReference":
            continue
        for el in sub_el.iter():
            if _local_name(el.tag) == "Address" and el.text:
                return el.text.strip()
    return None


def parse_event_topics(xml_bytes: bytes) -> tuple[str, ...]:
    """Walk TopicSet in GetEventPropertiesResponse and return unique topic paths."""
    root = _parse_xml_safely(xml_bytes)
    topic_set = next((el for el in root.iter() if _local_name(el.tag) == "TopicSet"), None)
    if topic_set is None:
        return ()

    discovered: list[str] = []
    seen: set[str] = set()

    def _walk(node: ET.Element, prefix: list[str]) -> None:
        for child in node:
            name = _local_name(child.tag)
            path = [*prefix, name]
            is_topic_attr = any(
                _local_name(k) == "topic" and v.strip().lower() == "true"
                for k, v in child.attrib.items()
            )
            if is_topic_attr or len(child) == 0:
                full = "/".join(path)
                if full not in seen:
                    seen.add(full)
                    discovered.append(full)
            if len(child) > 0:
                _walk(child, path)

    _walk(topic_set, [])
    return tuple(discovered)


def parse_pull_messages(xml_bytes: bytes) -> list[OnvifNotificationEvent]:
    """Parse recognized ONVIF events from a PullMessages SOAP response."""
    root = _parse_xml_safely(xml_bytes)
    events: list[OnvifNotificationEvent] = []
    for msg_el in root.iter():
        if _local_name(msg_el.tag) != "NotificationMessage":
            continue
        topic_el = next((el for el in msg_el.iter() if _local_name(el.tag) == "Topic"), None)
        if topic_el is None or not topic_el.text:
            continue
        topic = topic_el.text.strip()
        event_type = classify_onvif_topic(topic)
        if event_type is None:
            continue

        inner_msg = next(
            (el for el in msg_el.iter() if _local_name(el.tag) == "Message" and el.attrib),
            None,
        )
        if inner_msg is None:
            inner_msg = next((el for el in msg_el.iter() if _local_name(el.tag) == "Message"), None)
        prop_op = inner_msg.attrib.get("PropertyOperation") if inner_msg is not None else None

        active: bool | None = None
        for item_el in msg_el.iter():
            if _local_name(item_el.tag) != "SimpleItem":
                continue
            item_name = item_el.attrib.get("Name", "").strip().lower()
            if item_name in _BOOL_ITEM_NAMES:
                parsed = _parse_bool_value(item_el.attrib.get("Value"))
                if parsed is not None:
                    active = parsed
                    break
        if active is None:
            continue
        events.append(
            OnvifNotificationEvent(
                topic=topic,
                event_type=event_type,
                active=active,
                property_operation=prop_op,
            )
        )
    return events
```

In `src/ipcamera/domain/models.py`:
- Import `OnvifConfig` from `ipcamera.domain.onvif_events`.
- Add `onvif: OnvifConfig = Field(default_factory=OnvifConfig)` right after `vision: VisionConfig = Field(default_factory=VisionConfig)` on `Camera`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/domain/test_onvif_events.py -v`  
Expected: PASS (all tests green).

---

### Task 2: Application Port & Zero-Dependency SSRF-Guarded SOAP 1.2 PullPoint Client

**Files:**
- Modify: `src/ipcamera/application/ports.py`
- Create: `src/ipcamera/infrastructure/onvif_client.py`
- Test: `tests/infrastructure/test_onvif_client.py`

- [ ] **Step 1: Write the failing client tests**

Create `tests/infrastructure/test_onvif_client.py` using `httpx.MockTransport` and a deterministic resolver (`lambda host, port: [(None, None, None, None, (host, port))]`) covering:
1. `probe()` succeeds with `GetSystemDateAndTime` + `GetServices` + `GetEventProperties` + `CreatePullPointSubscription` + `Unsubscribe`, returning `ok=True`, discovered `topics`, and `supported_types`.
2. `probe()` falls back to `GetCapabilities` when `GetServices` omits Events XAddr.
3. `probe()` retries once with HTTP Digest auth on `401`.
4. `probe()` rejects an `Events` XAddr pointing to a different host (same-host pinning) or loopback (`127.0.0.1:1984`).
5. `stream_events()` yields parsed `PullMessages` events, sends `Renew` when elapsed time crosses the renew interval, and always sends `Unsubscribe` in `finally` on cancellation/exit.
6. Oversized HTTP response (> `MAX_ONVIF_XML_BYTES`) is aborted and fails safely without crashing.
7. WS-Security header includes `PasswordDigest` matching `Base64(SHA1(nonce + created + password))` with camera clock offset applied.
8. Credential values never appear in returned `detail` strings on failure.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/infrastructure/test_onvif_client.py -v`  
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.infrastructure.onvif_client'`.

- [ ] **Step 3: Add `OnvifEventSource` port and implement `OnvifPullPointClient`**

In `src/ipcamera/application/ports.py`:
- Import `OnvifNotificationEvent, OnvifProbeResult` from `ipcamera.domain.onvif_events`.
- Add:

```python
class OnvifEventSource(Protocol):
    """Probes and streams camera-side ONVIF PullPoint notification events."""

    async def probe(
        self,
        camera: Camera,
        *,
        port_override: int | None = None,
    ) -> OnvifProbeResult:
        """Probe ONVIF event capabilities and verify PullPoint subscription support."""
        ...

    def stream_events(self, camera: Camera) -> AsyncIterator[list[OnvifNotificationEvent]]:
        """Yield parsed ONVIF event batches from a long-lived PullPoint subscription."""
        ...
```

Create `src/ipcamera/infrastructure/onvif_client.py`:
- Internal helper `_extract_rtsp_endpoint(rtsp_url: str) -> tuple[str, str, str]` using stdlib `urllib.parse.urlsplit` + `unquote` (no import from `delivery`).
- Internal helper `_format_host(host: str) -> str` (wraps IPv6 literals containing `:` in `[...]`).
- Internal helper `_normalize_host(host: str) -> str` (strips brackets, trailing dot, lowercases).
- Internal helper `build_wsse_header(username: str, password: str, now_utc: datetime, nonce: bytes | None = None) -> str`: XML-escapes username and builds `<wsse:Security>` with `PasswordDigest`, `Nonce`, and `Created`.
- Internal helper `_build_soap_envelope(body_xml: str, *, security_header: str = "", action: str | None = None, to_url: str | None = None) -> bytes` using SOAP 1.2 namespace `http://www.w3.org/2003/05/soap-envelope` and WS-Addressing headers (`wsa:Action`, `wsa:To`) when provided.
- `OnvifPullPointClient`:
  - `__init__(self, *, allowed_loopback_ports: frozenset[int] = frozenset(), resolver: HostResolver | None = None, http_transport: httpx.AsyncBaseTransport | None = None, clock_fn: Callable[[], datetime] | None = None, monotonic_fn: Callable[[], float] = time.monotonic, pull_timeout_seconds: int = 10, renew_interval_seconds: float = 30.0) -> None`
  - `_validate_target_url(self, url: str, expected_host: str) -> str`: runs `validate_outbound_url(url, allowed_loopback_ports=self._allowed_loopback_ports, resolver=self._resolver)` AND raises `OutboundTargetError("ONVIF redirect host mismatch")` if `_normalize_host(urlsplit(url).hostname or "") != _normalize_host(expected_host)`.
  - `_post_soap(self, client: httpx.AsyncClient, url: str, expected_host: str, body_xml: str, *, username: str, password: str, clock_offset: float, timeout: float, action: str | None = None, include_auth: bool = True) -> bytes`:
    - Validates URL with `_validate_target_url`.
    - Streams response via `client.stream("POST", ...)` reading chunks up to `MAX_ONVIF_XML_BYTES + 1` (raises `OnvifXmlError` if exceeded).
    - On HTTP `401` with `include_auth=True` and credentials present, retries once using `httpx.DigestAuth(username, password)` without WS-Security header.
    - Sanitizes any error text by scrubbing `password` before raising/returning.
  - `_sync_clock_offset(self, client, device_url, expected_host) -> float`: sends unauthenticated `GetSystemDateAndTime` (timeout `3.0s`), returns `(cam_utc - local_utc).total_seconds()`, falls back to `0.0` on any failure.
  - `_discover_events_url(self, ...) -> str`: sends `GetServices` (`IncludeCapability=false`), falls back to `GetCapabilities` (`Category=Events`), validates returned URL against SSRF + same-host pinning.
  - `probe(self, camera, *, port_override=None) -> OnvifProbeResult`: executes clock sync → discovery → `GetEventProperties` → `CreatePullPointSubscription(PT30S)` → best-effort `Unsubscribe(2s)`, returns friendly Dutch `detail` string (never containing passwords).
  - `stream_events(self, camera) -> AsyncIterator[list[OnvifNotificationEvent]]`: opens `httpx.AsyncClient(follow_redirects=False, transport=self._transport)`, syncs clock, discovers Events XAddr, creates subscription (`PT60S`), loops `PullMessages(Timeout=PT{pull_timeout_seconds}S, MessageLimit=16)` (HTTP timeout `pull_timeout_seconds + 8.0`), calls `Renew(PT60S)` every `renew_interval_seconds`, and in `finally` sends best-effort `Unsubscribe` (`2.0s` timeout).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/infrastructure/test_onvif_client.py -v`  
Expected: PASS (all tests green).

---

### Task 3: `OnvifEventMonitorService` & Dutch Notification Labels

**Files:**
- Create: `src/ipcamera/application/onvif_monitor.py`
- Modify: `src/ipcamera/infrastructure/notifier.py`
- Test: `tests/application/test_onvif_monitor.py`

- [ ] **Step 1: Write the failing monitor tests**

Create `tests/application/test_onvif_monitor.py` with fake `Clock`, fake `OnvifEventSource`, fake `ClipRecorder`, fake `ClipRepository`, and fake `Notifier` covering:
1. `PropertyOperation="Initialized"` events with `active=True` do NOT start a recording.
2. Unselected event types are ignored when `camera.onvif.events` is non-empty; empty list matches all 4 types.
3. Matching active `motion` event starts `recorder.start(..., trigger_reason="motion", holder="onvif")`, saves finalized clip when done, and dispatches `NotificationEvent` only when `camera.notifications_enabled` is `True`.
4. Subsequent matching event within `record_duration_seconds` extends `recording_until` by `extend_tail_seconds` capped at `started_at + max_duration_seconds` when `extend_on_retrigger=True`.
5. Active `_recording_watcher` finalizes recording at `min(until, hard_cap)` even when no further `PullMessages` batches arrive.
6. `cooldown_seconds` blocks immediate re-trigger after a recording ends.
7. `start_camera` skips cameras when `enabled=False`, `triggers_enabled=False`, or `onvif.enabled=False`.
8. `stop_all()` cancels tasks, finalizes active recordings, and drains `BackgroundTaskGroup`.
9. Reconnect backoff advances `3 → 6 → 12 → 30` seconds on repeated stream errors.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/application/test_onvif_monitor.py -v`  
Expected: FAIL with `ModuleNotFoundError: No module named 'ipcamera.application.onvif_monitor'`.

- [ ] **Step 3: Implement `src/ipcamera/application/onvif_monitor.py` and update `notifier.py`**

Create `src/ipcamera/application/onvif_monitor.py` mirroring `src/ipcamera/application/vision_monitor.py`:
- `_RECORDER_HOLDER = "onvif"`
- `_BACKOFF_STEPS_SECONDS = (3.0, 6.0, 12.0, 30.0)`
- `_WATCHER_INTERVAL_SECONDS = 1.0`
- `OnvifStatusEvent` frozen slotted dataclass:
  - `camera_id: str`
  - `timestamp: datetime`
  - `event_type: str | None = None`
  - `recording: bool = False`
  - `remaining_seconds: float | None = None`
  - `max_remaining_seconds: float | None = None`
  - `trigger_reason: str | None = None`
- `OnvifEventMonitorService`:
  - `__init__(self, clock: Clock, event_source: OnvifEventSource, recorder: ClipRecorder | None = None, clip_repo: ClipRepository | None = None, on_status: Callable[[OnvifStatusEvent], None] | None = None, notifier: Notifier | None = None, *, sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None`
  - Manages `_tasks` (stream loops), `_watchers` (1s active-recording countdown/stop tasks), `_recording_started_at`, `_recording_until`, `_recording_hard_cap`, `_recording_reason`, `_cooldown_until`, `_bg_tasks = BackgroundTaskGroup()`.
  - `process_events(self, camera: Camera, events: list[OnvifNotificationEvent]) -> list[OnvifNotificationEvent]`: filters out `property_operation == "Initialized"`, `active is False`, and types not in `camera.onvif.events` (when non-empty). Starts/extends recording and emits `OnvifStatusEvent`.
  - `_ensure_watcher(camera_id)` spawns `_watch_recording(camera_id)` when recording starts; loop sleeps `_WATCHER_INTERVAL_SECONDS`, checks `now >= min(until, hard_cap)`, finalizes if expired, else emits countdown status.
  - `_run_camera_loop(camera_id)` iterates `self._event_source.stream_events(current)`, resets backoff index on a batch received, catches `Exception` (never `CancelledError`), logs warning/error, sleeps `_BACKOFF_STEPS_SECONDS[min(attempt, len - 1)]`.
  - `stop_camera` cancels both stream task and watcher task, finalizes active recording, clears cooldown state, emits idle status.

In `src/ipcamera/infrastructure/notifier.py`:
- Add to `_REASON_LABELS`:
  - `"motion": "Beweging gedetecteerd",`
  - `"pet": "Dier gedetecteerd",`
  - `"vehicle": "Voertuig gedetecteerd",`

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/application/test_onvif_monitor.py tests/infrastructure/test_notifier.py -v`  
Expected: PASS.

---

### Task 4: Delivery Wiring, Schemas, Broadcaster & API Endpoints

**Files:**
- Modify: `src/ipcamera/delivery/schemas.py`
- Modify: `src/ipcamera/delivery/broadcaster.py`
- Modify: `src/ipcamera/delivery/context.py`
- Modify: `src/ipcamera/delivery/routers/cameras.py`
- Modify: `src/ipcamera/delivery/routers/setup.py`
- Modify: `src/ipcamera/delivery/app.py`
- Test: `tests/delivery/test_api.py`

- [ ] **Step 1: Write the failing API tests**

Add tests to `tests/delivery/test_api.py`:
1. `test_patch_camera_onvif_persists_and_exposes_in_camera_and_setup_dtos`: PATCH `/api/cameras/cam_front/onvif` with `enabled=True, port=888, events=["motion", "person"]`, assert `200`, assert `onvif` matches in `GET /api/cameras` and `GET /api/setup/cameras`. Also test `422` when `max_duration_seconds < record_duration_seconds`, and `404` for unknown camera.
2. `test_post_onvif_test_returns_probe_result_and_respects_ssrf`: monkeypatch `ctx.onvif_client` with a fake `OnvifEventSource`, POST `/api/setup/cameras/cam_front/onvif/test` with `{"port": 8000}`, assert `200` and exact `OnvifTestOut` fields; also assert `400` when camera host resolves to blocked loopback (`127.0.0.1` without allowlist).
3. `test_onvif_broadcaster_payload`: verify `AudioStatusBroadcaster.publish_onvif()` emits expected JSON keys (`type: "onvif"`, `camera_id`, `event_type`, `recording`, `remaining_seconds`, `max_remaining_seconds`, `trigger_reason`).
4. Update `test_html_pages_share_consistent_pwa_meta_tags` line 704 from `"/static/styles.css?v=67"` to `"/static/styles.css?v=68"` (intentional asset cache-busting contract bump — executed together with Task 5).

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run pytest tests/delivery/test_api.py -k "onvif" -v`  
Expected: FAIL (404 on `/onvif` endpoints / missing `onvif` field).

- [ ] **Step 3: Wire schemas, broadcaster, context, routers, and app**

1. `src/ipcamera/delivery/schemas.py`:
   - Import `OnvifConfig, OnvifEventType` from `ipcamera.domain.onvif_events`.
   - Add `onvif: OnvifConfig = Field(default_factory=OnvifConfig)` to `CameraOut` and `SetupCameraOut` (and pass `onvif=camera.onvif` in both `from_domain()` methods).
   - Add `OnvifUpdateIn`, `OnvifTestIn`, and `OnvifTestOut`:
     - `OnvifUpdateIn`: all optional fields mirroring `OnvifConfig` (`enabled`, `port`, `events`, `record_duration_seconds`, `extend_tail_seconds`, `max_duration_seconds`, `cooldown_seconds`, `extend_on_retrigger`).
     - `OnvifTestIn`: `port: int | None = Field(default=None, ge=1, le=65535)`.
     - `OnvifTestOut`: `ok: bool`, `detail: str`, `events_url: str | None = None`, `topics: list[str] = Field(default_factory=list)`, `supported_types: list[OnvifEventType] = Field(default_factory=list)`.
2. `src/ipcamera/delivery/broadcaster.py`:
   - Import `OnvifStatusEvent` from `ipcamera.application.onvif_monitor`.
   - Add `publish_onvif(self, event: OnvifStatusEvent) -> None`.
3. `src/ipcamera/delivery/context.py`:
   - Import `OnvifEventMonitorService` and `OnvifEventSource`.
   - Add `onvif_monitor: OnvifEventMonitorService` and `onvif_client: OnvifEventSource` to `AppContext`.
4. `src/ipcamera/delivery/routers/cameras.py`:
   - Add `PATCH /api/cameras/{camera_id}/onvif` (merges partial update, validates `OnvifConfig`, upserts, restarts `ctx.onvif_monitor` when `ctx.start_monitor` is True, returns `CameraOut`).
   - In `toggle_camera_triggers`, also call `await ctx.onvif_monitor.restart_camera(updated_cam)`.
5. `src/ipcamera/delivery/routers/setup.py`:
   - Add `POST /api/setup/cameras/{camera_id}/onvif/test`: extracts `(host, _, _, _, _)` via `parse_rtsp_url(cam.rtsp_url)`, picks `port = payload.port or cam.onvif.port`, calls `await ctx.check_host(host, port, allow_unresolved=False)`, runs `await ctx.onvif_client.probe(cam, port_override=port)` inside `async with ctx.probe_semaphore`, returns `OnvifTestOut`.
   - Sync `ctx.onvif_monitor` on `create_setup_camera` (`start_camera`), `update_setup_camera` (`restart_camera` if `stream_changed` else `update_camera_metadata`), and `quick_update_setup_camera` (`restart_camera` if `enabled` changed else `update_camera_metadata`).
6. `src/ipcamera/delivery/app.py`:
   - Instantiate `onvif_client = OnvifPullPointClient(allowed_loopback_ports=allowed_loopback_ports)` and `onvif_monitor = OnvifEventMonitorService(clock=clock, event_source=onvif_client, recorder=recorder, clip_repo=storage, on_status=broadcaster.publish_onvif, notifier=notifier)`.
   - Pass both into `AppContext(...)`.
   - In `lifespan` startup: call `onvif_monitor.start_camera(cam)`.
   - In `lifespan` shutdown: call `await onvif_monitor.stop_all()` right after `await health_monitor.stop_all()` and `await vision_monitor.stop_all()`, **before** `await monitor.stop_all()`.

- [ ] **Step 4: Run targeted tests to verify they pass**

Run: `uv run pytest tests/delivery/test_api.py -k "onvif" -v`  
Expected: PASS.

---

### Task 5: Web UI (`/settings` ONVIF Tab, Live Badges, `/recordings` Pills & Cache-Busting)

**Files:**
- Modify: `src/ipcamera/delivery/static/settings.js`
- Modify: `src/ipcamera/delivery/static/app.js`
- Modify: `src/ipcamera/delivery/static/recordings.js`
- Modify: `src/ipcamera/delivery/static/styles.css`
- Modify: `src/ipcamera/delivery/static/index.html`
- Modify: `src/ipcamera/delivery/static/recordings.html`
- Modify: `src/ipcamera/delivery/static/settings.html`
- Modify: `src/ipcamera/delivery/static/info.html`
- Modify: `src/ipcamera/delivery/static/login.html`
- Modify: `src/ipcamera/delivery/static/sw.js`

- [ ] **Step 1: Update `styles.css`**

- Change `.settings-tabs` (`styles.css:3343`) to `grid-template-columns: repeat(4, minmax(0, 1fr));` and add `@container (max-width: 420px) { .settings-tabs { grid-template-columns: repeat(2, minmax(0, 1fr)); } }`.
- Add `.onvif-tag` matching `.vision-tag` with subtle emerald/teal border/background for clear visual distinction alongside `.ai-tag` and `.vision-tag`.
- Add `.clip-trigger-onvif` badge styling next to `.clip-trigger-vision`.
- Add `.onvif-topics-list` styling for compact mono topic pills displayed under `"Test ONVIF"`.

- [ ] **Step 2: Add the 4th `ONVIF` tab to `settings.js`**

- Add `summarizeOnvifShort(onvif)` (returns `"Uit"` or `Poort ${port}`) and append `ONVIF: Aan/Uit` in `summarizeCameraSubline(cam)`.
- Add tab button `<button data-tab="onvif">ONVIF <span data-pill="onvif">...</span></button>` between *Beeld* and *Verbinding*.
- Add pane `#onvif-pane-${cam.id}` with:
  - Enable checkbox (`name="onvif_enabled"`).
  - ONVIF port input (`name="onvif_port"`, `1–65535`, default `8000`) + brand preset pills (`Reolink 8000`, `Foscam 888`, `Hikvision 80`, `Tapo 2020`).
  - `"Test ONVIF"` button (`POST /api/setup/cameras/${cam.id}/onvif/test` with current input port), displaying `ok`/`detail` banner + discovered event-type badges + collapsible `<details>` list of raw topics.
  - Event checkboxes (`motion` Beweging, `person` Persoon, `pet` Dier, `vehicle` Voertuig).
  - Duration preset pills (`15s / 30s / 60s / 120s`) and extend toggle (`onvif_extend_on_retrigger`).
  - Advanced `<details>` for `extend_tail_seconds`, `max_duration_seconds`, `cooldown_seconds`.
- Bind autosave calls to `PATCH /api/cameras/${cam.id}/onvif` using the existing `scheduleSave` / `setAutosavePill` helpers, updating `cam.onvif` and the `onvif` tab pill/subline.

- [ ] **Step 3: Update Live view (`app.js`) and Recordings (`recordings.js`)**

- In `app.js`:
  - Add `motion: "beweging"`, `pet: "dier"`, `vehicle: "voertuig"` to `TRIGGER_REASON_LABELS`.
  - Add `ONVIF_EVENT_LABELS = { motion: "Beweging", person: "Persoon", pet: "Dier", vehicle: "Voertuig" }`.
  - Add `onvifActive = triggersOn && Boolean(cam.onvif && cam.onvif.enabled)` in `renderCameraCard`, `syncCameraTriggerUi`, and `ws.onmessage`'s `"triggers uit"` branch.
  - Add `detect-onvif-${esc(cam.id)}` icon in `.detect-icons` and `<span class="ai-tag onvif-tag hidden" id="onvif-${cam.id}"></span>` in `.detection-overlay`, included in `syncDetectionIdle`.
  - Track `onvifHoldUntil`, `onvifRecording`, `onvifRemaining`, `onvifMaxRemaining`, `onvifReason` in `camUi` and handle `msg.type === "onvif"` in `ws.onmessage` (displaying `Camera: Beweging` for 2.5s and `rec · beweging · Xs` when ONVIF drives recording).
- In `recordings.js`:
  - Add to `formatTriggerReason`:
    - `motion: { label: "Beweging", kind: "onvif" }`
    - `pet: { label: "Dier", kind: "ai" }`
    - `vehicle: { label: "Voertuig", kind: "vision" }`

- [ ] **Step 4: Bump asset `?v=` query strings & Service Worker cache**

- All 5 HTML files: `styles.css?v=67` → `styles.css?v=68`.
- `index.html`: `app.js?v=72` → `app.js?v=73`.
- `settings.html`: `settings.js?v=45` → `settings.js?v=46`.
- `recordings.html`: `recordings.js?v=33` → `recordings.js?v=34`.
- `sw.js`: `ipcamera-shell-v5` → `ipcamera-shell-v6`.

- [ ] **Step 5: Verify JS syntax and frontend tests**

Run: `node --check src/ipcamera/delivery/static/*.js && node --test tests/frontend/*.mjs`  
Expected: exit `0`, all frontend tests pass.

---

### Task 6: Documentation

**Files:**
- Modify: `docs/configuration.md`
- Modify: `docs/ROADMAP.md`
- Modify: `CHANGELOG.md`

- [ ] **Step 1: Update `docs/configuration.md`, `docs/ROADMAP.md`, and `CHANGELOG.md`**

- `docs/configuration.md` (English): add an `onvif` YAML block example (generic `cam1` / `192.0.2.10`), field reference table (`enabled`, `port`, `events`, `record_duration_seconds`, `extend_tail_seconds`, `max_duration_seconds`, `cooldown_seconds`, `extend_on_retrigger`), and common vendor ONVIF ports (`8000` Reolink, `888` Foscam, `80` Hikvision/Dahua, `2020` Tapo).
- `docs/ROADMAP.md` (English): move `ONVIF Event Integration` from *Backlog* to *Completed Sprints* under *Sprint 3 — Operations, Storage & Notifications (Completed)* (marked `[x]`).
- `CHANGELOG.md` (Dutch): add bullet under `[Unreleased]` summarizing ONVIF PullPoint event integration, `"Test ONVIF"`, live/recording badges, and SSRF same-host pinning.

---

### Task 7: Final Verification

- [ ] **Step 1: Run full project check suite**

Run: `make check`  
Expected: `ruff check`, `mypy`, `pytest`, `node --check`, and `node --test` all exit `0`.

- [ ] **Step 2: Inspect diff scope and report unverified live checks**

Run: `git status --short && git diff --stat`  
Expected: only files listed in the File Map are modified/created; no secrets, `.env`, `cameras.yaml`, or real camera names/IPs appear anywhere.  
Explicitly remind Erik what remains unverified on live hardware (testing ONVIF connectivity against real cameras via `"Test ONVIF"`, confirming camera-side `motion`/`person`/`pet`/`vehicle` recordings include pre-roll footage, and checking Pi 5 CPU/memory). Do NOT commit or push.

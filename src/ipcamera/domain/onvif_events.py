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


def extract_soap_fault(xml_bytes: bytes) -> tuple[str | None, str | None]:
    """Extract (subcode, reason) from a SOAP 1.2 Fault response, if present."""
    if not xml_bytes:
        return None, None
    try:
        root = _parse_xml_safely(xml_bytes)
    except OnvifXmlError:
        return None, None
    fault_el = next((el for el in root.iter() if _local_name(el.tag) == "Fault"), None)
    if fault_el is None:
        return None, None

    subcode: str | None = None
    for el in fault_el.iter():
        if _local_name(el.tag) != "Subcode":
            continue
        for child in el:
            if _local_name(child.tag) == "Value" and child.text:
                raw_val = child.text.strip()
                if raw_val:
                    subcode = raw_val.split(":", 1)[-1]

    reason: str | None = None
    for el in fault_el.iter():
        if _local_name(el.tag) != "Reason":
            continue
        for child in el:
            if _local_name(child.tag) == "Text" and child.text:
                text = child.text.strip()
                if text:
                    reason = text[:200]
                    break
        if reason is not None:
            break
    return subcode, reason


def parse_event_topics(xml_bytes: bytes) -> tuple[str, ...]:
    """Walk TopicSet in GetEventPropertiesResponse and return unique leaf event topics."""
    root = _parse_xml_safely(xml_bytes)
    topic_set = next((el for el in root.iter() if _local_name(el.tag) == "TopicSet"), None)
    if topic_set is None:
        return ()

    discovered: list[str] = []
    seen: set[str] = set()

    def _walk(node: ET.Element, prefix: list[str]) -> None:
        for child in node:
            name = _local_name(child.tag)
            if name == "MessageDescription":
                continue
            path = [*prefix, name]
            sub_topics = [c for c in child if _local_name(c.tag) != "MessageDescription"]
            has_msg_desc = len(sub_topics) != len(child)
            if has_msg_desc or not sub_topics:
                full = "/".join(path)
                if full not in seen:
                    seen.add(full)
                    discovered.append(full)
            if sub_topics:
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

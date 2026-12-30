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
    extract_soap_fault,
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
    assert cfg.extend_tail_seconds == 15.0
    assert cfg.max_duration_seconds == 120.0
    assert cfg.cooldown_seconds == 5.0
    assert cfg.extend_on_retrigger is True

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


def test_parse_event_topics_skips_message_description_and_container_nodes() -> None:
    props_xml = b"""
    <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                xmlns:tev="http://www.onvif.org/ver10/events/wsdl"
                xmlns:wstop="http://docs.oasis-open.org/wsn/t-1"
                xmlns:tns1="http://www.onvif.org/ver10/topics"
                xmlns:tt="http://www.onvif.org/ver10/schema">
      <s:Body>
        <tev:GetEventPropertiesResponse>
          <wstop:TopicSet>
            <tns1:RuleEngine wstop:topic="true">
              <CellMotionDetector wstop:topic="true">
                <Motion wstop:topic="true">
                  <tt:MessageDescription IsProperty="true">
                    <tt:Source>
                      <tt:SimpleItemDescription
                        Name="VideoSourceConfigurationToken" Type="tt:ReferenceToken" />
                    </tt:Source>
                    <tt:Data>
                      <tt:SimpleItemDescription Name="IsMotion" Type="xsd:boolean" />
                    </tt:Data>
                  </tt:MessageDescription>
                </Motion>
              </CellMotionDetector>
            </tns1:RuleEngine>
            <tns1:VideoSource>
              <MotionAlarm wstop:topic="true">
                <tt:MessageDescription>
                  <tt:Data>
                    <tt:SimpleItemDescription Name="State" Type="xsd:boolean" />
                  </tt:Data>
                </tt:MessageDescription>
              </MotionAlarm>
            </tns1:VideoSource>
          </wstop:TopicSet>
        </tev:GetEventPropertiesResponse>
      </s:Body>
    </s:Envelope>
    """
    assert parse_event_topics(props_xml) == (
        "RuleEngine/CellMotionDetector/Motion",
        "VideoSource/MotionAlarm",
    )


def test_extract_soap_fault_parses_subcode_and_reason() -> None:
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
    assert extract_soap_fault(fault_xml) == (
        "ActionNotSupported",
        "Optional Action Not Implemented",
    )
    assert extract_soap_fault(b"") == (None, None)
    assert extract_soap_fault(b"not xml") == (None, None)

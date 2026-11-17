"""Vision object-detection categories mapped to COCO / YOLO class IDs."""

from dataclasses import dataclass
from enum import StrEnum


class VisionClass(StrEnum):
    """User-facing object categories supported for vision triggers."""

    PERSON = "person"
    CAT = "cat"
    DOG = "dog"


COCO_ID_TO_VISION_CLASS: dict[int, VisionClass] = {
    0: VisionClass.PERSON,
    15: VisionClass.CAT,
    16: VisionClass.DOG,
}


@dataclass(frozen=True, slots=True)
class BoundingBox:
    """Normalized [0.0, 1.0] bounding box coordinates."""

    x1: float
    y1: float
    x2: float
    y2: float


@dataclass(frozen=True, slots=True)
class VisionDetection:
    """Detected object in a camera video frame."""

    label: str
    confidence: float
    category: VisionClass
    bbox: BoundingBox

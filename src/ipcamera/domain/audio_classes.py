"""Audio classification categories mapped to Google AudioSet / YAMNet labels."""

from dataclasses import dataclass
from enum import StrEnum


class AudioClassGroup(StrEnum):
    """User-facing sound categories supported for trigger filtering."""

    SPEECH = "speech"
    CAT = "cat"
    DOG = "dog"
    DOORBELL = "doorbell"
    ALARM = "alarm"
    IMPACT = "impact"


AUDIOSET_TO_GROUP: dict[str, AudioClassGroup] = {
    # Speech
    "Speech": AudioClassGroup.SPEECH,
    "Child speech, kid speaking": AudioClassGroup.SPEECH,
    "Conversation": AudioClassGroup.SPEECH,
    "Narration, monologue": AudioClassGroup.SPEECH,
    "Babbling": AudioClassGroup.SPEECH,
    "Shout": AudioClassGroup.SPEECH,
    "Yell": AudioClassGroup.SPEECH,
    "Screaming": AudioClassGroup.SPEECH,
    "Whispering": AudioClassGroup.SPEECH,
    "Laughter": AudioClassGroup.SPEECH,
    # Cat
    "Cat": AudioClassGroup.CAT,
    "Purr": AudioClassGroup.CAT,
    "Meow": AudioClassGroup.CAT,
    "Hiss": AudioClassGroup.CAT,
    "Caterwaul": AudioClassGroup.CAT,
    # Dog
    "Dog": AudioClassGroup.DOG,
    "Bark": AudioClassGroup.DOG,
    "Yip": AudioClassGroup.DOG,
    "Howl": AudioClassGroup.DOG,
    "Bow-wow": AudioClassGroup.DOG,
    "Growling": AudioClassGroup.DOG,
    "Whimper (dog)": AudioClassGroup.DOG,
    # Doorbell
    "Doorbell": AudioClassGroup.DOORBELL,
    "Ding-dong": AudioClassGroup.DOORBELL,
    # Alarm / Glass
    "Alarm": AudioClassGroup.ALARM,
    "Siren": AudioClassGroup.ALARM,
    "Smoke detector, smoke alarm": AudioClassGroup.ALARM,
    "Glass": AudioClassGroup.ALARM,
    "Shatter": AudioClassGroup.ALARM,
    # Impact / Bang
    "Bang": AudioClassGroup.IMPACT,
    "Slam": AudioClassGroup.IMPACT,
    "Knock": AudioClassGroup.IMPACT,
    "Explosion": AudioClassGroup.IMPACT,
}


@dataclass(frozen=True, slots=True)
class AudioClassification:
    """Top detected sound classification for an audio window."""

    label: str
    confidence: float
    category: AudioClassGroup | None = None

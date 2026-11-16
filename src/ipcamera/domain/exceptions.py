"""Domain exceptions for the IP camera system."""


class IpCameraError(Exception):
    """Base exception for all domain errors."""


class CameraNotFoundError(IpCameraError):
    """Raised when a requested camera ID does not exist."""


class ClipNotFoundError(IpCameraError):
    """Raised when a requested recording clip ID does not exist."""


class RecorderError(IpCameraError):
    """Raised when clip recording fails."""

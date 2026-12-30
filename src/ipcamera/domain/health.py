"""Pure domain state machine for camera reachability and hysteresis tracking."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class CameraHealthStatus(StrEnum):
    """Reported reachability state for an enabled camera."""

    CHECKING = "checking"
    ONLINE = "online"
    OFFLINE = "offline"


class CameraHealthTransition(StrEnum):
    """Alert-worthy state change emitted after evaluating a health probe."""

    NONE = "none"
    WENT_OFFLINE = "went_offline"
    RECOVERED = "recovered"


@dataclass(frozen=True, slots=True)
class CameraHealthSnapshot:
    """Immutable view of a camera's current reachability state."""

    camera_id: str
    status: CameraHealthStatus
    offline_since: datetime | None = None
    last_seen_at: datetime | None = None
    checked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CameraHealthUpdate:
    """Outcome of recording a single camera health check."""

    snapshot: CameraHealthSnapshot
    transition: CameraHealthTransition
    status_changed: bool


@dataclass(slots=True)
class _CameraHealthState:
    registered_at: datetime
    status: CameraHealthStatus = CameraHealthStatus.CHECKING
    first_failure_at: datetime | None = None
    offline_since: datetime | None = None
    last_seen_at: datetime | None = None
    checked_at: datetime | None = None
    recovery_streak: int = 0


class CameraHealthTracker:
    """Tracks per-camera reachability with startup grace and double hysteresis."""

    def __init__(
        self,
        *,
        startup_grace_seconds: float = 60.0,
        recovery_checks: int = 2,
    ) -> None:
        self._startup_grace_seconds = max(0.0, startup_grace_seconds)
        self._recovery_checks = max(1, recovery_checks)
        self._states: dict[str, _CameraHealthState] = {}

    def register(self, camera_id: str, now: datetime) -> None:
        """Ensure tracking state exists for ``camera_id`` without resetting history."""
        if camera_id not in self._states:
            self._states[camera_id] = _CameraHealthState(registered_at=now)

    def remove(self, camera_id: str) -> None:
        """Drop tracking state for a disabled or deleted camera."""
        self._states.pop(camera_id, None)

    def snapshot(self, camera_id: str) -> CameraHealthSnapshot:
        """Return the latest known snapshot, defaulting to ``checking`` if unknown."""
        state = self._states.get(camera_id)
        if state is None:
            return CameraHealthSnapshot(
                camera_id=camera_id,
                status=CameraHealthStatus.CHECKING,
            )
        return CameraHealthSnapshot(
            camera_id=camera_id,
            status=state.status,
            offline_since=state.offline_since,
            last_seen_at=state.last_seen_at,
            checked_at=state.checked_at,
        )

    def counts(self, camera_ids: list[str]) -> tuple[int, int]:
        """Return ``(online_count, offline_count)`` for the given enabled camera IDs."""
        online = 0
        offline = 0
        for camera_id in camera_ids:
            status = self.snapshot(camera_id).status
            if status == CameraHealthStatus.ONLINE:
                online += 1
            elif status == CameraHealthStatus.OFFLINE:
                offline += 1
        return online, offline

    def record(
        self,
        camera_id: str,
        *,
        healthy: bool,
        now: datetime,
        offline_grace_seconds: float,
    ) -> CameraHealthUpdate:
        """Apply one probe result and report any status change or alert transition."""
        state = self._states.setdefault(camera_id, _CameraHealthState(registered_at=now))
        prev_status = state.status
        state.checked_at = now
        transition = CameraHealthTransition.NONE

        if healthy:
            state.last_seen_at = now
            state.first_failure_at = None
            if state.status == CameraHealthStatus.CHECKING:
                state.status = CameraHealthStatus.ONLINE
                state.offline_since = None
                state.recovery_streak = 0
            elif state.status == CameraHealthStatus.OFFLINE:
                state.recovery_streak += 1
                if state.recovery_streak >= self._recovery_checks:
                    state.status = CameraHealthStatus.ONLINE
                    state.offline_since = None
                    state.recovery_streak = 0
                    transition = CameraHealthTransition.RECOVERED
            else:
                state.recovery_streak = 0
        else:
            state.recovery_streak = 0
            if state.first_failure_at is None:
                state.first_failure_at = now
            in_startup_grace = (
                state.last_seen_at is None
                and (now - state.registered_at).total_seconds() < self._startup_grace_seconds
            )
            failure_elapsed = (now - state.first_failure_at).total_seconds()
            if (
                not in_startup_grace
                and state.status != CameraHealthStatus.OFFLINE
                and failure_elapsed >= max(0.0, offline_grace_seconds)
            ):
                state.status = CameraHealthStatus.OFFLINE
                state.offline_since = state.first_failure_at
                transition = CameraHealthTransition.WENT_OFFLINE

        return CameraHealthUpdate(
            snapshot=self.snapshot(camera_id),
            transition=transition,
            status_changed=state.status != prev_status,
        )

"""System UTC clock implementation."""

from datetime import UTC, datetime


class SystemClock:
    """Provides timezone-aware UTC timestamps."""

    def now(self) -> datetime:
        """Return the current UTC datetime."""
        return datetime.now(UTC)

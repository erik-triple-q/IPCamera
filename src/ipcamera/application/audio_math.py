"""Pure PCM16 audio level calculations in dBFS."""

import math

import numpy as np

_INT16_MAX = 32768.0
_MIN_DBFS = -90.0


def pcm16_to_dbfs(pcm_bytes: bytes) -> tuple[float, float]:
    """Compute (rms_dbfs, peak_dbfs) from signed 16-bit little-endian PCM bytes."""
    usable_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable_len == 0:
        return _MIN_DBFS, _MIN_DBFS

    samples = np.frombuffer(pcm_bytes[:usable_len], dtype="<i2").astype(np.float64)
    rms = float(np.sqrt(np.mean(samples * samples)))
    peak = float(np.max(np.abs(samples)))
    rms_dbfs = max(_MIN_DBFS, 20.0 * math.log10(rms / _INT16_MAX)) if rms > 0.0 else _MIN_DBFS
    peak_dbfs = max(_MIN_DBFS, 20.0 * math.log10(peak / _INT16_MAX)) if peak > 0.0 else _MIN_DBFS
    return round(rms_dbfs, 2), round(peak_dbfs, 2)

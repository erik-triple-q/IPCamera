"""YAML-backed camera repository with environment variable expansion."""

import os
import re
from pathlib import Path
from typing import Any

import yaml

from ipcamera.domain.models import Camera
from ipcamera.infrastructure.sqlite_repo import SqliteStorage

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


def _expand_env(value: str) -> str:
    return _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), value)


class YamlCameraRepository:
    """Loads camera definitions from YAML and merges persisted trigger overrides."""

    def __init__(self, cameras_file: Path, storage: SqliteStorage) -> None:
        self._cameras_file = cameras_file
        self._storage = storage
        self._cameras: dict[str, Camera] = {}
        self._reload()

    def _reload(self) -> None:
        loaded: dict[str, Camera] = {}
        if self._cameras_file.exists():
            raw: dict[str, Any] = (
                yaml.safe_load(self._cameras_file.read_text(encoding="utf-8")) or {}
            )
            for item in raw.get("cameras", []):
                if "rtsp_url" in item and isinstance(item["rtsp_url"], str):
                    item["rtsp_url"] = _expand_env(item["rtsp_url"])
                if item.get("sub_rtsp_url") and isinstance(item["sub_rtsp_url"], str):
                    item["sub_rtsp_url"] = _expand_env(item["sub_rtsp_url"])
                cam = Camera.model_validate(item)
                loaded[cam.id] = cam

        # Apply persisted camera setup overrides (including newly added cameras)
        for cam_id, cam_override in self._storage.load_camera_configs().items():
            loaded[cam_id] = cam_override

        # Apply persisted audio trigger overrides
        for cam_id, trig in self._storage.load_trigger_configs().items():
            if cam_id in loaded:
                loaded[cam_id] = loaded[cam_id].model_copy(update={"audio_trigger": trig})

        self._cameras = loaded

    def list_all(self) -> list[Camera]:
        """Return all configured cameras sorted by sort_order then name."""
        return sorted(
            self._cameras.values(),
            key=lambda c: (c.sort_order, c.name.lower()),
        )

    def get(self, camera_id: str) -> Camera | None:
        """Return a camera by ID, or None if not found."""
        return self._cameras.get(camera_id)

    def upsert(self, camera: Camera) -> None:
        """Update in-memory camera and persist its full configuration and trigger."""
        self._cameras[camera.id] = camera
        self._storage.save_camera_config(camera)
        self._storage.save_trigger_config(camera.id, camera.audio_trigger)

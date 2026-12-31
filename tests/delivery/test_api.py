"""Integration tests for FastAPI delivery routes."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pytest import LogCaptureFixture, MonkeyPatch

from ipcamera.application.onvif_monitor import OnvifStatusEvent
from ipcamera.delivery import app as app_module
from ipcamera.delivery.app import create_app
from ipcamera.delivery.broadcaster import AudioStatusBroadcaster
from ipcamera.domain.models import Camera, RecordingClip
from ipcamera.domain.onvif_events import OnvifEventType, OnvifProbeResult
from ipcamera.infrastructure.rtsp_probe import ProbeResult
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage


def _make_client(tmp_path: Path, *, auth_enabled: bool = False) -> TestClient:
    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text(
        """
cameras:
  - id: cam_front
    name: "Front Door Camera"
    vendor: "generic"
    model: "Bullet-4MP"
    rtsp_url: "rtsp://admin:supersecret@192.0.2.100:554/h264Preview_01_main"
    enabled: true
  - id: cam_garden
    name: "Garden Camera"
    vendor: "generic"
    model: "X5"
    rtsp_url: "rtsp://admin:supersecret@192.0.2.101:88/videoMain"
    enabled: false
""",
        encoding="utf-8",
    )
    settings = AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
        auth_enabled=auth_enabled,
        auth_username="admin",
        auth_password="ipcamera",
    )
    app = create_app(settings=settings, start_monitor=False)
    return TestClient(app)


def test_index_and_recordings_serve_html(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "IPCamera Monitor" in resp.text
        assert "/static/playback-compat.js?v=1" in resp.text

        rec_resp = client.get("/recordings")
        assert rec_resp.status_code == 200
        assert "Opnames" in rec_resp.text
        assert "/static/playback-compat.js?v=1" in rec_resp.text

        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {
            "status": "ok",
            "db_ok": True,
            "cameras": 1,
            "online_cameras": 0,
            "offline_cameras": 0,
        }


def test_list_cameras_hides_rtsp_credentials(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        resp = client.get("/api/cameras")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["id"] == "cam_front"
        assert "rtsp_url" not in data[0]
        assert "supersecret" not in resp.text


def test_patch_trigger_updates_and_persists_config(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        resp = client.patch(
            "/api/cameras/cam_front/trigger",
            json={"threshold_dbfs": -25.0, "record_duration_seconds": 45.0},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["audio_trigger"]["threshold_dbfs"] == -25.0
        assert body["audio_trigger"]["record_duration_seconds"] == 45.0

        # Verify persisted on subsequent GET
        cameras = client.get("/api/cameras").json()
        assert cameras[0]["audio_trigger"]["threshold_dbfs"] == -25.0
        assert cameras[0]["audio_trigger"]["record_duration_seconds"] == 45.0


def test_setup_page_lists_disabled_cameras_without_leaking_passwords(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        page = client.get("/settings")
        assert page.status_code == 200
        assert "Instellingen" in page.text

        setup_cams = client.get("/api/setup/cameras")
        assert setup_cams.status_code == 200
        assert "supersecret" not in setup_cams.text
        cams = setup_cams.json()
        assert len(cams) == 2
        garden = next(c for c in cams if c["id"] == "cam_garden")
        assert garden["enabled"] is False
        assert garden["has_password"] is True
        assert garden["host"] == "192.0.2.101"


def test_setup_can_enable_camera_and_add_new_camera(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        # Enable cam_garden without passing password (keeps existing)
        upd = client.put(
            "/api/setup/cameras/cam_garden",
            json={
                "name": "Garden Camera",
                "vendor": "generic",
                "model": "X5",
                "enabled": True,
                "host": "192.0.2.105",
                "port": 88,
                "path": "/videoMain",
                "username": "admin",
                "password": None,
            },
        )
        assert upd.status_code == 200
        assert upd.json()["enabled"] is True
        assert upd.json()["host"] == "192.0.2.105"

        # Now /api/cameras returns both enabled cameras
        live_ids = [c["id"] for c in client.get("/api/cameras").json()]
        assert set(live_ids) == {"cam_front", "cam_garden"}

        # Add a third camera
        created = client.post(
            "/api/setup/cameras",
            json={
                "id": "voordeur",
                "name": "Voordeur",
                "vendor": "generic",
                "model": "Bullet-4MP",
                "enabled": True,
                "host": "192.0.2.110",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
                "password": "pw",
            },
        )
        assert created.status_code == 201
        assert created.json()["has_password"] is True

        # Duplicate camera name is rejected with 409
        dup = client.post(
            "/api/setup/cameras",
            json={
                "id": "voordeur2",
                "name": "Voordeur",
                "vendor": "generic",
                "model": "Bullet-4MP",
                "enabled": True,
                "host": "192.0.2.111",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
                "password": "pw",
            },
        )
        assert dup.status_code == 409


def test_setup_test_connection_endpoint(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    captured_urls: list[str] = []

    async def fake_probe(rtsp_url: str, timeout_seconds: float = 5.0) -> ProbeResult:
        captured_urls.append(rtsp_url)
        return ProbeResult(ok=True, detail="Verbonden (video: h264 2560x1920, audio: aac)")

    monkeypatch.setattr(app_module, "probe_rtsp_stream", fake_probe)

    with _make_client(tmp_path) as client:
        res = client.post(
            "/api/setup/cameras/cam_front/test",
            json={
                "host": "192.0.2.100",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
                "password": None,
            },
        )
        assert res.status_code == 200
        assert res.json()["ok"] is True
        assert "h264 2560x1920" in res.json()["detail"]
        assert captured_urls == ["rtsp://admin:supersecret@192.0.2.100:554/h264Preview_01_main"]


def test_delete_clip_removes_record_and_file(tmp_path: Path) -> None:
    clip_file = tmp_path / "recordings" / "cam_front" / "c1.mp4"
    clip_file.parent.mkdir(parents=True, exist_ok=True)
    clip_file.write_bytes(b"mp4")

    with _make_client(tmp_path) as client:
        store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
        store.save(
            RecordingClip(
                id="c1",
                camera_id="cam_front",
                started_at=datetime(2026, 11, 16, 20, 0, 0, tzinfo=UTC),
                duration_seconds=30.0,
                peak_dbfs=-22.0,
                file_path=clip_file,
            )
        )

        assert len(client.get("/api/clips").json()) == 1
        del_res = client.delete("/api/clips/c1")
        assert del_res.status_code == 204
        assert client.get("/api/clips").json() == []
        assert not clip_file.exists()


def test_auth_requires_login_and_accepts_valid_credentials(tmp_path: Path) -> None:
    with _make_client(tmp_path, auth_enabled=True) as client:
        # Unauthenticated page redirects to /login; API returns 401
        r_page = client.get("/", follow_redirects=False)
        assert r_page.status_code == 303
        assert r_page.headers["location"] == "/login"
        assert client.get("/api/cameras").status_code == 401

        # Wrong password redirects back with error=1
        bad = client.post(
            "/login",
            data={"username": "admin", "password": "wrong"},
            follow_redirects=False,
        )
        assert bad.status_code == 303
        assert bad.headers["location"] == "/login?error=1"

        # Valid login sets cookie and grants access
        good = client.post(
            "/login",
            data={"username": "admin", "password": "ipcamera"},
            follow_redirects=False,
        )
        assert good.status_code == 303
        assert good.headers["location"] == "/"
        assert client.get("/api/cameras").status_code == 200

        # Logout clears session
        out = client.post("/logout", follow_redirects=False)
        assert out.status_code == 303
        assert client.get("/api/cameras").status_code == 401


def test_setup_reorder_updates_sort_order(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.put("/api/setup/order", json={"camera_ids": ["cam_garden", "cam_front"]})
        assert res.status_code == 200
        ids = [c["id"] for c in client.get("/api/setup/cameras").json()]
        assert ids == ["cam_garden", "cam_front"]


def test_update_trigger_ai_or_volume_persists_mode_and_noise_floor(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.patch(
            "/api/cameras/cam_front/trigger",
            json={
                "mode": "ai_or_volume",
                "threshold_dbfs": -18.0,
                "ai_noise_floor_dbfs": -55.0,
                "ai_classes": ["speech", "impact"],
            },
        )
        assert res.status_code == 200
        trig = res.json()["audio_trigger"]
        assert trig["mode"] == "ai_or_volume"
        assert trig["enabled"] is True
        assert trig["ai_enabled"] is True
        assert trig["threshold_dbfs"] == -18.0
        assert trig["ai_noise_floor_dbfs"] == -55.0
        assert trig["ai_classes"] == ["speech", "impact"]


def test_update_vision_persists_settings(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.patch(
            "/api/cameras/cam_front/vision",
            json={
                "enabled": True,
                "classes": ["person", "cat"],
                "min_confidence": 0.5,
                "poll_interval_seconds": 1.5,
                "record_on_detect": True,
                "record_duration_seconds": 45.0,
            },
        )
        assert res.status_code == 200
        vision = res.json()["vision"]
        assert vision["enabled"] is True
        assert vision["classes"] == ["person", "cat"]
        assert vision["min_confidence"] == 0.5
        assert vision["poll_interval_seconds"] == 1.5
        assert vision["record_duration_seconds"] == 45.0


def test_update_vision_persists_extension_settings_and_validates_max_duration(
    tmp_path: Path,
) -> None:
    with _make_client(tmp_path) as client:
        res = client.patch(
            "/api/cameras/cam_front/vision",
            json={
                "enabled": True,
                "record_duration_seconds": 30.0,
                "extend_tail_seconds": 20.0,
                "max_duration_seconds": 180.0,
                "extend_on_retrigger": False,
            },
        )
        assert res.status_code == 200
        vision = res.json()["vision"]
        assert vision["extend_tail_seconds"] == 20.0
        assert vision["max_duration_seconds"] == 180.0
        assert vision["extend_on_retrigger"] is False

        bad = client.patch(
            "/api/cameras/cam_front/vision",
            json={"record_duration_seconds": 60.0, "max_duration_seconds": 30.0},
        )
        assert bad.status_code == 422


def test_storage_summary_returns_disk_and_clip_counts(tmp_path: Path) -> None:
    clip_file = tmp_path / "recordings" / "cam_front" / "s1.mp4"
    clip_file.parent.mkdir(parents=True, exist_ok=True)
    clip_file.write_bytes(b"0" * 1024)

    with _make_client(tmp_path) as client:
        store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
        store.save(
            RecordingClip(
                id="s1",
                camera_id="cam_front",
                started_at=datetime(2026, 11, 17, 4, 0, 0, tzinfo=UTC),
                duration_seconds=30.0,
                peak_dbfs=-22.0,
                file_path=clip_file,
                trigger_reason="person",
            )
        )
        res = client.get("/api/storage")
        assert res.status_code == 200
        body = res.json()
        assert body["total_clips"] == 1
        assert body["clips_per_camera"] == {"cam_front": 1}
        assert body["disk_free_gb"] > 0.0
        assert body["disk_total_gb"] > 0.0


def test_notification_settings_roundtrip_masks_secrets(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        put_res = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "public_base_url": "https://ipcam.example.ts.net",
                "cooldown_seconds": 45.0,
                "ntfy_enabled": True,
                "ntfy_url": "https://192.0.2.51",
                "ntfy_topic": "my-cam",
                "ntfy_token": "secret-token",
                "telegram_enabled": True,
                "telegram_bot_token": "bot-secret",
                "telegram_chat_id": "12345",
            },
        )
        assert put_res.status_code == 200
        saved = put_res.json()
        assert saved["enabled"] is True
        assert saved["has_ntfy_token"] is True
        assert saved["has_telegram_bot_token"] is True
        assert "secret-token" not in str(saved)
        assert "bot-secret" not in str(saved)

        # Updating without re-sending secrets keeps existing secrets intact
        put_res2 = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "public_base_url": "https://ipcam.example.ts.net",
                "cooldown_seconds": 30.0,
                "ntfy_enabled": True,
                "ntfy_url": "https://192.0.2.51",
                "ntfy_topic": "my-cam",
            },
        )
        assert put_res2.status_code == 200
        assert put_res2.json()["has_ntfy_token"] is True
        assert put_res2.json()["cooldown_seconds"] == 30.0


def test_toggle_camera_triggers_endpoint(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res_off = client.patch("/api/cameras/cam_front/triggers", json={"triggers_enabled": False})
        assert res_off.status_code == 200
        assert res_off.json()["triggers_enabled"] is False

        list_res = client.get("/api/cameras")
        assert list_res.status_code == 200
        assert list_res.json()[0]["triggers_enabled"] is False

        res_on = client.patch("/api/cameras/cam_front/triggers", json={"triggers_enabled": True})
        assert res_on.status_code == 200
        assert res_on.json()["triggers_enabled"] is True


def test_camera_title_persists_in_database(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        put_res = client.put(
            "/api/setup/cameras/cam_front",
            json={
                "name": "Front Door Camera",
                "title": "Woonkamer",
                "vendor": "generic",
                "model": "Bullet-4MP",
                "enabled": True,
                "host": "192.0.2.10",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
            },
        )
        assert put_res.status_code == 200
        assert put_res.json()["title"] == "Woonkamer"

        cams_res = client.get("/api/cameras")
        assert cams_res.status_code == 200
        assert cams_res.json()[0]["title"] == "Woonkamer"


def test_info_page_and_api_return_camera_audio_profiles(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        page_res = client.get("/info")
        assert page_res.status_code == 200
        assert "Technische Info" in page_res.text

        api_res = client.get("/api/info")
        assert api_res.status_code == 200
        body = api_res.json()
        assert len(body["cameras"]) == 1
        assert body["cameras"][0]["audio_mode"] == "auto"
        assert body["cameras"][0]["effective_audio_mode"] == "aac"
        assert body["recording_audio"]["sample_rate"] == 16000


def test_recording_audio_settings_roundtrip(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        initial = client.get("/api/setup/recording-audio")
        assert initial.status_code == 200
        assert initial.json() == {
            "mode": "aac",
            "sample_rate": 16000,
            "bitrate": "64k",
        }

        updated = client.put(
            "/api/setup/recording-audio",
            json={"mode": "aac", "sample_rate": 24000, "bitrate": "96k"},
        )
        assert updated.status_code == 200
        assert updated.json()["sample_rate"] == 24000
        assert updated.json()["bitrate"] == "96k"

        reloaded = client.get("/api/setup/recording-audio")
        assert reloaded.status_code == 200
        assert reloaded.json() == updated.json()

        # Per-camera audio_mode quick patch supports 'off' and reflects immediately in /api/info
        patch_res = client.patch("/api/setup/cameras/cam_front/quick", json={"audio_mode": "off"})
        assert patch_res.status_code == 200
        assert patch_res.json()["audio_mode"] == "off"

        info_res = client.get("/api/info")
        assert info_res.status_code == 200
        assert info_res.json()["cameras"][0]["audio_mode"] == "off"
        assert info_res.json()["cameras"][0]["effective_audio_mode"] == "off"


def test_storage_settings_roundtrip_and_validation(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        initial = client.get("/api/setup/storage")
        assert initial.status_code == 200
        assert initial.json() == {
            "retention_days": 14,
            "max_recordings_gb": 20.0,
            "min_free_disk_pct": 15.0,
            "free_disk_buffer_pct": 10.0,
            "notify_on_cleanup": True,
            "protect_manual_recordings": False,
            "auto_warm_proxies": True,
        }

        updated = client.put(
            "/api/setup/storage",
            json={
                "retention_days": 30,
                "max_recordings_gb": 50.0,
                "min_free_disk_pct": 12.0,
                "free_disk_buffer_pct": 8.0,
                "notify_on_cleanup": False,
                "protect_manual_recordings": True,
            },
        )
        assert updated.status_code == 200
        assert updated.json() == {
            "retention_days": 30,
            "max_recordings_gb": 50.0,
            "min_free_disk_pct": 12.0,
            "free_disk_buffer_pct": 8.0,
            "notify_on_cleanup": False,
            "protect_manual_recordings": True,
            "auto_warm_proxies": True,
        }

        # /api/storage reflects the updated live max_recordings_gb
        summary = client.get("/api/storage").json()
        assert summary["max_recordings_gb"] == 50.0

        # Invalid sum > 90% is rejected
        bad = client.put(
            "/api/setup/storage",
            json={
                "retention_days": 14,
                "max_recordings_gb": 20.0,
                "min_free_disk_pct": 60.0,
                "free_disk_buffer_pct": 40.0,
            },
        )
        assert bad.status_code == 422


def test_storage_cleanup_endpoint_runs_maintenance_and_returns_counts(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
        missing_file = tmp_path / "recordings" / "cam_front" / "missing.mp4"
        (tmp_path / "recordings" / "cam_front").mkdir(parents=True, exist_ok=True)
        store.save(
            RecordingClip(
                id="missing1",
                camera_id="cam_front",
                started_at=datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC),
                duration_seconds=10.0,
                peak_dbfs=-20.0,
                file_path=missing_file,
            )
        )

        res = client.post("/api/setup/storage/cleanup")
        assert res.status_code == 200
        body = res.json()
        assert body["missing_removed"] == 1
        assert body["disk_space_removed"] == 0
        assert body["total_clips"] == 0


def test_info_api_when_camera_has_title_returns_title_and_device_name(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        client.patch("/api/setup/cameras/cam_front/quick", json={"title": "Voordeur"})

        camera = client.get("/api/info").json()["cameras"][0]

        assert camera["title"] == "Voordeur"
        assert camera["name"]


def test_patch_trigger_persists_speech_bandpass(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.patch(
            "/api/cameras/cam_front/trigger",
            json={"speech_bandpass": True},
        )
        assert res.status_code == 200
        assert res.json()["audio_trigger"]["speech_bandpass"] is True

        cams = client.get("/api/cameras").json()
        assert cams[0]["audio_trigger"]["speech_bandpass"] is True


def test_patch_trigger_persists_vad_settings_and_validates_threshold(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        res = client.patch(
            "/api/cameras/cam_front/trigger",
            json={"vad_enabled": True, "vad_threshold": 0.65},
        )
        assert res.status_code == 200
        trig = res.json()["audio_trigger"]
        assert trig["vad_enabled"] is True
        assert trig["vad_threshold"] == 0.65

        cams = client.get("/api/cameras").json()
        assert cams[0]["audio_trigger"]["vad_enabled"] is True
        assert cams[0]["audio_trigger"]["vad_threshold"] == 0.65

        bad = client.patch(
            "/api/cameras/cam_front/trigger",
            json={"vad_threshold": 1.5},
        )
        assert bad.status_code == 422


def test_list_clips_returns_all_clips_when_limit_omitted(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        storage = SqliteStorage(tmp_path / "data" / "ipcamera.db")
        base = datetime(2026, 11, 20, 12, 0, 0, tzinfo=UTC)
        for i in range(60):
            clip_file = tmp_path / "recordings" / f"c{i}.mp4"
            clip_file.parent.mkdir(parents=True, exist_ok=True)
            clip_file.write_bytes(b"mp4")
            storage.save(
                RecordingClip(
                    id=f"c{i:03d}",
                    camera_id="cam_front",
                    started_at=base + timedelta(minutes=i),
                    duration_seconds=15.0,
                    peak_dbfs=-25.0,
                    file_path=clip_file,
                )
            )

        all_clips = client.get("/api/clips").json()
        assert len(all_clips) == 60

        limited = client.get("/api/clips?limit=5").json()
        assert len(limited) == 5


def test_pwa_manifest_and_touch_icon_accessible_when_auth_enabled(tmp_path: Path) -> None:
    with _make_client(tmp_path, auth_enabled=True) as client:
        manifest_res = client.get("/manifest.webmanifest")
        assert manifest_res.status_code == 200
        manifest = manifest_res.json()
        assert manifest["id"] == "/"
        assert manifest["display"] == "standalone"
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        assert {"192x192", "512x512"}.issubset(sizes)
        purposes = {icon.get("purpose") for icon in manifest["icons"]}
        assert "maskable" in purposes
        assert "any maskable" not in purposes
        assert len(manifest.get("shortcuts", [])) >= 3

        sw_res = client.get("/sw.js")
        assert sw_res.status_code == 200
        assert "javascript" in sw_res.headers["content-type"]
        assert sw_res.headers.get("service-worker-allowed") == "/"
        assert "no-cache" in sw_res.headers.get("cache-control", "")

        icon_res = client.get("/apple-touch-icon.png")
        assert icon_res.status_code == 200
        assert icon_res.headers["content-type"] == "image/png"

        for asset in (
            "/static/icon-180.png",
            "/static/icon-192.png",
            "/static/icon-512.png",
            "/static/icon-maskable-512.png",
            "/static/offline.html",
            "/static/pwa.js",
        ):
            res = client.get(asset)
            assert res.status_code == 200, f"Missing PWA asset {asset}"


def test_login_cookie_uses_30_day_ttl_and_secure_flag_behind_https_proxy(tmp_path: Path) -> None:
    with _make_client(tmp_path, auth_enabled=True) as client:
        resp = client.post(
            "/login",
            data={"username": "admin", "password": "ipcamera"},
            headers={"x-forwarded-proto": "https"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        set_cookie = resp.headers.get("set-cookie", "")
        assert "Max-Age=2592000" in set_cookie
        assert "; Secure" in set_cookie


def test_html_pages_share_consistent_pwa_meta_tags(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        for route in ("/", "/recordings", "/settings", "/info", "/login"):
            html = client.get(route).text
            assert '<meta name="theme-color" content="#06335a"' in html, route
            assert '<meta name="apple-mobile-web-app-title" content="IPCamera"' in html, route
            assert 'name="apple-mobile-web-app-status-bar-style"' in html, route
            assert "/static/styles.css?v=72" in html, route
            if route == "/settings":
                assert "/static/settings-constraints.js?v=1" in html, route
            assert "fonts.googleapis.com" not in html, route
            assert "fonts.gstatic.com" not in html, route
            assert "<script>" not in html, route
            assert "/static/pwa.js" in html, route


def test_patch_trigger_auto_sensitivity_and_quick_camera_update(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        trig_res = client.patch(
            "/api/cameras/cam_front/trigger",
            json={"auto_threshold": True, "sensitivity_pct": 75},
        )
        assert trig_res.status_code == 200
        trig = trig_res.json()["audio_trigger"]
        assert trig["auto_threshold"] is True
        assert trig["sensitivity_pct"] == 75

        quick_res = client.patch(
            "/api/setup/cameras/cam_front/quick",
            json={
                "title": "Woonkamer, bureau",
                "notifications_enabled": False,
            },
        )
        assert quick_res.status_code == 200
        body = quick_res.json()
        assert body["title"] == "Woonkamer, bureau"
        assert body["notifications_enabled"] is False


def _clip_with_video(tmp_path: Path, clip_id: str, codec: str) -> None:
    import subprocess

    clip_file = tmp_path / "recordings" / "cam_front" / f"{clip_id}.mp4"
    clip_file.parent.mkdir(parents=True, exist_ok=True)
    encoder = ["-c:v", "libx265", "-x265-params", "log-level=error", "-tag:v", "hvc1"]
    if codec == "h264":
        encoder = ["-c:v", "libx264"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10",
         "-t", "2", *encoder, str(clip_file)],
        check=True,
    )  # fmt: skip
    SqliteStorage(tmp_path / "data" / "ipcamera.db").save(
        RecordingClip(
            id=clip_id,
            camera_id="cam_front",
            started_at=datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC),
            duration_seconds=2.0,
            peak_dbfs=-20.0,
            file_path=clip_file,
        )
    )


def _codec_of(data: bytes, tmp_path: Path) -> str:
    import subprocess

    out = tmp_path / "out.mp4"
    out.write_bytes(data)
    return subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=codec_name", "-of", "csv=p=0", str(out)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def test_clip_video_compat_transcodes_hevc_to_h264(tmp_path: Path) -> None:
    _clip_with_video(tmp_path, "hevc1", "hevc")

    with _make_client(tmp_path) as client:
        native = client.get("/api/clips/hevc1/video")
        compat = client.get("/api/clips/hevc1/video?compat=1")
        ios_probe = client.get("/api/clips/hevc1/video?compat=1", headers={"Range": "bytes=0-1"})

    assert native.status_code == 200
    assert _codec_of(native.content, tmp_path) == "hevc"
    assert compat.status_code == 200
    assert compat.headers.get("accept-ranges") == "bytes"
    assert _codec_of(compat.content, tmp_path) == "h264"
    assert ios_probe.status_code == 206
    assert len(ios_probe.content) == 2


def test_clip_video_transcodes_hevc_when_camera_forces_h264(tmp_path: Path) -> None:
    _clip_with_video(tmp_path, "hevc_forced", "hevc")

    with _make_client(tmp_path) as client:
        client.put(
            "/api/setup/cameras/cam_front",
            json={
                "name": "Front Door Camera",
                "vendor": "generic",
                "model": "Bullet-4MP",
                "enabled": True,
                "transcode_h264": True,
                "host": "192.0.2.100",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
            },
        )
        resp = client.get("/api/clips/hevc_forced/video")

    assert resp.status_code == 200
    assert _codec_of(resp.content, tmp_path) == "h264"


def test_clip_video_compat_serves_h264_clip_unchanged(tmp_path: Path) -> None:
    _clip_with_video(tmp_path, "avc1", "h264")

    with _make_client(tmp_path) as client:
        native = client.get("/api/clips/avc1/video")
        compat = client.get("/api/clips/avc1/video?compat=1")

    assert compat.status_code == 200
    assert compat.content == native.content
    assert compat.headers.get("accept-ranges") == "bytes"


def test_long_uncached_hevc_clip_streams_instead_of_blocking_in_ensure_h264(
    tmp_path: Path,
) -> None:
    _clip_with_video(tmp_path, "hevc_long", "hevc")
    store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
    clip = store.get("hevc_long")
    assert clip is not None
    # Mark clip as a 15-minute manual recording (exceeds sync transcode threshold)
    store.save(
        RecordingClip(
            id=clip.id,
            camera_id=clip.camera_id,
            started_at=clip.started_at,
            duration_seconds=900.0,
            peak_dbfs=clip.peak_dbfs,
            file_path=clip.file_path,
            trigger_reason="manual",
        )
    )

    with _make_client(tmp_path) as client:
        resp = client.get("/api/clips/hevc_long/video?compat=1")

    assert resp.status_code == 200
    assert _codec_of(resp.content, tmp_path) == "h264"
    # Long clip was streamed on demand without blocking to build a full compat_cache file
    assert not (tmp_path / "data" / "compat_cache" / "hevc_long.mp4").exists()


def test_clip_hls_endpoints_serve_playlist_and_segment(tmp_path: Path) -> None:
    _clip_with_video(tmp_path, "hevc_hls", "hevc")

    with _make_client(tmp_path) as client:
        pl = client.get("/api/clips/hevc_hls/hls/index.m3u8")
        assert pl.status_code == 200
        assert "#EXTM3U" in pl.text
        assert "seg_00000.ts" in pl.text

        seg = client.get("/api/clips/hevc_hls/hls/seg_00000.ts")
        assert seg.status_code == 200
        assert len(seg.content) > 0

        bad = client.get("/api/clips/hevc_hls/hls/not_a_segment.txt")
        assert bad.status_code == 404


async def test_clip_transcoder_schedule_warm_precodes_hevc_and_skips_h264(tmp_path: Path) -> None:
    import asyncio

    from ipcamera.infrastructure.clip_transcoder import ClipTranscoder

    _clip_with_video(tmp_path, "hevc_warm", "hevc")
    _clip_with_video(tmp_path, "avc_warm", "h264")
    cache_dir = tmp_path / "compat_cache"
    transcoder = ClipTranscoder(cache_dir=cache_dir)

    hevc_src = tmp_path / "recordings" / "cam_front" / "hevc_warm.mp4"
    avc_src = tmp_path / "recordings" / "cam_front" / "avc_warm.mp4"
    transcoder.schedule_warm(hevc_src, "hevc_warm")
    transcoder.schedule_warm(avc_src, "avc_warm")
    await asyncio.gather(*list(transcoder._warm_tasks.values()))

    cached_hevc = cache_dir / "hevc_warm.mp4"
    assert cached_hevc.is_file()
    assert _codec_of(cached_hevc.read_bytes(), tmp_path) == "h264"
    assert not (cache_dir / "avc_warm.mp4").exists()
    await transcoder.close()


def test_live_stream_quality_selects_sub_stream_only_when_camera_has_one(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    requested: list[str] = []

    async def fake_offer(self: object, camera_id: str, sdp_offer: str) -> str:
        requested.append(camera_id)
        return "v=0"

    monkeypatch.setattr(app_module.Go2RtcClient, "webrtc_offer", fake_offer)

    with _make_client(tmp_path) as client:
        cams = client.get("/api/cameras").json()
        client.post("/api/webrtc/cam_front?quality=sub", content="v=0")
        client.post("/api/webrtc/cam_front", content="v=0")

    assert cams[0]["has_sub_stream"] is False
    assert requested == ["cam_front", "cam_front"]


def test_setup_test_connection_reports_video_profile_and_keyframe_advice(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    async def fake_probe(rtsp_url: str, timeout_seconds: float = 12.0) -> ProbeResult:
        return ProbeResult(
            ok=True,
            detail="Verbonden",
            is_hevc=True,
            video_codec="hevc",
            width=2560,
            height=1440,
            fps=15.0,
            keyframe_interval_seconds=6.0,
            keyframe_warning="Keyframe-interval is 6.0s",
        )

    monkeypatch.setattr(app_module, "probe_rtsp_stream", fake_probe)

    with _make_client(tmp_path) as client:
        body = client.post(
            "/api/setup/cameras/cam_front/test",
            json={
                "host": "192.0.2.100",
                "port": 554,
                "path": "/p",
                "username": "u",
                "password": None,
            },
        ).json()

    assert body["video_codec"] == "hevc"
    assert body["keyframe_interval_seconds"] == 6.0
    assert body["keyframe_warning"] == "Keyframe-interval is 6.0s"


def test_api_exposes_proxy_status_on_clips_and_cache_summary_on_info(tmp_path: Path) -> None:
    from ipcamera.infrastructure.settings import AppSettings

    assert AppSettings(auth_secret="a" * 32).auto_warm_proxies is True
    _clip_with_video(tmp_path, "hevc_proxy", "hevc")
    cache_dir = tmp_path / "recordings" / ".compat_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    with _make_client(tmp_path) as client:
        before = client.get("/api/clips").json()
        assert before[0]["proxy_status"] == "none"
        assert before[0]["proxy_size_bytes"] is None
        assert before[0]["file_size_bytes"] == (
            tmp_path / "recordings" / "cam_front" / "hevc_proxy.mp4"
        ).stat().st_size

        # Simulate an active build temp file
        tmp_file = cache_dir / ".hevc_proxy.tmp.mp4"
        tmp_file.write_bytes(b"partial")
        building = client.get("/api/clips").json()
        assert building[0]["proxy_status"] == "building"

        # Simulate finished proxy file newer than source
        tmp_file.unlink()
        ready_file = cache_dir / "hevc_proxy.mp4"
        ready_file.write_bytes(b"x" * 2048)
        after = client.get("/api/clips").json()
        assert after[0]["proxy_status"] == "ready"
        assert after[0]["proxy_size_bytes"] == 2048

        info = client.get("/api/info").json()
        assert info["proxy_cache"]["cached_count"] == 1
        assert info["proxy_cache"]["cache_size_bytes"] == 2048
        assert info["proxy_cache"]["max_cached_clips"] == 100
        assert info["proxy_cache"]["hevc_eligible_count"] == 1
        assert info["proxy_cache"]["hevc_cached_count"] == 1
        assert info["proxy_cache"]["missing_count"] == 0
        assert info["proxy_cache"]["auto_warm_enabled"] is True
        assert info["proxy_cache"]["backfill_running"] is False
        assert info["proxy_cache"]["backfill_phase"] == "idle"
        assert info["proxy_cache"]["current_file"] is None
        assert info["proxy_cache"]["completed_in_run"] == 0
        assert info["proxy_cache"]["recent_files"] == []


def test_info_counts_only_eligible_hevc_clips_and_storage_persists_auto_warm(
    tmp_path: Path,
) -> None:
    store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
    rec_dir = tmp_path / "recordings" / "cam_front"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = tmp_path / "recordings" / ".compat_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    for clip_id, codec, duration in (
        ("hevc_cached", "hevc", 30.0),
        ("hevc_missing", "hevc", 30.0),
        ("h264_clip", "h264", 30.0),
        ("hevc_too_long", "hevc", 4000.0),
    ):
        clip_path = rec_dir / f"{clip_id}.mp4"
        clip_path.write_bytes(b"video")
        store.save(
            RecordingClip(
                id=clip_id,
                camera_id="cam_front",
                started_at=datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC),
                duration_seconds=duration,
                peak_dbfs=-20.0,
                file_path=clip_path,
                video_codec=codec,
            )
        )
    (cache_dir / "hevc_cached.mp4").write_bytes(b"proxy")

    with _make_client(tmp_path) as client:
        info = client.get("/api/info").json()
        pc = info["proxy_cache"]
        assert pc["hevc_eligible_count"] == 2
        assert pc["hevc_cached_count"] == 1
        assert pc["missing_count"] == 1
        assert pc["unknown_codec_count"] == 0
        assert pc["auto_warm_enabled"] is True

        r_off = client.put(
            "/api/setup/storage",
            json={
                "retention_days": 14,
                "max_recordings_gb": 20.0,
                "min_free_disk_pct": 15.0,
                "free_disk_buffer_pct": 10.0,
                "notify_on_cleanup": True,
                "protect_manual_recordings": False,
                "auto_warm_proxies": False,
            },
        )
        assert r_off.status_code == 200
        assert r_off.json()["auto_warm_proxies"] is False
        assert client.get("/api/setup/storage").json()["auto_warm_proxies"] is False
        assert client.get("/api/info").json()["proxy_cache"]["auto_warm_enabled"] is False

        r_on = client.put(
            "/api/setup/storage",
            json={
                "retention_days": 14,
                "max_recordings_gb": 20.0,
                "min_free_disk_pct": 15.0,
                "free_disk_buffer_pct": 10.0,
                "notify_on_cleanup": True,
                "protect_manual_recordings": False,
                "auto_warm_proxies": True,
            },
        )
        assert r_on.status_code == 200
        assert r_on.json()["auto_warm_proxies"] is True


def test_proxy_backfill_skips_h264_and_persists_probed_codecs(tmp_path: Path) -> None:
    import time

    _clip_with_video(tmp_path, "h264_only", "h264")
    _clip_with_video(tmp_path, "hevc_need", "hevc")
    store = SqliteStorage(tmp_path / "data" / "ipcamera.db")

    with _make_client(tmp_path) as client:
        resp = client.post("/api/proxy-cache/backfill")
        assert resp.status_code == 200
        body = resp.json()
        assert body["started"] is True
        assert body["proxy_cache"]["backfill_running"] is True
        assert body["proxy_cache"]["backfill_phase"] != "idle"

        # Wait briefly for the background backfill task inside the TestClient loop.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            pc = client.get("/api/info").json()["proxy_cache"]
            if not pc["backfill_running"]:
                break
            time.sleep(0.05)

        cache_dir = tmp_path / "recordings" / ".compat_cache"
        assert (cache_dir / "hevc_need.mp4").is_file()
        assert not (cache_dir / "h264_only.mp4").exists()

        hevc_row = store.get("hevc_need")
        h264_row = store.get("h264_only")
        assert hevc_row is not None and hevc_row.video_codec == "hevc"
        assert h264_row is not None and h264_row.video_codec == "h264"

        pc_done = client.get("/api/info").json()["proxy_cache"]
        assert pc_done["backfill_phase"] == "idle"
        assert pc_done["completed_in_run"] >= 1
        assert "hevc_need.mp4" in pc_done["recent_files"]


def test_info_stops_counting_unknown_codec_past_max_cached_clips(tmp_path: Path) -> None:
    store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
    rec_dir = tmp_path / "recordings" / "cam_front"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = tmp_path / "recordings" / ".compat_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 100 recent HEVC clips fill the cap; an older clip with unknown codec must not be counted.
    for idx in range(100):
        clip_id = f"hevc_{idx:03d}"
        clip_path = rec_dir / f"{clip_id}.mp4"
        clip_path.write_bytes(b"video")
        store.save(
            RecordingClip(
                id=clip_id,
                camera_id="cam_front",
                started_at=datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)
                + timedelta(seconds=idx),
                duration_seconds=30.0,
                peak_dbfs=-20.0,
                file_path=clip_path,
                video_codec="hevc",
            )
        )
        (cache_dir / f"{clip_id}.mp4").write_bytes(b"proxy")

    old_unknown = rec_dir / "old_unknown.mp4"
    old_unknown.write_bytes(b"video")
    store.save(
        RecordingClip(
            id="old_unknown",
            camera_id="cam_front",
            started_at=datetime(2026, 11, 27, 10, 0, 0, tzinfo=UTC),
            duration_seconds=30.0,
            peak_dbfs=-20.0,
            file_path=old_unknown,
            video_codec=None,
        )
    )

    with _make_client(tmp_path) as client:
        pc = client.get("/api/info").json()["proxy_cache"]
        assert pc["hevc_eligible_count"] == 100
        assert pc["hevc_cached_count"] == 100
        assert pc["missing_count"] == 0
        assert pc["unknown_codec_count"] == 0


def test_hls_proxy_rejects_path_traversal_and_strips_extra_query_params(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    class FakeResp:
        content = b"#EXTM3U\n"
        headers = {"content-type": "application/vnd.apple.mpegurl"}

        def raise_for_status(self) -> None:
            return None

    async def fake_hls_segment(
        _self: object, subpath: str, params: dict[str, str]
    ) -> FakeResp:
        seen.append((f"/api/hls/{subpath}", dict(params)))
        return FakeResp()

    # HLS proxy routes now reuse Go2RtcClient's pooled client instead of per-request AsyncClient.
    monkeypatch.setattr(app_module.Go2RtcClient, "hls_segment", fake_hls_segment)

    with _make_client(tmp_path) as client:
        normalized = client.get("/api/hls/hls/../config")
        assert normalized.status_code == 404
        for bad in ("..%2Fconfig", "a/b.ts", "config", ".hidden.ts", "playlist.m3u8%0A"):
            resp = client.get(f"/api/hls/hls/{bad}")
            assert resp.status_code == 400, (bad, resp.status_code)
        assert seen == []

        ok = client.get("/api/hls/hls/playlist.m3u8?id=abc&n=1&src=evil&foo=bar")
        assert ok.status_code == 200
        assert seen == [("/api/hls/playlist.m3u8", {"id": "abc", "n": "1"})]


def test_proxy_502_does_not_leak_internal_go2rtc_url(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: LogCaptureFixture,
) -> None:
    err_msg = "All connection attempts failed for http://127.0.0.1:1984/api/internal"

    async def boom(*args: object, **kwargs: object) -> str:
        raise httpx.ConnectError(err_msg)

    class FakeFailingClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> FakeFailingClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def build_request(self, method: str, url: str) -> tuple[str, str]:
            return (method, url)

        async def send(self, request: object, *, stream: bool = False) -> object:
            raise httpx.ConnectError(err_msg)

        async def get(self, path: str, params: dict[str, str] | None = None) -> object:
            raise httpx.ConnectError(err_msg)

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(app_module.Go2RtcClient, "webrtc_offer", boom)
    monkeypatch.setattr(app_module.Go2RtcClient, "hls_master", boom)
    monkeypatch.setattr(app_module.Go2RtcClient, "hls_segment", boom)
    monkeypatch.setattr(app_module.httpx, "AsyncClient", FakeFailingClient)

    routes = (
        ("POST", "/api/webrtc/cam_front"),
        ("GET", "/api/stream/cam_front"),
        ("GET", "/api/hls/stream.m3u8?src=cam_front"),
        ("GET", "/api/hls/hls/playlist.m3u8?id=abc"),
    )
    caplog.set_level(logging.WARNING, logger="ipcamera.delivery.app")
    with _make_client(tmp_path) as client:
        for method, path in routes:
            caplog.clear()
            resp = client.post(path, content="v=0") if method == "POST" else client.get(path)
            assert resp.status_code == 502, (method, path, resp.status_code)
            assert "127.0.0.1" not in resp.text, (method, path)
            assert "1984" not in resp.text, (method, path)
            assert resp.json()["detail"] == "Upstream stream error", (method, path)
            warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
            assert any("ConnectError" in msg for msg in warnings), (method, path, warnings)
            assert all("127.0.0.1" not in msg and "1984" not in msg for msg in warnings), (
                method,
                path,
                warnings,
            )


def test_camera_and_notification_secret_not_reused_when_host_changes(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    captured_urls: list[str] = []

    async def fake_probe(rtsp_url: str, timeout_seconds: float = 5.0) -> ProbeResult:
        captured_urls.append(rtsp_url)
        return ProbeResult(ok=True, detail="Verbonden")

    monkeypatch.setattr(app_module, "probe_rtsp_stream", fake_probe)

    with _make_client(tmp_path) as client:
        # Testing a different host must NOT reuse stored camera password
        test_res = client.post(
            "/api/setup/cameras/cam_front/test",
            json={
                "host": "192.0.2.102",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
                "password": None,
            },
        )
        assert test_res.status_code == 200
        assert len(captured_urls) == 1
        assert "supersecret" not in captured_urls[0]

        # Updating a camera to a new host with blank password clears the password
        upd_res = client.put(
            "/api/setup/cameras/cam_front",
            json={
                "name": "Front Door Camera",
                "vendor": "generic",
                "model": "Bullet-4MP",
                "enabled": True,
                "host": "192.0.2.250",
                "port": 554,
                "path": "/h264Preview_01_main",
                "username": "admin",
                "password": "",
            },
        )
        assert upd_res.status_code == 200
        assert upd_res.json()["has_password"] is False

        # Set notification secrets on RFC 5737 test IP literals (zero real DNS)
        n1 = client.put(
            "/api/setup/notifications",
            json={
                "webhook_url": "https://192.0.2.50/a",
                "webhook_secret": "s3cr3t",
                "ntfy_url": "https://192.0.2.51",
                "ntfy_token": "ntfysec",
                "smtp_host": "192.0.2.52",
                "smtp_port": 587,
                "smtp_username": "mailer",
                "smtp_password": "smtppass",
            },
        )
        assert n1.status_code == 200
        body1 = n1.json()
        assert body1["has_webhook_secret"] is True
        assert body1["has_ntfy_token"] is True
        assert body1["has_smtp_password"] is True

        # Changing webhook origin, ntfy origin, and SMTP host clears stored secrets
        n2 = client.put(
            "/api/setup/notifications",
            json={
                "webhook_url": "https://192.0.2.60/b",
                "webhook_secret": "",
                "ntfy_url": "https://192.0.2.61",
                "ntfy_token": "",
                "smtp_host": "192.0.2.62",
                "smtp_port": 587,
                "smtp_username": "mailer",
                "smtp_password": "",
            },
        )
        assert n2.status_code == 200
        body2 = n2.json()
        assert body2["has_webhook_secret"] is False
        assert body2["has_ntfy_token"] is False
        assert body2["has_smtp_password"] is False

        # Loopback targets rejected with HTTP 400
        assert (
            client.put(
                "/api/setup/notifications",
                json={"webhook_url": "http://127.0.0.1:1984/api/config"},
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/setup/notifications",
                json={"ntfy_url": "http://127.0.0.1:1984"},
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/setup/notifications",
                json={"smtp_host": "127.0.0.1"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/setup/cameras",
                json={
                    "id": "loop_cam",
                    "name": "Loopback Cam",
                    "vendor": "generic",
                    "model": "M1",
                    "enabled": True,
                    "host": "127.0.0.1",
                    "port": 554,
                    "path": "/s1",
                },
            ).status_code
            == 400
        )
        assert (
            client.put(
                "/api/setup/cameras/cam_front",
                json={
                    "name": "Front Door Camera",
                    "vendor": "generic",
                    "model": "Bullet-4MP",
                    "enabled": True,
                    "host": "127.0.0.1",
                    "port": 554,
                    "path": "/h264Preview_01_main",
                },
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/setup/cameras/cam_front/test",
                json={
                    "host": "localhost",
                    "port": 554,
                    "path": "/h264Preview_01_main",
                },
            ).status_code
            == 400
        )

        # Persisted enabled loopback webhook is rejected with HTTP 400 by /test
        from ipcamera.domain.models import NotificationSettings

        store = SqliteStorage(tmp_path / "data" / "ipcamera.db")
        store.save_notification_settings(
            NotificationSettings(
                enabled=True,
                webhook_enabled=True,
                webhook_url="http://127.0.0.1:1984/api/config",
            )
        )
        assert client.post("/api/setup/notifications/test").status_code == 400

        # SMTP TLS downgrade must clear stored SMTP password
        smtp_tls = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "email_enabled": True,
                "smtp_host": "192.0.2.70",
                "smtp_port": 587,
                "smtp_username": "mailer",
                "smtp_password": "smtp-secret-value",
                "smtp_use_tls": True,
            },
        )
        assert smtp_tls.status_code == 200
        assert smtp_tls.json()["has_smtp_password"] is True

        smtp_plain = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "email_enabled": True,
                "smtp_host": "192.0.2.70",
                "smtp_port": 587,
                "smtp_username": "mailer",
                "smtp_password": "",
                "smtp_use_tls": False,
            },
        )
        assert smtp_plain.status_code == 200
        assert smtp_plain.json()["has_smtp_password"] is False

        # ntfy topic traversal and ntfy_url query/fragment rejected at schema boundary
        assert (
            client.put(
                "/api/setup/notifications",
                json={"ntfy_url": "https://192.0.2.51", "ntfy_topic": "../evil"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/setup/notifications",
                json={"ntfy_url": "https://192.0.2.51?x=1", "ntfy_topic": "ok"},
            ).status_code
            == 422
        )


def test_health_reports_degraded_and_db_error(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from ipcamera.domain.health import CameraHealthStatus

    with _make_client(tmp_path) as client:
        ctx = client.app.state.ctx  # type: ignore[attr-defined]
        now = datetime.now(UTC)
        ctx.health_monitor._tracker.register("cam_front", now - timedelta(seconds=200))
        ctx.health_monitor._tracker.record(
            "cam_front",
            healthy=False,
            now=now - timedelta(seconds=120),
            offline_grace_seconds=90.0,
        )
        ctx.health_monitor._tracker.record(
            "cam_front",
            healthy=False,
            now=now,
            offline_grace_seconds=90.0,
        )
        degraded = client.get("/health")
        assert degraded.status_code == 200
        assert degraded.json() == {
            "status": "degraded",
            "db_ok": True,
            "cameras": 1,
            "online_cameras": 0,
            "offline_cameras": 1,
        }
        cams = client.get("/api/cameras").json()
        assert cams[0]["health_status"] == CameraHealthStatus.OFFLINE.value
        assert cams[0]["offline_since"] is not None

        info = client.get("/api/info").json()
        assert info["cameras"][0]["health_status"] == "offline"
        assert info["cameras"][0]["offline_since"] is not None

        monkeypatch.setattr(ctx.storage, "ping", lambda: False)
        broken = client.get("/health")
        assert broken.status_code == 503
        assert broken.json()["status"] == "error"
        assert broken.json()["db_ok"] is False


def test_notification_settings_roundtrip_offline_fields(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        settings_html = client.get("/settings").text
        assert "/static/audio-sparkline.js?v=1" in settings_html
        assert 'name="notify_on_camera_offline"' in settings_html
        assert 'name="camera_offline_grace_seconds"' in settings_html

        put_res = client.put(
            "/api/setup/notifications",
            json={
                "enabled": True,
                "notify_on_camera_offline": False,
                "camera_offline_grace_seconds": 180,
            },
        )
        assert put_res.status_code == 200
        body = put_res.json()
        assert body["notify_on_camera_offline"] is False
        assert body["camera_offline_grace_seconds"] == 180

        bad_res = client.put(
            "/api/setup/notifications",
            json={"camera_offline_grace_seconds": 10},
        )
        assert bad_res.status_code == 422


def test_lifespan_stops_monitors_before_closing_clients(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    calls: list[str] = []
    cameras_file = tmp_path / "cameras.yaml"
    cameras_file.write_text("cameras: []\n", encoding="utf-8")
    settings = AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
    )
    app = create_app(settings=settings, start_monitor=False)
    ctx = app.state.ctx

    async def _rec(name: str) -> None:
        calls.append(name)

    monkeypatch.setattr(ctx.health_monitor, "stop_all", lambda: _rec("health"))
    monkeypatch.setattr(ctx.vision_monitor, "stop_all", lambda: _rec("vision"))
    monkeypatch.setattr(ctx.onvif_monitor, "stop_all", lambda: _rec("onvif"))
    monkeypatch.setattr(ctx.monitor, "stop_all", lambda: _rec("audio"))
    monkeypatch.setattr(ctx.clip_transcoder, "close", lambda: _rec("transcoder"))
    monkeypatch.setattr(ctx.go2rtc, "close", lambda: _rec("go2rtc"))

    with TestClient(app):
        pass

    assert calls == ["health", "vision", "onvif", "audio", "transcoder", "go2rtc"]


def test_patch_camera_onvif_persists_and_validates(tmp_path: Path) -> None:
    with _make_client(tmp_path) as client:
        missing = client.patch("/api/cameras/unknown_cam/onvif", json={"enabled": True})
        assert missing.status_code == 404

        invalid = client.patch(
            "/api/cameras/cam_front/onvif",
            json={"record_duration_seconds": 60.0, "max_duration_seconds": 30.0},
        )
        assert invalid.status_code == 422

        res = client.patch(
            "/api/cameras/cam_front/onvif",
            json={"enabled": True, "port": 888, "events": ["motion", "person"]},
        )
        assert res.status_code == 200
        onvif = res.json()["onvif"]
        assert onvif["enabled"] is True
        assert onvif["port"] == 888
        assert onvif["events"] == ["motion", "person"]

        cams = client.get("/api/cameras").json()
        assert cams[0]["onvif"]["port"] == 888

        setup_cams = client.get("/api/setup/cameras").json()
        front = next(c for c in setup_cams if c["id"] == "cam_front")
        assert front["onvif"]["enabled"] is True
        assert front["onvif"]["events"] == ["motion", "person"]


def test_post_onvif_test_returns_probe_result_and_blocks_loopback(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    seen_ports: list[int | None] = []

    class _FakeProbeClient:
        async def probe(
            self, camera: Camera, *, port_override: int | None = None
        ) -> OnvifProbeResult:
            _ = camera
            seen_ports.append(port_override)
            return OnvifProbeResult(
                ok=True,
                detail="ONVIF PullPoint verbonden — 2 topics gevonden",
                events_url="http://192.0.2.100:8000/onvif/event_service",
                topics=("RuleEngine/CellMotionDetector/Motion", "RuleEngine/PeopleDetect/People"),
                supported_types=(OnvifEventType.MOTION, OnvifEventType.PERSON),
            )

    with _make_client(tmp_path) as client:
        ctx = client.app.state.ctx
        monkeypatch.setattr(ctx, "onvif_client", _FakeProbeClient())
        res = client.post("/api/setup/cameras/cam_front/onvif/test", json={"port": 8000})
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["supported_types"] == ["motion", "person"]
        assert seen_ports == [8000]

        loopback_cam = ctx.camera_repo.get("cam_front").model_copy(
            update={"rtsp_url": "rtsp://admin:pass@127.0.0.1:554/stream"}
        )
        ctx.camera_repo.upsert(loopback_cam)
        blocked = client.post("/api/setup/cameras/cam_front/onvif/test", json={"port": 1984})
        assert blocked.status_code == 400


def test_onvif_broadcaster_payload() -> None:
    import asyncio
    import json

    sent: list[str] = []

    class _FakeWs:
        async def accept(self) -> None:
            pass

        async def send_text(self, text: str) -> None:
            sent.append(text)

    async def _run() -> None:
        broadcaster = AudioStatusBroadcaster()
        ws = _FakeWs()
        await broadcaster.connect(ws)  # type: ignore[arg-type]
        broadcaster.publish_onvif(
            OnvifStatusEvent(
                camera_id="cam_front",
                timestamp=datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC),
                event_type="motion",
                recording=True,
                remaining_seconds=25.0,
                max_remaining_seconds=115.0,
                trigger_reason="motion",
            )
        )
        await asyncio.sleep(0)

    asyncio.run(_run())
    assert len(sent) == 1
    payload = json.loads(sent[0])
    assert payload["type"] == "onvif"
    assert payload["camera_id"] == "cam_front"
    assert payload["event_type"] == "motion"
    assert payload["recording"] is True
    assert payload["remaining_seconds"] == 25.0
    assert payload["max_remaining_seconds"] == 115.0
    assert payload["trigger_reason"] == "motion"


def test_toggle_triggers_restarts_onvif_monitor(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    restarted: list[tuple[str, bool]] = []

    async def _fake_restart(cam: Camera) -> None:
        restarted.append((cam.id, cam.triggers_enabled))

    with _make_client(tmp_path) as client:
        ctx = client.app.state.ctx  # type: ignore[attr-defined]
        ctx.start_monitor = True
        monkeypatch.setattr(ctx.onvif_monitor, "restart_camera", _fake_restart)
        monkeypatch.setattr(ctx.vision_monitor, "restart_camera", _fake_restart)
        res = client.patch("/api/cameras/cam_front/triggers", json={"triggers_enabled": False})
        assert res.status_code == 200
        assert ("cam_front", False) in restarted


def test_vision_and_onvif_are_mutually_exclusive_on_patch(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    events: list[tuple[str, bool, bool]] = []

    async def _rec_vision(cam: Camera) -> None:
        events.append(("vision", cam.vision.enabled, cam.onvif.enabled))

    async def _rec_onvif(cam: Camera) -> None:
        events.append(("onvif", cam.vision.enabled, cam.onvif.enabled))

    with _make_client(tmp_path) as client:
        ctx = client.app.state.ctx  # type: ignore[attr-defined]
        res_v = client.patch("/api/cameras/cam_front/vision", json={"enabled": True})
        assert res_v.status_code == 200
        assert res_v.json()["vision"]["enabled"] is True
        assert res_v.json()["onvif"]["enabled"] is False

        # Updating a non-enabling field on disabled ONVIF must leave Vision active.
        res_port = client.patch("/api/cameras/cam_front/onvif", json={"port": 888})
        assert res_port.status_code == 200
        assert res_port.json()["vision"]["enabled"] is True
        assert res_port.json()["onvif"]["enabled"] is False

        ctx.start_monitor = True
        monkeypatch.setattr(ctx.vision_monitor, "restart_camera", _rec_vision)
        monkeypatch.setattr(ctx.onvif_monitor, "restart_camera", _rec_onvif)

        res_o = client.patch("/api/cameras/cam_front/onvif", json={"enabled": True})
        assert res_o.status_code == 200
        assert res_o.json()["onvif"]["enabled"] is True
        assert res_o.json()["vision"]["enabled"] is False
        stored_after_onvif = ctx.camera_repo.get("cam_front")
        assert stored_after_onvif is not None
        assert stored_after_onvif.onvif.enabled is True
        assert stored_after_onvif.vision.enabled is False
        assert ("vision", False, True) in events
        assert ("onvif", False, True) in events

        events.clear()
        res_v2 = client.patch("/api/cameras/cam_front/vision", json={"enabled": True})
        assert res_v2.status_code == 200
        assert res_v2.json()["vision"]["enabled"] is True
        assert res_v2.json()["onvif"]["enabled"] is False
        stored_after_vision = ctx.camera_repo.get("cam_front")
        assert stored_after_vision is not None
        assert stored_after_vision.vision.enabled is True
        assert stored_after_vision.onvif.enabled is False
        assert ("vision", True, False) in events
        assert ("onvif", True, False) in events

"""Unit and integration tests for hardened session auth and startup guards."""

import logging
import os
import sqlite3
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ipcamera.delivery.app import create_app
from ipcamera.delivery.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    sign_session,
    verify_session,
)
from ipcamera.infrastructure.settings import AppSettings
from ipcamera.infrastructure.sqlite_repo import SqliteStorage


def _make_settings(
    tmp_path: Path,
    *,
    auth_enabled: bool = True,
    auth_password: str = "s3cr3t-pass!",
    auth_secret: str = "",
    allowed_loopback_ports: str = "",
) -> AppSettings:
    tmp_path.mkdir(parents=True, exist_ok=True)
    cameras_file = tmp_path / "cameras.yaml"
    if not cameras_file.exists():
        cameras_file.write_text("cameras: []\n", encoding="utf-8")
    return AppSettings(
        cameras_file=cameras_file,
        recordings_dir=tmp_path / "recordings",
        data_dir=tmp_path / "data",
        go2rtc_config_file=tmp_path / "go2rtc.yaml",
        auth_enabled=auth_enabled,
        auth_username="admin",
        auth_password=auth_password,
        auth_secret=auth_secret,
        allowed_loopback_ports=allowed_loopback_ports,
    )


def test_session_token_bound_to_password_and_epoch() -> None:
    secret = "a" * 64
    now = 1_700_000_000
    token = sign_session("admin", secret, password="correct-password", epoch=3, now=now)

    assert (
        verify_session(
            token,
            secret,
            password="correct-password",
            expected_epoch=3,
            now=now + 10,
        )
        == "admin"
    )
    assert (
        verify_session(
            token,
            secret,
            password="wrong-password",
            expected_epoch=3,
            now=now + 10,
        )
        is None
    )
    assert (
        verify_session(
            token,
            secret,
            password="correct-password",
            expected_epoch=4,
            now=now + 10,
        )
        is None
    )
    assert (
        verify_session(
            token,
            secret,
            password="correct-password",
            expected_epoch=3,
            now=now + SESSION_TTL_SECONDS + 1,
        )
        is None
    )
    assert (
        verify_session(
            "admin:1000:deadbeef",
            secret,
            password="correct-password",
            expected_epoch=0,
            now=now,
        )
        is None
    )
    assert (
        verify_session(
            f"admin:3:{now + 60}:deadbéeéf",
            secret,
            password="correct-password",
            expected_epoch=3,
            now=now,
        )
        is None
    )


def test_empty_auth_password_rejected_and_default_password_warns(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(ValueError, match="IPCAM_AUTH_PASSWORD"):
        _make_settings(tmp_path / "empty", auth_enabled=True, auth_password="   ")

    caplog.set_level(logging.WARNING, logger="ipcamera.infrastructure.settings")
    settings = _make_settings(tmp_path / "default", auth_enabled=True, auth_password="ipcamera")
    assert any("default" in r.getMessage().lower() for r in caplog.records)

    secret_file = settings.data_dir / ".auth_secret"
    assert secret_file.is_file()
    assert list(settings.data_dir.glob(".auth_secret.*.tmp")) == []
    if os.name == "posix":
        assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600

        loose_dir = tmp_path / "loose" / "data"
        loose_dir.mkdir(parents=True, exist_ok=True)
        loose_secret = loose_dir / ".auth_secret"
        loose_secret.write_text("b" * 64, encoding="utf-8")
        loose_secret.chmod(0o644)
        reloaded = _make_settings(tmp_path / "loose", auth_enabled=True, auth_password="strong-pw")
        assert reloaded.auth_secret == "b" * 64
        assert stat.S_IMODE(loose_secret.stat().st_mode) == 0o600


def test_auth_secret_rejects_symlink(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("POSIX symlink semantics required")

    target = tmp_path / "real_secret"
    target.write_text("c" * 64, encoding="utf-8")
    live_data = tmp_path / "live" / "data"
    live_data.mkdir(parents=True, exist_ok=True)
    (live_data / ".auth_secret").symlink_to(target)

    with pytest.raises(ValueError, match="auth secret"):
        _make_settings(tmp_path / "live", auth_enabled=True, auth_password="strong-pw")

    dangling_data = tmp_path / "dangling" / "data"
    dangling_data.mkdir(parents=True, exist_ok=True)
    (dangling_data / ".auth_secret").symlink_to(tmp_path / "nonexistent")

    with pytest.raises(ValueError, match="auth secret"):
        _make_settings(tmp_path / "dangling", auth_enabled=True, auth_password="strong-pw")


def test_short_or_blank_auth_secret_rejected_when_auth_enabled(tmp_path: Path) -> None:
    for idx, bad_secret in enumerate(("   ", "too-short", f" {'x' * 31} ")):
        with pytest.raises(ValueError, match="IPCAM_AUTH_SECRET"):
            _make_settings(
                tmp_path / f"case_{idx}",
                auth_enabled=True,
                auth_password="strong-pw",
                auth_secret=bad_secret,
            )


def test_sqlite_wal_sidecars_tightened_to_0600(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("POSIX file mode semantics required")

    db_path = tmp_path / "data" / "ipcamera.db"
    store = SqliteStorage(db_path)
    # Trigger a write so WAL sidecars are present if not already created during init.
    store.bump_session_epoch()
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            assert stat.S_IMODE(sidecar.stat().st_mode) == 0o600


def test_corrupt_session_epoch_raises_value_error(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "ipcamera.db"
    store = SqliteStorage(db_path)

    for bad_value in ("corrupt", "-1", "1.5", ""):
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value_json) "
                "VALUES ('session_epoch', ?)",
                (bad_value,),
            )
        with pytest.raises(ValueError, match="session_epoch"):
            store.load_session_epoch()
        with pytest.raises(ValueError, match="session_epoch"):
            store.bump_session_epoch()


def test_username_change_invalidates_cookie_and_revocation_persists_across_restart(
    tmp_path: Path,
) -> None:
    secret = "s" * 64
    settings_a = _make_settings(
        tmp_path,
        auth_enabled=True,
        auth_password="strong-password-1",
        auth_secret=secret,
    )
    with TestClient(create_app(settings=settings_a, start_monitor=False)) as client_a:
        login = client_a.post(
            "/login",
            data={"username": "admin", "password": "strong-password-1"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        cookie = login.cookies.get(SESSION_COOKIE_NAME)
        assert cookie

    # Changing auth_username invalidates the previously issued cookie.
    renamed = settings_a.model_copy(update={"auth_username": "otheradmin"})
    with TestClient(create_app(settings=renamed, start_monitor=False)) as client_renamed:
        client_renamed.cookies.set(SESSION_COOKIE_NAME, cookie)
        assert client_renamed.get("/api/cameras").status_code == 401

    # Logout revocation persists across a fresh create_app instance.
    with TestClient(create_app(settings=settings_a, start_monitor=False)) as client_b:
        client_b.cookies.set(SESSION_COOKIE_NAME, cookie)
        assert client_b.get("/api/cameras").status_code == 200
        logout = client_b.post("/logout", follow_redirects=False)
        assert logout.status_code == 303

    with TestClient(create_app(settings=settings_a, start_monitor=False)) as client_c:
        client_c.cookies.set(SESSION_COOKIE_NAME, cookie)
        assert client_c.get("/api/cameras").status_code == 401


def test_allowed_loopback_ports_never_includes_go2rtc_ports(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        allowed_loopback_ports="8123, 1984, 8554, bad, 99999, 8080",
    )
    assert settings.parsed_allowed_loopback_ports() == frozenset({8080, 8123})


def test_logout_revokes_copied_session_cookie(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, auth_enabled=True, auth_password="strong-password-1")
    with TestClient(create_app(settings=settings, start_monitor=False)) as client:
        login = client.post(
            "/login",
            data={"username": "admin", "password": "strong-password-1"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        copied_cookie = login.cookies.get(SESSION_COOKIE_NAME)
        assert copied_cookie

        assert client.get("/api/cameras").status_code == 200

        logout = client.post("/logout", follow_redirects=False)
        assert logout.status_code == 303

        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE_NAME, copied_cookie)
        replayed = client.get("/api/cameras")
        assert replayed.status_code == 401


def test_sqlite_db_permissions_and_session_epoch(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "ipcamera.db"
    store = SqliteStorage(db_path)

    if os.name == "posix":
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    assert store.load_session_epoch() == 0
    assert store.bump_session_epoch() == 1
    assert store.bump_session_epoch() == 2
    assert store.load_session_epoch() == 2

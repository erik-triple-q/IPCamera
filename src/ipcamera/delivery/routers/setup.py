"""System info, storage, camera setup, recording audio, and notification endpoints."""

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ipcamera.delivery.context import AppContext
from ipcamera.delivery.schemas import (
    NotificationSettingsOut,
    NotificationSettingsUpdateIn,
    OnvifTestIn,
    OnvifTestOut,
    RecordingAudioSettingsOut,
    RecordingAudioSettingsUpdateIn,
    SetupCameraCreateIn,
    SetupCameraOut,
    SetupCameraQuickPatchIn,
    SetupCameraUpdateIn,
    SetupOrderIn,
    SetupTestIn,
    SetupTestOut,
    StorageCleanupOut,
    StorageSettingsOut,
    StorageSettingsUpdateIn,
    StorageSummaryOut,
    build_rtsp_url,
    parse_rtsp_url,
)
from ipcamera.delivery.security import (
    same_camera_endpoint,
    same_http_origin,
    same_smtp_endpoint,
)
from ipcamera.domain.models import (
    Camera,
    NotificationSettings,
    RecordingAudioSettings,
    StorageSettings,
)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for ``/api/info``, ``/api/storage``, and ``/api/setup/*``."""
    router = APIRouter()

    @router.get("/api/info")
    async def get_system_info() -> dict[str, object]:
        cams = [c for c in ctx.camera_repo.list_all() if c.enabled]
        camera_rows: list[dict[str, object]] = []
        for cam in cams:
            probed = ctx.probe_cache.get(cam.id)
            snap = ctx.health_monitor.snapshot(cam.id)
            camera_rows.append(
                {
                    "id": cam.id,
                    "name": cam.name,
                    "title": cam.title,
                    "vendor": cam.vendor,
                    "model": cam.model,
                    "video_codec": probed.video_codec if probed else None,
                    "resolution": f"{probed.width}x{probed.height}"
                    if probed and probed.width and probed.height
                    else None,
                    "fps": probed.fps if probed else None,
                    "keyframe_interval_seconds": (
                        probed.keyframe_interval_seconds if probed else None
                    ),
                    "keyframe_warning": probed.keyframe_warning if probed else None,
                    "has_sub_stream": bool(cam.sub_rtsp_url),
                    "audio_mode": cam.audio_mode,
                    "effective_audio_mode": ctx.recorder.effective_audio_mode(cam.id),
                    "probe_detail": probed.detail if probed else None,
                    "audio_codec": probed.audio_codec if probed else None,
                    "audio_sample_rate": probed.audio_sample_rate if probed else None,
                    "audio_warning": probed.audio_warning if probed else None,
                    "health_status": snap.status.value,
                    "offline_since": snap.offline_since.isoformat() if snap.offline_since else None,
                    "last_seen_at": snap.last_seen_at.isoformat() if snap.last_seen_at else None,
                }
            )
        rec_audio = ctx.recording_audio
        proxy_cache = await ctx.collect_proxy_cache_summary()
        return {
            "cameras": camera_rows,
            "recording_audio": RecordingAudioSettingsOut.from_domain(rec_audio).model_dump(),
            "audio_resample_profile": (
                f"AAC {rec_audio.sample_rate // 1000} kHz mono {rec_audio.bitrate}"
            ),
            "audio_copy_profile": "copy (originele AAC stream zonder hercodering)",
            "proxy_cache": proxy_cache,
        }

    @router.post("/api/proxy-cache/backfill")
    async def start_proxy_cache_backfill() -> dict[str, object]:
        started = ctx.start_proxy_backfill()
        return {
            "started": started,
            "proxy_cache": await ctx.collect_proxy_cache_summary(),
        }

    @router.get("/api/storage", response_model=StorageSummaryOut)
    async def get_storage_summary() -> StorageSummaryOut:
        return await ctx.collect_storage_summary()

    @router.get("/api/setup/cameras")
    async def list_setup_cameras() -> list[SetupCameraOut]:
        return [SetupCameraOut.from_domain(cam) for cam in ctx.camera_repo.list_all()]

    @router.put("/api/setup/order")
    async def update_setup_order(payload: SetupOrderIn) -> dict[str, bool]:
        for idx, cam_id in enumerate(payload.camera_ids, start=1):
            cam = ctx.camera_repo.get(cam_id)
            if cam is not None and cam.sort_order != idx:
                updated = cam.model_copy(update={"sort_order": idx})
                await asyncio.to_thread(ctx.camera_repo.upsert, updated)
        return {"ok": True}

    @router.put("/api/setup/cameras/{camera_id}")
    async def update_setup_camera(
        camera_id: str,
        payload: SetupCameraUpdateIn,
    ) -> SetupCameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        normalized_name = payload.name.strip().lower()
        if any(
            c.id != camera_id and c.name.strip().lower() == normalized_name
            for c in ctx.camera_repo.list_all()
        ):
            raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")

        await ctx.check_host(payload.host, payload.port, allow_unresolved=True)

        _, _, _, _, existing_pass = parse_rtsp_url(cam.rtsp_url)
        can_reuse = same_camera_endpoint(cam.rtsp_url, payload.host, payload.port, payload.username)
        password = (
            payload.password
            if payload.password not in (None, "")
            else (existing_pass if can_reuse else "")
        )
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        sub_rtsp_url = (
            build_rtsp_url(
                payload.host,
                payload.port,
                payload.sub_path,
                payload.username,
                password,
            )
            if payload.sub_path
            else None
        )
        updated = cam.model_copy(
            update={
                "name": payload.name,
                "title": payload.title.strip(),
                "vendor": payload.vendor,
                "model": payload.model,
                "enabled": payload.enabled,
                "transcode_h264": payload.transcode_h264,
                "audio_mode": payload.audio_mode,
                "sort_order": payload.sort_order,
                "notifications_enabled": payload.notifications_enabled,
                "rtsp_url": rtsp_url,
                "sub_rtsp_url": sub_rtsp_url,
            }
        )
        await asyncio.to_thread(ctx.camera_repo.upsert, updated)
        stream_changed = (
            updated.rtsp_url != cam.rtsp_url
            or updated.sub_rtsp_url != cam.sub_rtsp_url
            or updated.enabled != cam.enabled
            or updated.transcode_h264 != cam.transcode_h264
            or updated.audio_mode != cam.audio_mode
        )
        if ctx.start_monitor:
            if stream_changed:
                await ctx.go2rtc.sync_streams(ctx.camera_repo.list_all())
                await ctx.monitor.restart_camera(updated)
                await ctx.vision_monitor.restart_camera(updated)
                await ctx.onvif_monitor.restart_camera(updated)
                await ctx.health_monitor.restart_camera(updated)
            else:
                ctx.monitor.update_camera(updated)
                ctx.vision_monitor.update_camera_metadata(updated)
                ctx.onvif_monitor.update_camera_metadata(updated)
                ctx.health_monitor.update_camera(updated)
        return SetupCameraOut.from_domain(updated)

    @router.patch("/api/setup/cameras/{camera_id}/quick", response_model=SetupCameraOut)
    async def quick_update_setup_camera(
        camera_id: str,
        payload: SetupCameraQuickPatchIn,
    ) -> SetupCameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        updates: dict[str, object] = {}
        if payload.name is not None:
            clean_name = payload.name.strip()
            if not clean_name:
                raise HTTPException(status_code=422, detail="Cameranaam mag niet leeg zijn")
            if any(
                c.id != camera_id and c.name.strip().lower() == clean_name.lower()
                for c in ctx.camera_repo.list_all()
            ):
                raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")
            updates["name"] = clean_name
        if payload.title is not None:
            updates["title"] = payload.title.strip()
        if payload.enabled is not None:
            updates["enabled"] = payload.enabled
        if payload.notifications_enabled is not None:
            updates["notifications_enabled"] = payload.notifications_enabled
        if payload.audio_mode is not None:
            updates["audio_mode"] = payload.audio_mode

        updated = cam.model_copy(update=updates)
        await asyncio.to_thread(ctx.camera_repo.upsert, updated)
        if ctx.start_monitor:
            if updated.enabled != cam.enabled or updated.audio_mode != cam.audio_mode:
                await ctx.go2rtc.sync_streams(ctx.camera_repo.list_all())
                await ctx.monitor.restart_camera(updated)
                await ctx.vision_monitor.restart_camera(updated)
                if updated.enabled != cam.enabled:
                    await ctx.onvif_monitor.restart_camera(updated)
                    await ctx.health_monitor.restart_camera(updated)
                else:
                    ctx.onvif_monitor.update_camera_metadata(updated)
                    ctx.health_monitor.update_camera(updated)
            else:
                ctx.monitor.update_camera(updated)
                ctx.vision_monitor.update_camera_metadata(updated)
                ctx.onvif_monitor.update_camera_metadata(updated)
                ctx.health_monitor.update_camera(updated)
        return SetupCameraOut.from_domain(updated)

    @router.post("/api/setup/cameras", status_code=201)
    async def create_setup_camera(payload: SetupCameraCreateIn) -> SetupCameraOut:
        if ctx.camera_repo.get(payload.id) is not None:
            raise HTTPException(status_code=409, detail="Camera ID already exists")

        normalized_name = payload.name.strip().lower()
        if any(c.name.strip().lower() == normalized_name for c in ctx.camera_repo.list_all()):
            raise HTTPException(status_code=409, detail="Cameranaam moet uniek zijn")

        await ctx.check_host(payload.host, payload.port, allow_unresolved=True)

        password = payload.password or ""
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        sub_rtsp_url = (
            build_rtsp_url(
                payload.host,
                payload.port,
                payload.sub_path,
                payload.username,
                password,
            )
            if payload.sub_path
            else None
        )
        new_cam = Camera(
            id=payload.id,
            name=payload.name,
            title=payload.title.strip(),
            vendor=payload.vendor,
            model=payload.model,
            enabled=payload.enabled,
            transcode_h264=payload.transcode_h264,
            audio_mode=payload.audio_mode,
            sort_order=payload.sort_order,
            notifications_enabled=payload.notifications_enabled,
            rtsp_url=rtsp_url,
            sub_rtsp_url=sub_rtsp_url,
        )
        await asyncio.to_thread(ctx.camera_repo.upsert, new_cam)
        if ctx.start_monitor:
            await ctx.go2rtc.sync_streams(ctx.camera_repo.list_all())
            ctx.monitor.start_camera(new_cam)
            ctx.vision_monitor.start_camera(new_cam)
            ctx.onvif_monitor.start_camera(new_cam)
            ctx.health_monitor.start_camera(new_cam)
        return SetupCameraOut.from_domain(new_cam)

    @router.get("/api/setup/recording-audio", response_model=RecordingAudioSettingsOut)
    async def get_recording_audio_settings() -> RecordingAudioSettingsOut:
        return RecordingAudioSettingsOut.from_domain(ctx.recording_audio)

    @router.put("/api/setup/recording-audio", response_model=RecordingAudioSettingsOut)
    async def update_recording_audio_settings(
        payload: RecordingAudioSettingsUpdateIn,
    ) -> RecordingAudioSettingsOut:
        updated = RecordingAudioSettings(
            mode=payload.mode,
            sample_rate=payload.sample_rate,
            bitrate=payload.bitrate,
        )
        await asyncio.to_thread(ctx.storage.save_recording_audio_settings, updated)
        ctx.recording_audio = updated
        await ctx.recorder.refresh_buffers()
        return RecordingAudioSettingsOut.from_domain(updated)

    @router.get("/api/setup/storage", response_model=StorageSettingsOut)
    async def get_storage_settings() -> StorageSettingsOut:
        return StorageSettingsOut.from_domain(ctx.storage_settings)

    @router.put("/api/setup/storage", response_model=StorageSettingsOut)
    async def update_storage_settings(
        payload: StorageSettingsUpdateIn,
    ) -> StorageSettingsOut:
        prev = ctx.storage_settings
        try:
            updated = StorageSettings(
                retention_days=payload.retention_days,
                max_recordings_gb=payload.max_recordings_gb,
                min_free_disk_pct=payload.min_free_disk_pct,
                free_disk_buffer_pct=payload.free_disk_buffer_pct,
                notify_on_cleanup=payload.notify_on_cleanup,
                protect_manual_recordings=payload.protect_manual_recordings,
                auto_warm_proxies=payload.auto_warm_proxies,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await asyncio.to_thread(ctx.storage.save_storage_settings, updated)
        ctx.storage_settings = updated
        if ctx.start_monitor and not prev.auto_warm_proxies and updated.auto_warm_proxies:
            ctx.start_proxy_backfill()
        return StorageSettingsOut.from_domain(updated)

    @router.post("/api/setup/storage/cleanup", response_model=StorageCleanupOut)
    async def run_storage_cleanup() -> StorageCleanupOut:
        report = await ctx.maintenance.run(notify=False)
        summary = await ctx.collect_storage_summary()
        return StorageCleanupOut(
            expired_removed=report.expired_removed,
            disk_space_removed=report.disk_space_removed,
            compat_cache_removed=report.compat_cache_removed,
            missing_removed=report.missing_removed,
            temp_files_removed=report.temp_files_removed,
            disk_free_gb=summary.disk_free_gb,
            disk_total_gb=summary.disk_total_gb,
            disk_used_pct=summary.disk_used_pct,
            recordings_gb=summary.recordings_gb,
            total_clips=summary.total_clips,
        )

    @router.get("/api/setup/notifications", response_model=NotificationSettingsOut)
    async def get_notification_settings() -> NotificationSettingsOut:
        current = await asyncio.to_thread(ctx.storage.load_notification_settings)
        return NotificationSettingsOut.from_domain(current)

    @router.put("/api/setup/notifications", response_model=NotificationSettingsOut)
    async def update_notification_settings(
        payload: NotificationSettingsUpdateIn,
    ) -> NotificationSettingsOut:
        new_ntfy_url = payload.ntfy_url.strip() or "https://ntfy.sh"
        new_webhook_url = payload.webhook_url.strip()
        new_smtp_host = payload.smtp_host.strip()
        await ctx.check_url(new_ntfy_url, allow_unresolved=True)
        if new_webhook_url:
            await ctx.check_url(new_webhook_url, allow_unresolved=True)
        if new_smtp_host:
            await ctx.check_host(new_smtp_host, payload.smtp_port, allow_unresolved=True)

        existing = await asyncio.to_thread(ctx.storage.load_notification_settings)
        can_reuse_ntfy = same_http_origin(existing.ntfy_url, new_ntfy_url)
        can_reuse_smtp = same_smtp_endpoint(
            existing.smtp_host,
            existing.smtp_port,
            existing.smtp_username,
            new_smtp_host,
            payload.smtp_port,
            payload.smtp_username,
            existing_use_tls=existing.smtp_use_tls,
            use_tls=payload.smtp_use_tls,
        )
        can_reuse_webhook = same_http_origin(existing.webhook_url, new_webhook_url)
        updated = NotificationSettings(
            enabled=payload.enabled,
            public_base_url=payload.public_base_url.strip(),
            cooldown_seconds=payload.cooldown_seconds,
            include_snapshot=payload.include_snapshot,
            notify_on_camera_offline=payload.notify_on_camera_offline,
            camera_offline_grace_seconds=payload.camera_offline_grace_seconds,
            ntfy_enabled=payload.ntfy_enabled,
            ntfy_url=new_ntfy_url,
            ntfy_topic=payload.ntfy_topic.strip(),
            ntfy_token=(
                payload.ntfy_token
                if payload.ntfy_token is not None and payload.ntfy_token != ""
                else (existing.ntfy_token if can_reuse_ntfy else "")
            ),
            telegram_enabled=payload.telegram_enabled,
            telegram_bot_token=(
                payload.telegram_bot_token
                if payload.telegram_bot_token is not None and payload.telegram_bot_token != ""
                else existing.telegram_bot_token
            ),
            telegram_chat_id=payload.telegram_chat_id.strip(),
            email_enabled=payload.email_enabled,
            smtp_host=new_smtp_host,
            smtp_port=payload.smtp_port,
            smtp_username=payload.smtp_username.strip(),
            smtp_password=(
                payload.smtp_password
                if payload.smtp_password is not None and payload.smtp_password != ""
                else (existing.smtp_password if can_reuse_smtp else "")
            ),
            smtp_from=payload.smtp_from.strip(),
            smtp_to=payload.smtp_to.strip(),
            smtp_use_tls=payload.smtp_use_tls,
            webhook_enabled=payload.webhook_enabled,
            webhook_url=new_webhook_url,
            webhook_secret=(
                payload.webhook_secret
                if payload.webhook_secret is not None and payload.webhook_secret != ""
                else (existing.webhook_secret if can_reuse_webhook else "")
            ),
        )
        await asyncio.to_thread(ctx.storage.save_notification_settings, updated)
        return NotificationSettingsOut.from_domain(updated)

    @router.post("/api/setup/notifications/test")
    async def test_notification_settings() -> dict[str, list[str]]:
        current = await asyncio.to_thread(ctx.storage.load_notification_settings)
        if current.ntfy_enabled and current.ntfy_topic.strip():
            await ctx.check_url(
                current.ntfy_url.strip() or "https://ntfy.sh",
                allow_unresolved=False,
            )
        if current.webhook_enabled and current.webhook_url.strip():
            await ctx.check_url(current.webhook_url.strip(), allow_unresolved=False)
        if current.email_enabled and current.smtp_host.strip() and current.smtp_to.strip():
            await ctx.check_host(
                current.smtp_host.strip(),
                current.smtp_port,
                allow_unresolved=False,
            )
        cams = ctx.camera_repo.list_all()
        cam_id = cams[0].id if cams else "camera"
        results = await ctx.notifier.send_test(current, cam_id)
        return {"results": results}

    @router.post("/api/setup/cameras/{camera_id}/test")
    async def test_setup_camera(camera_id: str, payload: SetupTestIn) -> SetupTestOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        await ctx.check_host(payload.host, payload.port, allow_unresolved=True)

        _, _, _, _, existing_pass = parse_rtsp_url(cam.rtsp_url)
        can_reuse = same_camera_endpoint(cam.rtsp_url, payload.host, payload.port, payload.username)
        password = (
            payload.password
            if payload.password not in (None, "")
            else (existing_pass if can_reuse else "")
        )
        rtsp_url = build_rtsp_url(
            payload.host,
            payload.port,
            payload.path,
            payload.username,
            password,
        )
        async with ctx.probe_semaphore:
            if ctx.allowed_loopback_ports:
                result = await ctx.probe_rtsp(
                    rtsp_url,
                    allowed_loopback_ports=ctx.allowed_loopback_ports,
                )
            else:
                result = await ctx.probe_rtsp(rtsp_url)
        if result.ok:
            ctx.probe_cache[camera_id] = result
            ctx.recorder.set_video_codec(camera_id, result.video_codec)
            await ctx.recorder.apply_auto_audio_mode(camera_id, result.recommended_audio_mode)
        return SetupTestOut(
            ok=result.ok,
            detail=result.detail,
            is_hevc=result.is_hevc,
            audio_codec=result.audio_codec,
            audio_sample_rate=result.audio_sample_rate,
            audio_warning=result.audio_warning,
            recommended_audio_mode=result.recommended_audio_mode if result.ok else None,
            video_codec=result.video_codec,
            width=result.width,
            height=result.height,
            fps=result.fps,
            keyframe_interval_seconds=result.keyframe_interval_seconds,
            keyframe_warning=result.keyframe_warning,
        )

    @router.post("/api/setup/cameras/{camera_id}/onvif/test", response_model=OnvifTestOut)
    async def test_setup_camera_onvif(
        camera_id: str,
        payload: OnvifTestIn,
    ) -> OnvifTestOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        host, _, _, _, _ = parse_rtsp_url(cam.rtsp_url)
        port = payload.port if payload.port is not None else cam.onvif.port
        await ctx.check_host(host, port, allow_unresolved=False)
        async with ctx.probe_semaphore:
            result = await ctx.onvif_client.probe(cam, port_override=port)
        return OnvifTestOut(
            ok=result.ok,
            detail=result.detail,
            events_url=result.events_url,
            topics=list(result.topics),
            supported_types=list(result.supported_types),
        )

    return router

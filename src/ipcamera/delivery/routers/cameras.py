"""Camera listing, trigger configuration, and manual recording endpoints."""

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from ipcamera.delivery.context import AppContext
from ipcamera.delivery.schemas import (
    CameraOut,
    OnvifUpdateIn,
    TriggersToggleIn,
    TriggerUpdateIn,
    VisionUpdateIn,
)


def build_router(ctx: AppContext) -> APIRouter:
    """Create routes for ``/api/cameras`` operations."""
    router = APIRouter()

    @router.get("/api/cameras")
    async def list_cameras() -> list[CameraOut]:
        result: list[CameraOut] = []
        for cam in ctx.camera_repo.list_all():
            if not cam.enabled:
                continue
            snap = ctx.health_monitor.snapshot(cam.id)
            result.append(
                CameraOut.from_domain(
                    cam,
                    health_status=snap.status.value,
                    offline_since=snap.offline_since,
                )
            )
        return result

    @router.patch("/api/cameras/{camera_id}/trigger")
    async def update_trigger(camera_id: str, payload: TriggerUpdateIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")

        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.audio_trigger.model_dump() | updates
            if "mode" in updates:
                merged.pop("enabled", None)
                merged.pop("ai_enabled", None)
            elif "enabled" in updates or "ai_enabled" in updates:
                merged.pop("mode", None)
            new_trigger = type(cam.audio_trigger).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated_cam = cam.model_copy(update={"audio_trigger": new_trigger})
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        if ctx.start_monitor and new_trigger.speech_bandpass != cam.audio_trigger.speech_bandpass:
            await ctx.monitor.restart_camera(updated_cam)
        else:
            ctx.monitor.update_trigger_config(camera_id, new_trigger)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.patch("/api/cameras/{camera_id}/vision", response_model=CameraOut)
    async def update_vision(camera_id: str, payload: VisionUpdateIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.vision.model_dump() | updates
            new_vision = type(cam.vision).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        disable_onvif = new_vision.enabled and cam.onvif.enabled
        update_fields: dict[str, object] = {"vision": new_vision}
        if disable_onvif:
            update_fields["onvif"] = cam.onvif.model_copy(update={"enabled": False})
        updated_cam = cam.model_copy(update=update_fields)
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        if ctx.start_monitor:
            await ctx.vision_monitor.restart_camera(updated_cam)
            if disable_onvif:
                await ctx.onvif_monitor.restart_camera(updated_cam)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.patch("/api/cameras/{camera_id}/onvif", response_model=CameraOut)
    async def update_onvif(camera_id: str, payload: OnvifUpdateIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updates = payload.model_dump(exclude_none=True)
        try:
            merged = cam.onvif.model_dump() | updates
            new_onvif = type(cam.onvif).model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        disable_vision = new_onvif.enabled and cam.vision.enabled
        update_fields: dict[str, object] = {"onvif": new_onvif}
        if disable_vision:
            update_fields["vision"] = cam.vision.model_copy(update={"enabled": False})
        updated_cam = cam.model_copy(update=update_fields)
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        if ctx.start_monitor:
            await ctx.onvif_monitor.restart_camera(updated_cam)
            if disable_vision:
                await ctx.vision_monitor.restart_camera(updated_cam)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.patch("/api/cameras/{camera_id}/triggers", response_model=CameraOut)
    async def toggle_camera_triggers(camera_id: str, payload: TriggersToggleIn) -> CameraOut:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        updated_cam = cam.model_copy(update={"triggers_enabled": payload.triggers_enabled})
        await asyncio.to_thread(ctx.camera_repo.upsert, updated_cam)
        ctx.monitor.update_camera(updated_cam)
        if ctx.start_monitor:
            await ctx.vision_monitor.restart_camera(updated_cam)
            await ctx.onvif_monitor.restart_camera(updated_cam)
        snap = ctx.health_monitor.snapshot(camera_id)
        return CameraOut.from_domain(
            updated_cam,
            health_status=snap.status.value,
            offline_since=snap.offline_since,
        )

    @router.post("/api/cameras/{camera_id}/record/start")
    async def start_manual_record(camera_id: str) -> dict[str, bool]:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None or not cam.enabled:
            raise HTTPException(status_code=404, detail="Camera not found or disabled")
        await ctx.monitor.start_manual_recording(cam)
        return {"recording": True}

    @router.post("/api/cameras/{camera_id}/record/stop")
    async def stop_manual_record(camera_id: str) -> dict[str, object]:
        cam = ctx.camera_repo.get(camera_id)
        if cam is None:
            raise HTTPException(status_code=404, detail="Camera not found")
        clip = await ctx.monitor.stop_manual_recording(camera_id)
        return {"recording": False, "clip_id": clip.id if clip is not None else None}

    return router

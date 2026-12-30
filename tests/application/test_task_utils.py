"""Unit tests for BackgroundTaskGroup lifecycle and exception logging."""

import asyncio
import logging

from pytest import LogCaptureFixture

from ipcamera.application.task_utils import BackgroundTaskGroup


async def test_background_task_group_logs_failure_and_prunes(
    caplog: LogCaptureFixture,
) -> None:
    group = BackgroundTaskGroup()

    async def _boom() -> None:
        raise RuntimeError("notify exploded")

    with caplog.at_level(logging.ERROR):
        task = group.spawn(_boom(), name="notify-cam1")
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    assert len(group._tasks) == 0
    assert "notify-cam1" in caplog.text
    assert "notify exploded" in caplog.text


async def test_background_task_group_cancel_all_cancels_pending() -> None:
    group = BackgroundTaskGroup()
    cancelled = False

    async def _wait() -> None:
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled = True
            raise

    group.spawn(_wait(), name="pending-task")
    await asyncio.sleep(0)
    await group.cancel_all()

    assert cancelled is True
    assert len(group._tasks) == 0

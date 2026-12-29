"""Multi-channel notification dispatcher (ntfy, Telegram, SMTP email, and webhook)."""

import asyncio
import base64
import json
import logging
import smtplib
from collections.abc import Awaitable, Callable
from datetime import datetime
from email.message import EmailMessage

import httpx

from ipcamera.application.ports import SnapshotSource
from ipcamera.domain.models import NotificationEvent, NotificationSettings

logger = logging.getLogger(__name__)

_REASON_LABELS = {
    "person": "Persoon gedetecteerd",
    "cat": "Kat gedetecteerd",
    "dog": "Hond gedetecteerd",
    "speech": "Spraak gedetecteerd",
    "doorbell": "Deurbel gedetecteerd",
    "alarm": "Alarm / Glas gedetecteerd",
    "impact": "Harde knal gedetecteerd",
    "audio": "Geluid boven drempel",
    "manual": "Handmatige opname",
}


def build_camera_link(base_url: str, camera_id: str) -> str:
    """Build a direct URL that opens the triggered camera on the Live view."""
    clean = base_url.strip().rstrip("/")
    if not clean:
        return f"/#camera={camera_id}"
    return f"{clean}/#camera={camera_id}"


def build_event_link(base_url: str, event: NotificationEvent) -> str:
    """Build the target URL for a camera trigger or system notification event."""
    if event.link_path:
        clean = base_url.strip().rstrip("/")
        path = event.link_path if event.link_path.startswith("/") else f"/{event.link_path}"
        return f"{clean}{path}" if clean else path
    return build_camera_link(base_url, event.camera_id)


def format_notification_text(event: NotificationEvent, camera_url: str) -> tuple[str, str]:
    """Return (title, body) in Dutch for a camera trigger or system event."""
    reason_text = _REASON_LABELS.get(event.reason, event.reason)
    title = f"IPCamera: {event.camera_name}"
    local_time = event.timestamp.astimezone().strftime("%H:%M:%S")
    lines = [f"{reason_text} om {local_time}"]
    if camera_url.startswith("http"):
        link_label = "Open instellingen" if event.link_path else "Open camera"
        lines.append(f"{link_label}: {camera_url}")
    return title, "\n".join(lines)


class NotificationDispatcher:
    """Dispatches camera trigger alerts with per-camera cooldown and optional snapshots."""

    def __init__(
        self,
        load_settings: Callable[[], NotificationSettings],
        snapshot_source: SnapshotSource | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._load_settings = load_settings
        self._snapshot_source = snapshot_source
        self._transport = http_transport
        self._last_sent: dict[str, datetime] = {}

    async def notify(self, event: NotificationEvent) -> None:
        """Send alerts to all enabled channels if global notifications and cooldown allow."""
        settings = self._load_settings()
        if not settings.enabled:
            return

        last_at = self._last_sent.get(event.camera_id)
        if last_at is not None:
            elapsed = (event.timestamp - last_at).total_seconds()
            if elapsed < settings.cooldown_seconds:
                return
        self._last_sent[event.camera_id] = event.timestamp

        snapshot = event.snapshot_jpeg
        if (
            event.include_snapshot
            and snapshot is None
            and settings.include_snapshot
            and self._snapshot_source is not None
        ):
            snapshot = await self._snapshot_source.fetch_snapshot(event.camera_id)

        enriched = NotificationEvent(
            camera_id=event.camera_id,
            camera_name=event.camera_name,
            reason=event.reason,
            timestamp=event.timestamp,
            snapshot_jpeg=snapshot,
            include_snapshot=event.include_snapshot,
            link_path=event.link_path,
        )
        await self._dispatch_all(settings, enriched)

    async def send_test(self, settings: NotificationSettings, camera_id: str) -> list[str]:
        """Send a test alert to all currently enabled channels and return status lines."""
        event = NotificationEvent(
            camera_id=camera_id,
            camera_name=f"Test ({camera_id})",
            reason="person",
            timestamp=datetime.now().astimezone(),
        )
        results: list[str] = []
        tasks: list[tuple[str, Awaitable[None]]] = []
        camera_url = build_camera_link(settings.public_base_url, event.camera_id)
        title, body = format_notification_text(event, camera_url)

        async with httpx.AsyncClient(timeout=8.0, transport=self._transport) as client:
            if settings.ntfy_enabled and settings.ntfy_topic.strip():
                tasks.append(
                    ("ntfy", self._send_ntfy(client, settings, event, title, body, camera_url))
                )
            if (
                settings.telegram_enabled
                and settings.telegram_bot_token.strip()
                and settings.telegram_chat_id.strip()
            ):
                tasks.append(
                    (
                        "Telegram",
                        self._send_telegram(client, settings, event, title, body, camera_url),
                    )
                )
            if settings.email_enabled and settings.smtp_host.strip() and settings.smtp_to.strip():
                tasks.append(
                    ("E-mail", asyncio.to_thread(self._send_email, settings, event, title, body))
                )
            if settings.webhook_enabled and settings.webhook_url.strip():
                tasks.append(
                    (
                        "Webhook",
                        self._send_webhook(client, settings, event, camera_url),
                    )
                )

            if not tasks:
                return ["Geen actief kanaal geconfigureerd."]

            outcomes = await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)
            for (name, _), outcome in zip(tasks, outcomes, strict=True):
                if isinstance(outcome, BaseException):
                    results.append(f"{name}: fout ({outcome})")
                else:
                    results.append(f"{name}: verzonden")
        return results

    async def _dispatch_all(self, settings: NotificationSettings, event: NotificationEvent) -> None:
        camera_url = build_event_link(settings.public_base_url, event)
        title, body = format_notification_text(event, camera_url)

        async with httpx.AsyncClient(timeout=8.0, transport=self._transport) as client:
            coros: list[Awaitable[None]] = []
            if settings.ntfy_enabled and settings.ntfy_topic.strip():
                coros.append(self._send_ntfy(client, settings, event, title, body, camera_url))
            if (
                settings.telegram_enabled
                and settings.telegram_bot_token.strip()
                and settings.telegram_chat_id.strip()
            ):
                coros.append(self._send_telegram(client, settings, event, title, body, camera_url))
            if settings.email_enabled and settings.smtp_host.strip() and settings.smtp_to.strip():
                coros.append(asyncio.to_thread(self._send_email, settings, event, title, body))
            if settings.webhook_enabled and settings.webhook_url.strip():
                coros.append(self._send_webhook(client, settings, event, camera_url))

            if not coros:
                return
            outcomes = await asyncio.gather(*coros, return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome, Exception):
                    logger.warning("Notification delivery failed: %s", outcome)

    async def _send_ntfy(
        self,
        client: httpx.AsyncClient,
        settings: NotificationSettings,
        event: NotificationEvent,
        title: str,
        body: str,
        camera_url: str,
    ) -> None:
        base = settings.ntfy_url.strip().rstrip("/") or "https://ntfy.sh"
        url = f"{base}/{settings.ntfy_topic.strip().lstrip('/')}"
        headers: dict[str, str] = {
            "X-Title": title,
            "X-Priority": "high",
            "X-Tags": "camera,bell",
        }
        if camera_url.startswith("http"):
            action_label = "Open instellingen" if event.link_path else "Open camera"
            headers["X-Click"] = camera_url
            headers["X-Actions"] = f"view, {action_label}, {camera_url}"
        if settings.ntfy_token.strip():
            headers["Authorization"] = f"Bearer {settings.ntfy_token.strip()}"

        if event.snapshot_jpeg:
            headers["X-Message"] = body.replace("\n", " — ")
            headers["X-Filename"] = f"{event.camera_id}.jpg"
            resp = await client.post(url, content=event.snapshot_jpeg, headers=headers)
        else:
            resp = await client.post(url, content=body.encode("utf-8"), headers=headers)
        resp.raise_for_status()

    async def _send_telegram(
        self,
        client: httpx.AsyncClient,
        settings: NotificationSettings,
        event: NotificationEvent,
        title: str,
        body: str,
        camera_url: str,
    ) -> None:
        token = settings.telegram_bot_token.strip()
        chat_id = settings.telegram_chat_id.strip()
        text = f"{title}\n{body}"
        action_label = "Open instellingen" if event.link_path else "Open camera"
        reply_markup = (
            json.dumps({"inline_keyboard": [[{"text": action_label, "url": camera_url}]]})
            if camera_url.startswith("http")
            else None
        )

        if event.snapshot_jpeg:
            data: dict[str, str] = {
                "chat_id": chat_id,
                "caption": text,
            }
            if reply_markup is not None:
                data["reply_markup"] = reply_markup
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data=data,
                files={"photo": (f"{event.camera_id}.jpg", event.snapshot_jpeg, "image/jpeg")},
            )
        else:
            payload: dict[str, object] = {
                "chat_id": chat_id,
                "text": text,
            }
            if reply_markup is not None:
                payload["reply_markup"] = json.loads(reply_markup)
            resp = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
            )
        if resp.is_error:
            msg = f"HTTP {resp.status_code}: {resp.text[:160]}"
            raise RuntimeError(msg)

    def _send_email(
        self,
        settings: NotificationSettings,
        event: NotificationEvent,
        title: str,
        body: str,
    ) -> None:
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = settings.smtp_from.strip() or settings.smtp_username.strip()
        msg["To"] = settings.smtp_to.strip()
        msg.set_content(body)
        if event.snapshot_jpeg:
            msg.add_attachment(
                event.snapshot_jpeg,
                maintype="image",
                subtype="jpeg",
                filename=f"{event.camera_id}.jpg",
            )

        with smtplib.SMTP(settings.smtp_host.strip(), settings.smtp_port, timeout=10) as smtp:
            if settings.smtp_use_tls:
                smtp.starttls()
            if settings.smtp_username.strip():
                smtp.login(settings.smtp_username.strip(), settings.smtp_password)
            smtp.send_message(msg)

    async def _send_webhook(
        self,
        client: httpx.AsyncClient,
        settings: NotificationSettings,
        event: NotificationEvent,
        camera_url: str,
    ) -> None:
        headers: dict[str, str] = {}
        if settings.webhook_secret.strip():
            headers["X-Webhook-Secret"] = settings.webhook_secret.strip()
        payload: dict[str, object] = {
            "camera_id": event.camera_id,
            "camera_name": event.camera_name,
            "reason": event.reason,
            "timestamp": event.timestamp.isoformat(),
            "camera_url": camera_url,
            "snapshot_base64": (
                base64.b64encode(event.snapshot_jpeg).decode("ascii")
                if event.snapshot_jpeg
                else None
            ),
        }
        resp = await client.post(settings.webhook_url.strip(), json=payload, headers=headers)
        resp.raise_for_status()

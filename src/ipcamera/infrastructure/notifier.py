"""Multi-channel notification dispatcher (ntfy, Telegram, SMTP email, and webhook)."""

import asyncio
import base64
import json
import logging
import re
import smtplib
import ssl
from collections.abc import Awaitable, Callable
from datetime import datetime
from email.message import EmailMessage
from urllib.parse import quote, urlsplit

import httpx

from ipcamera.application.ports import SnapshotSource
from ipcamera.domain.models import NotificationEvent, NotificationSettings
from ipcamera.infrastructure.network_guard import (
    HostResolver,
    validate_outbound_host,
    validate_outbound_url,
)

logger = logging.getLogger(__name__)

_REASON_LABELS = {
    "person": "Persoon gedetecteerd",
    "cat": "Kat gedetecteerd",
    "dog": "Hond gedetecteerd",
    "pet": "Dier gedetecteerd",
    "vehicle": "Voertuig gedetecteerd",
    "motion": "Beweging gedetecteerd",
    "speech": "Spraak gedetecteerd",
    "doorbell": "Deurbel gedetecteerd",
    "alarm": "Alarm / Glas gedetecteerd",
    "impact": "Harde knal gedetecteerd",
    "audio": "Geluid boven drempel",
    "manual": "Handmatige opname",
    "camera_offline": "Camera onbereikbaar",
    "camera_recovered": "Camera weer online",
}


def _link_label(event: NotificationEvent) -> str:
    if event.link_path == "/info":
        return "Open systeeminfo"
    if event.link_path:
        return "Open instellingen"
    return "Open camera"


def _ntfy_tags(event: NotificationEvent) -> str:
    if event.reason == "camera_offline":
        return "warning,camera"
    if event.reason == "camera_recovered":
        return "white_check_mark,camera"
    return "camera,bell"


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
        link_label = _link_label(event)
        lines.append(f"{link_label}: {camera_url}")
    return title, "\n".join(lines)


_BOT_TOKEN_PATH_RE = re.compile(r"bot[^\s/]+/", re.IGNORECASE)


def _scrub_secret(text: str, secret: str) -> str:
    result = _BOT_TOKEN_PATH_RE.sub("bot***/", text)
    clean = secret.strip()
    if clean:
        result = result.replace(clean, "***").replace(quote(clean, safe=""), "***")
    return result


def _validate_ntfy_base_and_topic(base_url: str, topic: str) -> tuple[str, str]:
    parsed = urlsplit(base_url)
    if parsed.query or parsed.fragment:
        raise ValueError("ntfy URL must not contain query or fragment")
    clean_topic = topic.strip()
    if not clean_topic:
        raise ValueError("ntfy topic must not be empty")
    if (
        clean_topic in {".", ".."}
        or ".." in clean_topic
        or any(ch in clean_topic for ch in "/\\?#")
        or any(ch.isspace() or ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in clean_topic)
    ):
        raise ValueError("Invalid ntfy topic")
    return base_url.rstrip("/"), quote(clean_topic, safe="")


class NotificationDispatcher:
    """Dispatches camera trigger alerts with per-camera cooldown and optional snapshots."""

    def __init__(
        self,
        load_settings: Callable[[], NotificationSettings],
        snapshot_source: SnapshotSource | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        *,
        allowed_loopback_ports: frozenset[int] = frozenset(),
        resolver: HostResolver | None = None,
    ) -> None:
        self._load_settings = load_settings
        self._snapshot_source = snapshot_source
        self._transport = http_transport
        self._allowed_loopback_ports = allowed_loopback_ports
        self._resolver = resolver
        self._last_sent: dict[str, datetime] = {}

    async def notify(self, event: NotificationEvent) -> None:
        """Send alerts to all enabled channels if global notifications and cooldown allow."""
        settings = self._load_settings()
        if not settings.enabled:
            return

        cooldown_key = event.cooldown_key or event.camera_id
        last_at = self._last_sent.get(cooldown_key)
        if last_at is not None:
            elapsed = (event.timestamp - last_at).total_seconds()
            if elapsed < settings.cooldown_seconds:
                return
        self._last_sent[cooldown_key] = event.timestamp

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
            cooldown_key=event.cooldown_key,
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

        async with httpx.AsyncClient(
            timeout=8.0, transport=self._transport, follow_redirects=False
        ) as client:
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
                    ("E-mail", self._send_email_checked(settings, event, title, body))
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
                if isinstance(outcome, BaseException) and not isinstance(outcome, Exception):
                    raise outcome
                if isinstance(outcome, Exception):
                    detail = _scrub_secret(str(outcome), settings.telegram_bot_token)
                    results.append(f"{name}: fout ({detail})")
                else:
                    results.append(f"{name}: verzonden")
        return results

    async def _dispatch_all(self, settings: NotificationSettings, event: NotificationEvent) -> None:
        camera_url = build_event_link(settings.public_base_url, event)
        title, body = format_notification_text(event, camera_url)

        async with httpx.AsyncClient(
            timeout=8.0, transport=self._transport, follow_redirects=False
        ) as client:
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
                coros.append(self._send_email_checked(settings, event, title, body))
            if settings.webhook_enabled and settings.webhook_url.strip():
                coros.append(self._send_webhook(client, settings, event, camera_url))

            if not coros:
                return
            outcomes = await asyncio.gather(*coros, return_exceptions=True)
            for outcome in outcomes:
                if isinstance(outcome, Exception):
                    detail = _scrub_secret(str(outcome), settings.telegram_bot_token)
                    logger.warning(
                        "Notification delivery failed (%s): %s",
                        type(outcome).__name__,
                        detail,
                    )

    async def _send_ntfy(
        self,
        client: httpx.AsyncClient,
        settings: NotificationSettings,
        event: NotificationEvent,
        title: str,
        body: str,
        camera_url: str,
    ) -> None:
        base_raw = settings.ntfy_url.strip().rstrip("/") or "https://ntfy.sh"
        base, encoded_topic = _validate_ntfy_base_and_topic(base_raw, settings.ntfy_topic)
        await validate_outbound_url(
            base,
            allowed_loopback_ports=self._allowed_loopback_ports,
            resolver=self._resolver,
        )
        url = f"{base}/{encoded_topic}"
        headers: dict[str, str] = {
            "X-Title": title,
            "X-Priority": "high",
            "X-Tags": _ntfy_tags(event),
        }
        if camera_url.startswith("http"):
            action_label = _link_label(event)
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
        action_label = _link_label(event)
        reply_markup = (
            json.dumps({"inline_keyboard": [[{"text": action_label, "url": camera_url}]]})
            if camera_url.startswith("http")
            else None
        )

        try:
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
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            msg = f"Telegram transport error: {type(exc).__name__}"
            raise RuntimeError(msg) from None
        if resp.is_error:
            safe_body = _scrub_secret(resp.text, token)[:160]
            msg = f"HTTP {resp.status_code}: {safe_body}"
            raise RuntimeError(msg)

    async def _send_email_checked(
        self,
        settings: NotificationSettings,
        event: NotificationEvent,
        title: str,
        body: str,
    ) -> None:
        await validate_outbound_host(
            settings.smtp_host.strip(),
            settings.smtp_port,
            allowed_loopback_ports=self._allowed_loopback_ports,
            resolver=self._resolver,
        )
        await asyncio.to_thread(self._send_email, settings, event, title, body)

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
                smtp.starttls(context=ssl.create_default_context())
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
        webhook_url = settings.webhook_url.strip()
        await validate_outbound_url(
            webhook_url,
            allowed_loopback_ports=self._allowed_loopback_ports,
            resolver=self._resolver,
        )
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
        resp = await client.post(webhook_url, json=payload, headers=headers)
        resp.raise_for_status()

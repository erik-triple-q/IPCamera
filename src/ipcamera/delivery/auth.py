"""Lightweight HMAC-signed cookie session helpers."""

import hashlib
import hmac
import time

SESSION_COOKIE_NAME = "ipcam_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600


def verify_credentials(
    username: str,
    password: str,
    expected_username: str,
    expected_password: str,
) -> bool:
    """Constant-time comparison of submitted login credentials."""
    user_ok = hmac.compare_digest(username.encode("utf-8"), expected_username.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), expected_password.encode("utf-8"))
    return user_ok and pass_ok


def derive_signing_key(secret: str, password: str) -> bytes:
    """Derive a session signing key bound to both server secret and current password."""
    return hmac.new(
        secret.encode("utf-8"),
        password.encode("utf-8"),
        hashlib.sha256,
    ).digest()


def sign_session(
    username: str,
    secret: str,
    *,
    password: str = "",
    epoch: int = 0,
    now: int | None = None,
) -> str:
    """Create a signed session token valid for 30 days."""
    current = int(time.time()) if now is None else now
    expires = current + SESSION_TTL_SECONDS
    payload = f"{username}:{epoch}:{expires}"
    key = derive_signing_key(secret, password)
    sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_session(
    token: str | None,
    secret: str,
    *,
    password: str = "",
    expected_epoch: int = 0,
    now: int | None = None,
) -> str | None:
    """Validate a signed session token and return the username, or None."""
    if not token:
        return None
    parts = token.rsplit(":", 3)
    if len(parts) != 4:
        return None
    username, epoch_str, expires_str, sig = parts
    try:
        epoch = int(epoch_str)
        expires = int(expires_str)
    except ValueError:
        return None
    current = int(time.time()) if now is None else now
    if epoch != expected_epoch or expires < current:
        return None
    payload = f"{username}:{epoch_str}:{expires_str}"
    key = derive_signing_key(secret, password)
    expected_sig = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig.encode("utf-8"), expected_sig.encode("utf-8")):
        return None
    return username

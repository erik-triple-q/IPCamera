# Security Policy

## Supported versions

IPCamera is pre-1.0. Security fixes are made on the `main` branch only.

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Report them privately via [GitHub Security Advisories](../../security/advisories/new) ("Report a vulnerability" on the Security tab).

Include affected version or commit, reproduction steps and the impact you expect. You can expect an acknowledgement within a week. Please allow time for a fix before public disclosure.

## Threat model

IPCamera is designed for **self-hosted use on a trusted private network or VPN**. It is not hardened for direct exposure to the public internet. In particular:

- There is a single login account; there are no per-user roles.
- Camera RTSP credentials are stored in plain text in `.env`, `cameras.yaml`, the SQLite database and the generated `go2rtc.yaml`, because go2rtc needs them to connect.
- go2rtc's own API (port `1984`) and RTSP relay (port `8554`) are unauthenticated, so the generated config binds them to `127.0.0.1` only; browsers reach go2rtc exclusively through the app's authenticated proxy. Do not change these bindings in `go2rtc.yaml`. Only the WebRTC port `8555` listens on all interfaces, for WebRTC media.

## Built-in hardening

- **Authentication & session revocation:** Empty `IPCAM_AUTH_PASSWORD` is rejected at startup when auth is enabled; default passwords (`ipcamera`, `changeme`) trigger a startup warning. Session cookies are signed with a key derived from both `IPCAM_AUTH_SECRET` and `IPCAM_AUTH_PASSWORD` (so changing credentials revokes existing sessions) and carry a server-side `session_epoch` incremented on `POST /logout`.
- **Login rate limiting & CSRF protection:** Failed logins are rate-limited per client IP (`5` attempts per `5` minutes → HTTP `429`). State-changing requests and WebSockets validate Fetch Metadata / `Origin` / `Referer` against the effective host and scheme, rejecting cross-origin and cross-port browser requests.
- **Strict CSP & local fonts:** Responses include `Content-Security-Policy` (`script-src 'self'`, `font-src 'self'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, `Permissions-Policy`, and `Cache-Control: no-store` on API and authenticated HTML routes. IBM Plex WOFF2 fonts are bundled locally with zero external font requests.
- **Outbound SSRF & secret-reuse protection:** Camera probes/RTSP and outbound notifications block loopback (`127.0.0.0/8`, `::1`, `localhost`), unspecified (`0.0.0.0/8`), link-local/metadata (`169.254.0.0/16`, `fe80::/10`), and multicast addresses (plus IPv4-mapped/embedded equivalents). Stored camera and notification secrets are never reused when changing the target host, port, scheme, username, or downgrading SMTP TLS.
- **Emergency disk-space safety floor:** If free disk space drops below `3%`, maintenance deletes the oldest non-active clips even when manual-clip protection is enabled or normal low-disk cleanup is disabled, keeping SQLite and the host healthy.

## Deployment checklist

1. **Change the default login.** Set `IPCAM_AUTH_USERNAME` and `IPCAM_AUTH_PASSWORD` in `.env`; never keep the defaults.
2. **Keep secrets out of git.** `.env`, `cameras.yaml`, `go2rtc.yaml`, `data/` and `recordings/` are git-ignored; keep it that way. Only the `*.example` templates are tracked.
3. **Restrict network access.** Use a VPN such as Tailscale, or a reverse proxy with TLS. Do not port-forward `7000`, `1984` or `8554`.
4. **Firewall the host.** Allow the app port (and `8555` for WebRTC) from your LAN or VPN only.
5. **Protect the data directory.** `data/` contains the session key and camera credentials; it should be readable by the service user only.
6. **Keep dependencies current.** Rebuild the image regularly to pick up Debian, FFmpeg and Python security updates.

## Sharing logs and configuration

When asking for help, remove passwords, tokens, IP addresses, hostnames and RTSP URLs from anything you post. The app masks credentials in connection-test errors, but other log lines may still contain addresses.

# Security Policy

## Deployment Guidelines

IPCamera is designed for **self-hosted use on a private LAN or VPN** (such as Tailscale Serve) — not for direct exposure to the public internet without a reverse proxy and TLS.

Before deploying:
1. **Change default credentials immediately:** Update `IPCAM_AUTH_USERNAME` and `IPCAM_AUTH_PASSWORD` in `.env` (never keep the default `admin` / `ipcamera`).
2. **Protect RTSP credentials:** Keep `.env`, `cameras.yaml`, `go2rtc.yaml`, and `data/` out of version control (all are listed in `.gitignore`).
3. **Restrict network access:** Bind behind Tailscale or a local reverse proxy with HTTPS rather than port-forwarding port `7000` directly.

## Reporting a Vulnerability

If you discover a security issue, please report it privately via GitHub Security Advisories (or directly to the repository maintainer) rather than opening a public issue. Include reproduction steps and affected versions so it can be addressed promptly.

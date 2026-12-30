# Multi-stage Dockerfile for Raspberry Pi 5 (linux/arm64) and amd64
FROM python:3.14-slim-trixie AS builder

COPY --from=ghcr.io/astral-sh/uv:0.9.30 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src

# --frozen: install exactly what uv.lock pins, never re-resolve during a build.
RUN uv sync --frozen --no-dev


FROM python:3.14-slim-trixie AS runtime

# trixie ships ffmpeg 7.1 (bookworm: 5.1)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Pinned go2rtc release, verified by checksum
ARG TARGETARCH=arm64
ARG GO2RTC_VERSION=1.9.15
ARG GO2RTC_SHA256_ARM64=af416f22b21a24ab83b8d78642190b4932ae695b4e386853f11d1b0319781763
ARG GO2RTC_SHA256_AMD64=20b46c6910734cb05ecefb234066f36868ff19b42ba1418a7a32e13a3e035712
RUN case "${TARGETARCH}" in \
      arm64) sha="${GO2RTC_SHA256_ARM64}" ;; \
      amd64) sha="${GO2RTC_SHA256_AMD64}" ;; \
      *) echo "unsupported arch ${TARGETARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /usr/local/bin/go2rtc \
      "https://github.com/AlexxIT/go2rtc/releases/download/v${GO2RTC_VERSION}/go2rtc_linux_${TARGETARCH}" \
    && echo "${sha}  /usr/local/bin/go2rtc" | sha256sum -c - \
    && chmod +x /usr/local/bin/go2rtc

# Non-root runtime user; uid 1000 matches the default Raspberry Pi OS user owning the volumes
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin ipcam

WORKDIR /app
COPY scripts/install_yamnet.sh scripts/install_silero_vad.sh scripts/install_yolo.sh /app/scripts/
RUN chmod +x /app/scripts/install_yamnet.sh /app/scripts/install_silero_vad.sh /app/scripts/install_yolo.sh \
    && /app/scripts/install_yamnet.sh /app/models \
    && /app/scripts/install_silero_vad.sh /app/models \
    && /app/scripts/install_yolo.sh /app/models
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src
COPY deploy/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh \
    && mkdir -p /app/recordings /app/data \
    && chown -R ipcam:ipcam /app/recordings /app/data

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

USER ipcam

# Healthy only when both the web app and go2rtc answer
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${IPCAM_PORT:-7000}/health" >/dev/null \
   && curl -fsS "http://127.0.0.1:1984/api" >/dev/null || exit 1

ENTRYPOINT ["/entrypoint.sh"]

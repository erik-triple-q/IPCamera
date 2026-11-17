# Multi-stage Dockerfile for Raspberry Pi 5 (linux/arm64) and amd64
FROM python:3.14-slim-bookworm AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src

RUN uv sync --no-dev


FROM python:3.14-slim-bookworm AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install go2rtc binary matching target architecture
ARG TARGETARCH=arm64
ADD https://github.com/AlexxIT/go2rtc/releases/latest/download/go2rtc_linux_${TARGETARCH} /usr/local/bin/go2rtc
RUN chmod +x /usr/local/bin/go2rtc

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src
COPY scripts/install_yamnet.sh scripts/install_yolo.sh /app/scripts/
RUN chmod +x /app/scripts/install_yamnet.sh /app/scripts/install_yolo.sh \
    && /app/scripts/install_yamnet.sh /app/models \
    && /app/scripts/install_yolo.sh /app/models
COPY deploy/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

ENTRYPOINT ["/entrypoint.sh"]

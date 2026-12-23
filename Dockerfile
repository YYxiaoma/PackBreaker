# syntax=docker/dockerfile:1.7

FROM node:22.23.2-bookworm-slim@sha256:83f487e0a63425e5b4d146fb5e5be574bcbe1b7b843d3ebafdd95eaf7767a7e5 AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN corepack enable && corepack pnpm install --frozen-lockfile
COPY frontend/ ./
RUN corepack pnpm build

FROM python:3.11.16-alpine@sha256:cd04730b8511def3fbf14204d66a0c1536f290b8e896ed5a94cd64cb15ac1356 AS python-builder
ENV VIRTUAL_ENV=/opt/venv \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /build
RUN apk add --no-cache --virtual .build-deps build-base \
    && pip install "uv==0.12.11" \
    && uv venv --python /usr/local/bin/python3.11 "$VIRTUAL_ENV"
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY backend ./backend
RUN uv sync --frozen --no-dev --no-editable --no-install-project \
    && apk del .build-deps

# 基础镜像的库清单：收集 ffmpeg/mediainfo 依赖时跳过基础镜像已提供的同版本库。
FROM python:3.11.16-alpine@sha256:cd04730b8511def3fbf14204d66a0c1536f290b8e896ed5a94cd64cb15ac1356 AS media-base
RUN find /lib /usr/lib -type f -exec sha256sum {} + > /base-libs.sha256

# 发种素材提取依赖：构建精简版 ffmpeg（zscale / libplacebo / libdav1d），安装 mediainfo，
# 再把二进制与所需共享库收集到 /media-tools，运行时只复制收集结果（多阶段拷贝）。
FROM python:3.11.16-alpine@sha256:cd04730b8511def3fbf14204d66a0c1536f290b8e896ed5a94cd64cb15ac1356 AS media-tools
ARG FFMPEG_VERSION=7.1.1
ARG FFMPEG_SHA256=733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1
ENV FFMPEG_VERSION=$FFMPEG_VERSION \
    FFMPEG_SHA256=$FFMPEG_SHA256
COPY --from=media-base /base-libs.sha256 /tmp/base-libs.sha256
COPY scripts/docker/build_ffmpeg.sh /tmp/build_ffmpeg.sh
COPY scripts/docker/collect_media_tools.py /tmp/collect_media_tools.py
RUN apk add --no-cache build-base pkgconf curl xz zimg-dev libplacebo-dev dav1d-dev mediainfo \
    && sh /tmp/build_ffmpeg.sh \
    && python /tmp/collect_media_tools.py /media-tools --base-manifest /tmp/base-libs.sha256

FROM python:3.11.16-alpine@sha256:cd04730b8511def3fbf14204d66a0c1536f290b8e896ed5a94cd64cb15ac1356 AS runtime
ARG VERSION=1.5.0
ARG VCS_REF=unknown
ARG BUILD_DATE=unknown
LABEL org.opencontainers.image.title="PackBreaker" \
      org.opencontainers.image.description="PT 自动拆包辅种系统" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$VCS_REF" \
      org.opencontainers.image.created="$BUILD_DATE" \
      org.opencontainers.image.source="https://github.com/YYxiaoma/PackBreaker" \
      org.opencontainers.image.licenses="MIT"

ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PACKBREAKER_HOST=0.0.0.0 \
    PACKBREAKER_PORT=8000 \
    PACKBREAKER_CONFIG_DIR=/config \
    PACKBREAKER_DATA_DIR=/data \
    PACKBREAKER_FRONTEND_DIR=/app/frontend/dist

RUN apk add --no-cache ca-certificates tzdata \
    && addgroup -g 1000 packbreaker \
    && adduser -u 1000 -G packbreaker -h /app -D -s /sbin/nologin packbreaker \
    && mkdir -p /config /data \
    && chown packbreaker:packbreaker /config /data \
    && chmod 0700 /config \
    && chmod 0750 /data

WORKDIR /app
COPY --from=python-builder /opt/venv /opt/venv
COPY --from=media-tools /media-tools /opt/media-tools
RUN for tool in ffmpeg ffprobe mediainfo; do \
      printf '#!/bin/sh\nLD_LIBRARY_PATH=/opt/media-tools/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH} exec /opt/media-tools/bin/%s "$@"\n' "$tool" > "/usr/local/bin/$tool" \
      && chmod 0755 "/usr/local/bin/$tool"; \
    done
COPY --chown=packbreaker:packbreaker backend ./backend
COPY --chown=packbreaker:packbreaker docs ./docs
# 官方内置模板随镜像发布：缺了它启动时会静默跳过安装，模板下拉框为空。
COPY --chown=packbreaker:packbreaker resources ./resources
COPY --from=frontend-builder --chown=packbreaker:packbreaker /build/frontend/dist ./frontend/dist
COPY --chown=packbreaker:packbreaker LICENSE README.md ./

# v1.0.9: PID 1 starts as root only long enough to initialize /config,
# resolve the docker.sock supplementary GID and permanently drop to PUID/PGID
# before importing the application server.
USER root
EXPOSE 8000
VOLUME ["/config"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 CMD ["python", "-m", "backend.app.container_healthcheck"]
CMD ["python", "-m", "backend.app.container_entrypoint"]

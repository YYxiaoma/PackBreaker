"""发种（种子发布）应用服务。

- 同步创建任务并落库；后台 driver 调用 `process_pending()` 推进分析/制种/队列。
- 外部写（上传、加种）只发生在 `_publish_item` / `_default_seed`，并写 journal。
- 源媒体只读；所有本工具产物都落在 `{data_root}/publish/` 下。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import shutil
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx2
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.errors import ApplicationError
from backend.app.application.secrets import SecretStore
from backend.app.domain.downloader import (
    PathMappingRule,
    map_remote_path,
)
from backend.app.domain.errors import DomainViolation, ErrorCode
from backend.app.domain.publish import (
    PublishAiStatus,
    PublishAssetKind,
    PublishItemStatus,
    PublishPrecheckKind,
    PublishPrecheckStatus,
    PublishQueueState,
    PublishReviewDecision,
    PublishSourceDataState,
    PublishSourceKind,
    PublishTaskStatus,
    PublishTaskType,
    PublishTorrentBuildState,
    aggregate_task_status,
    ensure_item_transition,
    is_task_locked,
)
from backend.app.domain.verification import VerificationLevel
from backend.app.infrastructure.adapters.downloaders import (
    DownloaderTorrentExportAdapter,
    QbittorrentAddRequest,
    TransmissionAddRequest,
)
from backend.app.infrastructure.adapters.publish_custom import CustomPublishClient
from backend.app.infrastructure.adapters.publish_nexusphp import (
    NexusPhpPublishClient,
    NexusPhpUploadDraft,
    PublishSiteError,
)
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    AIAgentSetting,
    Downloader,
    PublishAiReview,
    PublishAsset,
    PublishDraft,
    PublishDraftRevision,
    PublishItem,
    PublishJournal,
    PublishPrecheck,
    PublishQueueEntry,
    PublishReviewDecisionRecord,
    PublishSetting,
    PublishSource,
    PublishTask,
    SeedingWatch,
    Site,
    SitePublishSetting,
    new_uuid,
    utc_now,
)
from backend.app.infrastructure.publish_image_host import (
    ImageHostError,
    compose_publish_description,
    default_image_host_settings,
    download_remote_image,
    test_upload,
    upload_image_bytes,
    validate_image_host_config,
)
from backend.app.infrastructure.publish_media import (
    MediaAnalysis,
    MediaAnalysisError,
    MediaToolsMissing,
    analyze_media,
    guess_title,
    probe_capabilities,
    sanitize_mediainfo,
)
from backend.app.infrastructure.publish_precheck import (
    PrecheckOutcome,
    evaluate_dupe,
    evaluate_transfer_text,
    extract_kdescr_text,
    normalize_title,
    parse_size_tolerance,
)
from backend.app.infrastructure.publish_ptgen import (
    MetadataFetchResult,
    compose_description,
    default_metadata_settings,
    fetch_metadata,
    ptgen_summary,
    validate_metadata_config,
)
from backend.app.infrastructure.publish_site_rules import (
    build_dupe_search_plans,
    build_publish_form_fields,
)
from backend.app.infrastructure.publish_sites import (
    PublishSiteSpec,
    list_catalog,
    spec_for_code,
)
from backend.app.infrastructure.torrent_writer import (
    TorrentWriteError,
    build_torrent,
    rewrite_torrent_bytes,
    summarize_torrent,
)

_logger = logging.getLogger("packbreaker.publish")

# 来源站代码 -> 禁止转载的目标站代码（随 80 站规范移植补充；先保证结构就绪）
_SOURCE_FORBIDDEN_TARGETS: dict[str, frozenset[str]] = {}

DEFAULT_PUBLISH_SETTINGS: dict[str, Any] = {
    "screenshots": {
        "default_count": 5,
        "filter_black_frames": True,
        "hdr_tonemap": "auto",
        "concurrency": 2,
        "asset_retention_days": 30,
    },
    "metadata": default_metadata_settings(),
    "image_host": default_image_host_settings(),
    "prechecks": {
        "dupe_enabled": True,
        "dupe_size_tolerance_mb": 1024,
        "transfer_check_enabled": True,
    },
    "ai": {"enabled": False, "model": "", "timeout_seconds": 60},
    "queue": {
        "wave_interval_minutes": 0,
        "max_sites_per_wave": 0,
        "site_concurrency": 1,
        "max_submit_retries": 0,
    },
    "seeding": {
        "auto_seed": True,
        "default_downloader_id": None,
        "verify_mode": "AUTO",
        "retry_intervals_minutes": [30, 60, 180, 360],
    },
    "retention": {"record_days": 180, "journal_days": 90},
}

_AI_TEXT_FIELDS = frozenset(
    {
        "title",
        "subtitle",
        "description",
        "media_info",
        "statement",
        "category",
        "resolution",
        "medium",
        "video_codec",
        "audio_codec",
    }
)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for key, value in base.items():
        if key in override:
            incoming = override[key]
            if isinstance(value, dict) and isinstance(incoming, dict):
                merged[key] = _deep_merge(value, incoming)
            else:
                merged[key] = incoming
        elif isinstance(value, dict):
            merged[key] = _deep_merge(value, {})
        else:
            merged[key] = value
    for key, value in override.items():
        if key not in merged:
            merged[key] = value
    return merged


def _app_error(code: ErrorCode, detail: str, status: int = 400) -> ApplicationError:
    return ApplicationError(code=code.value, status=status, title="发种操作失败", detail=detail)


@dataclass(frozen=True, slots=True)
class SourceInput:
    kind: PublishSourceKind
    site_id: str | None = None
    torrent_id: str | None = None
    infohash: str | None = None
    torrent_bytes: bytes | None = None
    local_path: str | None = None
    name: str | None = None
    format: str = "v1"
    piece_length: int | None = None
    source_tag: str | None = None
    downloader_id: str | None = None


@dataclass(frozen=True, slots=True)
class CreateTaskInput:
    type: PublishTaskType
    target_site_ids: tuple[str, ...]
    sources: tuple[SourceInput, ...]
    title: str | None = None
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SubmitOutcome:
    remote_url: str | None
    remote_torrent_id: str | None


class PublishClient(Protocol):
    async def submit_upload(
        self,
        *,
        title: str,
        subtitle: str,
        description: str,
        category: str,
        resolution: str,
        medium: str,
        torrent_bytes: bytes,
        torrent_filename: str,
    ) -> SubmitOutcome: ...


class PublishSeedError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class AiReviseProposal:
    summary: str
    changes: tuple[dict[str, str], ...]
    warnings: tuple[str, ...] = ()
    provider: str = "openai-compatible"
    model: str = ""


class MediaAnalyzerFn(Protocol):
    def __call__(
        self,
        local_root: Path,
        manifest: Sequence[tuple[str, int]],
        source_name: str,
        out_dir: Path,
        *,
        screenshot_count: int,
    ) -> MediaAnalysis: ...


class PublisherFactoryFn(Protocol):
    def __call__(self, *, base_url: str, cookie: str, timeout: float) -> PublishClient: ...


class AiReviewerFn(Protocol):
    def __call__(self, prompt_payload: dict[str, Any]) -> Awaitable[AiReviseProposal]: ...


class _DefaultNexusClient:
    def __init__(
        self,
        *,
        base_url: str,
        cookie: str,
        timeout: float,
        spec: PublishSiteSpec | None = None,
        form_fields: dict[str, str] | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = NexusPhpPublishClient(
            base_url=base_url,
            cookie=cookie,
            timeout_seconds=timeout,
            transport=transport,
        )
        self._spec = spec
        self._form_fields = form_fields

    async def submit_upload(
        self,
        *,
        title: str,
        subtitle: str,
        description: str,
        category: str,
        resolution: str,
        medium: str,
        torrent_bytes: bytes,
        torrent_filename: str,
    ) -> SubmitOutcome:
        form, _ = await self._client.probe()
        if self._form_fields is not None and self._spec is not None:
            config = self._spec.config
            file_field = (
                config.upload_file_field
                if config is not None and config.upload_file_field
                else None
            )
            result = await self._client.submit_fields(
                form=form,
                fields=self._form_fields,
                torrent_bytes=torrent_bytes,
                torrent_filename=torrent_filename,
                file_field=file_field,
            )
            return SubmitOutcome(result.remote_url, result.remote_torrent_id)
        result = await self._client.submit(
            form=form,
            draft=NexusPhpUploadDraft(
                title=title,
                subtitle=subtitle,
                description=description,
                category=category,
                resolution=resolution,
                medium=medium,
            ),
            torrent_bytes=torrent_bytes,
            torrent_filename=torrent_filename,
        )
        return SubmitOutcome(result.remote_url, result.remote_torrent_id)


@dataclass(slots=True)
class BuildController:
    pause: threading.Event = field(default_factory=threading.Event)
    cancel: threading.Event = field(default_factory=threading.Event)


class _CustomSiteClient:
    def __init__(
        self,
        *,
        base_url: str,
        cookie: str,
        timeout: float,
        spec: PublishSiteSpec,
        form_fields: dict[str, str] | None,
        transport: httpx2.AsyncBaseTransport | None,
    ) -> None:
        self._client = CustomPublishClient(
            platform=spec.platform,
            base_url=base_url,
            cookie=cookie,
            timeout_seconds=timeout,
            config=spec.config.raw if spec.config is not None else None,
            form_fields=form_fields or {},
            transport=transport,
        )

    async def submit_upload(self, **kwargs: Any) -> SubmitOutcome:
        result = await self._client.submit_upload(**kwargs)
        return SubmitOutcome(result.remote_url, result.remote_torrent_id)


class PublishService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        secret_store: SecretStore,
        *,
        data_root: Path,
        downloader_service: Any | None = None,
        media_analyzer: MediaAnalyzerFn | None = None,
        publisher_factory: PublisherFactoryFn | None = None,
        publisher_transport: httpx2.AsyncBaseTransport | None = None,
        ai_reviewer: AiReviewerFn | None = None,
        ai_agent_service: Any | None = None,
        metadata_fetcher: Callable[..., Awaitable[MetadataFetchResult]] | None = None,
        ptgen_transport: httpx2.AsyncBaseTransport | None = None,
        precheck_transport: httpx2.AsyncBaseTransport | None = None,
        image_host_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secret_store = secret_store
        self._data_root = data_root
        self._downloader_service = downloader_service
        self._media_analyzer = media_analyzer
        self._publisher_factory = publisher_factory
        self._publisher_transport = publisher_transport
        self._ai_reviewer = ai_reviewer
        self._ai_agent_service = ai_agent_service
        self._metadata_fetcher = metadata_fetcher
        self._ptgen_transport = ptgen_transport
        self._precheck_transport = precheck_transport
        self._image_host_transport = image_host_transport
        self._progress_seen: dict[str, float] = {}
        self._progress_started: dict[str, float] = {}
        self._build_controllers: dict[str, BuildController] = {}

    # ------------------------------------------------------------------
    # 路径与基础
    # ------------------------------------------------------------------
    @property
    def _publish_root(self) -> Path:
        return self._data_root / "publish"

    def _source_dir(self, task_id: str, source_id: str) -> Path:
        return self._publish_root / task_id / source_id

    def _rel(self, path: Path) -> str:
        try:
            return str(path.resolve().relative_to(self._data_root.resolve()))
        except ValueError:
            return str(path)

    def _resolve_rel(self, value: str | None) -> Path | None:
        if not value:
            return None
        candidate = Path(value)
        return candidate if candidate.is_absolute() else self._data_root / candidate

    @staticmethod
    def _validate_prechecks_config(config: Any) -> None:
        if not isinstance(config, dict):
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "prechecks 配置必须是对象")
        for key in ("dupe_enabled", "transfer_check_enabled"):
            if key in config and not isinstance(config[key], bool):
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, f"prechecks.{key} 必须是布尔值")
        if "dupe_size_tolerance_mb" in config:
            value = config["dupe_size_tolerance_mb"]
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or value < 0
                or value > 102400
            ):
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_INPUT,
                    "prechecks.dupe_size_tolerance_mb 须为 0–102400 之间的数字（MB）",
                )

    def get_settings(self) -> dict[str, Any]:
        with self._session_factory() as session:
            row = session.get(PublishSetting, "default")
            return _deep_merge(
                json.loads(json.dumps(DEFAULT_PUBLISH_SETTINGS)),
                row.data if row is not None else {},
            )

    def update_settings(
        self, data: dict[str, Any], *, expected_version: int | None = None
    ) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "配置必须是对象")
        allowed = set(DEFAULT_PUBLISH_SETTINGS)
        unknown = set(data) - allowed
        if unknown:
            raise _app_error(
                ErrorCode.PUBLISH_INVALID_INPUT,
                f"未知配置分组：{', '.join(sorted(unknown))}",
            )
        if "metadata" in data:
            try:
                validate_metadata_config(data["metadata"])
            except ValueError as exc:
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, str(exc)) from exc
        if "image_host" in data:
            try:
                validate_image_host_config(data["image_host"])
            except ValueError as exc:
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, str(exc)) from exc
        if "prechecks" in data:
            self._validate_prechecks_config(data["prechecks"])
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(PublishSetting, "default")
            if row is None:
                merged = _deep_merge(json.loads(json.dumps(DEFAULT_PUBLISH_SETTINGS)), data)
                row = PublishSetting(id="default", data=merged, version=1, updated_at=now)
                session.add(row)
            else:
                if expected_version is not None and row.version != expected_version:
                    raise _app_error(
                        ErrorCode.PUBLISH_VERSION_CONFLICT,
                        "配置已被其他请求更新，请刷新后重试",
                        409,
                    )
                merged = _deep_merge(row.data, data)
                row.data = merged
                row.version += 1
                row.updated_at = now
            session.commit()
            return _deep_merge(json.loads(json.dumps(DEFAULT_PUBLISH_SETTINGS)), merged)

    # ------------------------------------------------------------------
    # 站点 / 目录 / 能力
    # ------------------------------------------------------------------
    def catalog(self) -> dict[str, Any]:
        builtin = [
            {
                "code": spec.code,
                "display_name": spec.display_name,
                "base_url": spec.base_url,
                "platform": spec.platform,
                "adapter_ready": spec.adapter_ready,
                "info_source_tag": spec.info_source_tag,
            }
            for spec in list_catalog()
        ]
        with self._session_factory() as session:
            sites = list(session.scalars(select(Site).order_by(Site.name)))
            settings = {row.site_id: row for row in session.scalars(select(SitePublishSetting))}
        items: list[dict[str, Any]] = []
        for site in sites:
            spec = self._spec_for_site(site)
            setting = settings.get(site.id)
            items.append(
                {
                    "site_id": site.id,
                    "name": site.name,
                    "base_url": site.base_url,
                    "site_type": site.type,
                    "site_code": spec.code if spec else None,
                    "profile_name": spec.display_name if spec else None,
                    "platform": spec.platform if spec else None,
                    "adapter_ready": spec.adapter_ready if spec else False,
                    "enabled": bool(setting.enabled) if setting else False,
                    "info_source_tag": spec.info_source_tag if spec else None,
                }
            )
        return {"items": items, "catalog": builtin}

    def _spec_for_site(self, site: Site) -> PublishSiteSpec | None:
        return spec_for_code(site.type)

    def set_site_publish(self, site_id: str, *, enabled: bool) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            site = session.get(Site, site_id)
            if site is None:
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "站点不存在", 404)
            spec = self._spec_for_site(site)
            if spec is None:
                raise _app_error(ErrorCode.PUBLISH_SITE_UNSUPPORTED, "该站点类型没有内置发布规范")
            if enabled and not spec.adapter_ready:
                raise _app_error(
                    ErrorCode.PUBLISH_SITE_UNSUPPORTED,
                    f"{spec.display_name} 的发布适配器尚未就绪",
                )
            row = session.get(SitePublishSetting, site_id)
            if row is None:
                row = SitePublishSetting(
                    site_id=site_id,
                    site_code=spec.code,
                    profile_name=spec.display_name,
                    enabled=enabled,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.site_code = spec.code
                row.profile_name = spec.display_name
                row.enabled = enabled
                row.updated_at = now
            session.commit()
            return {
                "site_id": site_id,
                "site_code": spec.code,
                "profile_name": spec.display_name,
                "platform": spec.platform,
                "adapter_ready": spec.adapter_ready,
                "enabled": enabled,
            }

    def capabilities(self) -> dict[str, Any]:
        caps = probe_capabilities()
        settings = self.get_settings()
        ai_configured = False
        try:
            with self._session_factory() as session:
                row = session.scalar(select(AIAgentSetting).limit(1))
                ai_configured = bool(row and row.enabled)
        except Exception:  # pragma: no cover - 诊断接口不因单表问题失败
            ai_configured = False
        return {
            "media": caps.as_dict(),
            "image_host": {
                "provider": settings["image_host"].get("provider", "pixhost"),
                "pixhost_domain": settings["image_host"].get("pixhost_domain", ""),
                "endpoint_configured": bool(settings["image_host"].get("endpoint")),
                "auth_configured": bool(settings["image_host"].get("auth_token")),
            },
            "prechecks": {
                "dupe_enabled": bool(settings["prechecks"].get("dupe_enabled", True)),
                "transfer_check_enabled": bool(
                    settings["prechecks"].get("transfer_check_enabled", True)
                ),
                "dupe_size_tolerance_mb": settings["prechecks"].get("dupe_size_tolerance_mb", 1024),
            },
            "ptgen": ptgen_summary(settings.get("metadata")),
            "ai": {
                "configured": ai_configured,
                "revise_enabled": bool(settings["ai"].get("enabled")),
            },
        }

    # ------------------------------------------------------------------
    # 候选来源
    # ------------------------------------------------------------------
    def source_candidates(
        self, kind: str, *, site_id: str | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        kind_normalized = kind.strip().lower()
        search = (query or "").strip().lower()
        with self._session_factory() as session:
            if kind_normalized == "seeding":
                rows = session.execute(
                    select(SeedingWatch, Downloader)
                    .join(Downloader, Downloader.id == SeedingWatch.downloader_id)
                    .where(SeedingWatch.presence == "ACTIVE")
                    .order_by(SeedingWatch.last_seen_at.desc())
                    .limit(200)
                ).all()
                results: list[dict[str, Any]] = []
                for watch, downloader in rows:
                    if search and search not in watch.torrent_name.lower():
                        continue
                    results.append(
                        {
                            "kind": "SEEDING_TORRENT",
                            "infohash": watch.torrent_hash,
                            "name": watch.torrent_name,
                            "size_bytes": watch.size_bytes,
                            "downloader_id": downloader.id,
                            "downloader_name": downloader.name,
                            "save_path": watch.save_path,
                            "site_id": None,
                            "site_name": None,
                            "published_sites": [],
                            "local_ready": None,
                        }
                    )
                    if len(results) >= 60:
                        break
                return results
            if kind_normalized == "published":
                published_rows = session.execute(
                    select(PublishItem, PublishSource)
                    .join(PublishSource, PublishSource.id == PublishItem.source_id)
                    .where(
                        PublishItem.status.in_(
                            [PublishItemStatus.SUBMITTED.value, PublishItemStatus.SEEDING.value]
                        )
                    )
                    .order_by(PublishItem.submitted_at.desc())
                    .limit(300)
                ).all()
                grouped: dict[str, dict[str, Any]] = {}
                for item, source in published_rows:
                    key = (
                        item.seed_hash
                        or source.working_infohash
                        or source.source_infohash
                        or source.id
                    )
                    entry = grouped.get(key)
                    if entry is None:
                        entry = {
                            "kind": "PUBLISHED_SEED",
                            "infohash": key,
                            "name": source.name,
                            "size_bytes": source.total_size,
                            "downloader_id": item.downloader_id,
                            "seed_path": item.seed_path,
                            "source_site_id": item.target_site_id,
                            "published_sites": [],
                            "local_ready": bool(item.seed_path),
                        }
                        grouped[key] = entry
                    entry["published_sites"].append(item.target_site_id)
                    if len(grouped) >= 60:
                        break
                values = list(grouped.values())
                if search:
                    values = [item for item in values if search in str(item["name"]).lower()]
                return values
            return []

    # ------------------------------------------------------------------
    # 建任务
    # ------------------------------------------------------------------
    def create_task(self, payload: CreateTaskInput) -> str:
        if not payload.target_site_ids:
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "至少选择一个目标站点")
        if not payload.sources:
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "至少提供一个来源")
        if len(set(payload.target_site_ids)) != len(payload.target_site_ids):
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "目标站点不能重复")
        self._validate_task_shape(payload)
        if payload.type is PublishTaskType.MULTI_SEED_ONE_SITE:
            target_id = payload.target_site_ids[0]
            with self._session_factory() as filter_session:
                kept_sources = [
                    source
                    for source in payload.sources
                    if not self._already_published_to_site(
                        filter_session, source.infohash or "", target_id
                    )
                ]
            if not kept_sources:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_INPUT, "所选种子均已发布到目标站，无需重复创建"
                )
            if len(kept_sources) != len(payload.sources):
                payload = replace(
                    payload,
                    sources=tuple(kept_sources),
                    title=payload.title or f"{len(kept_sources)} 个来源种子",
                )
        now = utc_now()
        task_id = new_uuid()
        source_ids = [new_uuid() for _ in payload.sources]
        title = payload.title or self._task_title(payload)
        with self._session_factory() as session:
            begin_immediate_write(session)
            sites: dict[str, Site] = {}
            for site_id in payload.target_site_ids:
                site = session.get(Site, site_id)
                if site is None:
                    raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "目标站点不存在")
                setting = session.get(SitePublishSetting, site_id)
                spec = self._spec_for_site(site)
                if spec is None or not spec.adapter_ready:
                    raise _app_error(
                        ErrorCode.PUBLISH_SITE_UNSUPPORTED,
                        f"{site.name} 的发布适配器尚未就绪",
                    )
                if setting is None or not setting.enabled:
                    raise _app_error(
                        ErrorCode.PUBLISH_INVALID_INPUT,
                        f"站点「{site.name}」尚未启用发种",
                    )
                sites[site_id] = site
            task = PublishTask(
                id=task_id,
                type=payload.type.value,
                title=title,
                status=PublishTaskStatus.ANALYZING.value,
                options=dict(payload.options),
                created_at=now,
                updated_at=now,
            )
            session.add(task)
            session.flush()
            for index, (source_input, source_id) in enumerate(
                zip(payload.sources, source_ids, strict=True), start=1
            ):
                source_dir = self._source_dir(task_id, source_id)
                source_dir.mkdir(parents=True, exist_ok=True)
                artifact_rel: str | None = None
                if source_input.torrent_bytes is not None:
                    artifact_path = source_dir / "source.torrent"
                    artifact_path.write_bytes(source_input.torrent_bytes)
                    artifact_rel = self._rel(artifact_path)
                source_name = (source_input.name or "").strip()
                infohash = source_input.infohash
                if source_input.torrent_bytes is not None and not infohash:
                    try:
                        summary = summarize_torrent(source_input.torrent_bytes)
                        infohash = summary.infohash_v1 or summary.infohash_v2
                        source_name = source_name or summary.name
                    except TorrentWriteError:
                        artifact_rel = None
                local_root: str | None = None
                local_evidence: dict[str, Any] = {}
                build_state = PublishTorrentBuildState.NOT_REQUIRED.value
                options: dict[str, Any] = {}
                total_size = 0
                file_manifest: list[dict[str, Any]] = []
                source_site_id = source_input.site_id
                source_torrent_id = source_input.torrent_id
                if source_input.kind is PublishSourceKind.LOCAL_MEDIA:
                    raw_path = (source_input.local_path or "").strip()
                    if not raw_path:
                        raise _app_error(
                            ErrorCode.PUBLISH_INVALID_INPUT, "自制发种必须提供本地影片路径"
                        )
                    local_root = raw_path
                    source_name = source_name or Path(raw_path).name or "local media"
                    build_state = PublishTorrentBuildState.QUEUED.value
                    options = {
                        "format": (source_input.format or "v1").lower(),
                        "piece_length": source_input.piece_length,
                        "source_tag": source_input.source_tag,
                    }
                elif source_input.kind is PublishSourceKind.PUBLISHED_SEED:
                    previous = self._find_published_item(session, infohash or "")
                    if previous is not None:
                        prior_item, prior_source = previous
                        source_site_id = prior_item.target_site_id
                        local_root = prior_source.local_root
                        local_evidence = {"from_publish_item": prior_item.id}
                        options["reuse_from_source_id"] = prior_source.id
                        options["previous_publish_item_id"] = prior_item.id
                        total_size = prior_source.total_size
                        file_manifest = list(prior_source.file_manifest or [])
                        prior_torrent = self._resolve_rel(prior_item.published_torrent_path)
                        if prior_torrent is not None and prior_torrent.is_file():
                            artifact_path = source_dir / "source.torrent"
                            artifact_path.write_bytes(prior_torrent.read_bytes())
                            artifact_rel = self._rel(artifact_path)
                            options["previous_infohash"] = (
                                prior_item.seed_hash
                                or prior_source.working_infohash
                                or prior_source.source_infohash
                            )
                        source_name = source_name or prior_source.name
                options["downloader_id"] = source_input.downloader_id
                source = PublishSource(
                    id=source_id,
                    task_id=task_id,
                    ordinal=index,
                    source_kind=source_input.kind.value,
                    source_site_id=source_site_id,
                    source_torrent_id=source_torrent_id,
                    source_infohash=infohash,
                    name=source_name[:1000],
                    total_size=total_size,
                    file_manifest=file_manifest,
                    local_root=local_root,
                    local_evidence=local_evidence,
                    data_state=PublishSourceDataState.PENDING.value,
                    source_flags={},
                    site_params=options,
                    torrent_artifact_path=artifact_rel,
                    working_infohash=infohash,
                    torrent_build_state=build_state,
                    torrent_build_progress={},
                    created_at=now,
                    updated_at=now,
                )
                session.add(source)
                session.flush()
                for target_id in payload.target_site_ids:
                    item = PublishItem(
                        id=new_uuid(),
                        task_id=task_id,
                        source_id=source_id,
                        target_site_id=target_id,
                        target_site_code=sites[target_id].type,
                        status=PublishItemStatus.ANALYZING.value,
                        idempotency_key=new_uuid(),
                        version=1,
                        source_revision=0,
                        override_fields={},
                        derived_snapshot={},
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(item)
            session.commit()
        return task_id

    def _validate_task_shape(self, payload: CreateTaskInput) -> None:
        kinds = [source.kind for source in payload.sources]
        if payload.type is PublishTaskType.ONE_SEED_MULTI_SITE:
            if len(payload.sources) != 1 or kinds[0] is PublishSourceKind.LOCAL_MEDIA:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_INPUT, "一种多站需要且只需要 1 个已有种子来源"
                )
        elif payload.type is PublishTaskType.LOCAL_MEDIA_MULTI_SITE:
            if len(payload.sources) != 1 or kinds[0] is not PublishSourceKind.LOCAL_MEDIA:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_INPUT,
                    "自制发种需要 1 个本地影片来源（请用 LOCAL_MEDIA）",
                )
        elif payload.type is PublishTaskType.MULTI_SEED_ONE_SITE:
            if len(payload.target_site_ids) != 1:
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "一站多种只能指定 1 个目标站点")
            if any(kind is PublishSourceKind.LOCAL_MEDIA for kind in kinds):
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "一站多种的来源不能是本地影片")

    @staticmethod
    def _task_title(payload: CreateTaskInput) -> str:
        first = payload.sources[0]
        if payload.type is PublishTaskType.LOCAL_MEDIA_MULTI_SITE:
            return guess_title(first.name or Path(first.local_path or "本地影片").name)[:300]
        if payload.type is PublishTaskType.MULTI_SEED_ONE_SITE:
            return f"{len(payload.sources)} 个来源种子"
        return (first.name or guess_title(first.infohash or "未命名种子"))[:300]

    @staticmethod
    def _find_published_item(
        session: Session, infohash: str
    ) -> tuple[PublishItem, PublishSource] | None:
        if not infohash:
            return None
        row = session.execute(
            select(PublishItem, PublishSource)
            .join(PublishSource, PublishSource.id == PublishItem.source_id)
            .where(
                PublishItem.status.in_(
                    [PublishItemStatus.SUBMITTED.value, PublishItemStatus.SEEDING.value]
                )
            )
            .where(
                (PublishItem.seed_hash == infohash)
                | (PublishSource.source_infohash == infohash)
                | (PublishSource.working_infohash == infohash)
            )
            .order_by(PublishItem.submitted_at.desc())
            .limit(1)
        ).first()
        if row is None:
            return None
        return row[0], row[1]

    @staticmethod
    def _already_published_to_site(session: Session, infohash: str, target_site_id: str) -> bool:
        if not infohash:
            return False
        row = session.execute(
            select(PublishItem.id)
            .join(PublishSource, PublishSource.id == PublishItem.source_id)
            .where(
                PublishItem.target_site_id == target_site_id,
                PublishItem.status.in_(
                    [PublishItemStatus.SUBMITTED.value, PublishItemStatus.SEEDING.value]
                ),
            )
            .where(
                (PublishItem.seed_hash == infohash)
                | (PublishSource.source_infohash == infohash)
                | (PublishSource.working_infohash == infohash)
            )
            .limit(1)
        ).first()
        return row is not None

    def _reuse_published_source(
        self, prior_source_id: str, new_source_id: str
    ) -> tuple[dict[str, Any], list[PublishAsset]] | None:
        """从已发布来源复用草稿与素材，供一站多种避免重复媒体分析。"""
        with self._session_factory() as session:
            prior_source = session.get(PublishSource, prior_source_id)
            prior_draft = session.get(PublishDraft, prior_source_id)
            if prior_source is None or prior_draft is None:
                return None
            prior_assets = list(
                session.scalars(
                    select(PublishAsset)
                    .where(PublishAsset.source_id == prior_source_id)
                    .order_by(PublishAsset.kind, PublishAsset.ordinal)
                )
            )
            if not prior_assets:
                return None
            fields = dict(prior_draft.fields)
            id_map: dict[str, str] = {}
            screenshot_ids: list[str] = []
            assets: list[PublishAsset] = []
            now = utc_now()
            for asset in prior_assets:
                new_id = new_uuid()
                id_map[asset.id] = new_id
                if asset.kind == PublishAssetKind.SCREENSHOT.value:
                    screenshot_ids.append(new_id)
                assets.append(
                    PublishAsset(
                        id=new_id,
                        source_id=new_source_id,
                        item_id=None,
                        kind=asset.kind,
                        ordinal=asset.ordinal,
                        file_path=asset.file_path,
                        width=asset.width,
                        height=asset.height,
                        bytes=asset.bytes,
                        sha256=asset.sha256,
                        selected=asset.selected,
                        origin="REUSED",
                        upload_url=asset.upload_url,
                        upload_provider=asset.upload_provider,
                        status=asset.status,
                        warning=asset.warning,
                        created_at=now,
                    )
                )
            previous_selected = fields.get("selected_screenshot_ids")
            if isinstance(previous_selected, list):
                fields["selected_screenshot_ids"] = [
                    id_map[str(old_id)] for old_id in previous_selected if str(old_id) in id_map
                ]
            if not fields.get("selected_screenshot_ids"):
                fields["selected_screenshot_ids"] = screenshot_ids
            return fields, assets

    # ------------------------------------------------------------------
    # 任务查询 / 视图
    # ------------------------------------------------------------------
    def list_tasks(
        self,
        *,
        task_type: str | None = None,
        status: str | None = None,
        query: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        page = max(1, page)
        page_size = min(max(1, page_size), 100)
        with self._session_factory() as session:
            statement = select(PublishTask).order_by(PublishTask.created_at.desc())
            if task_type:
                statement = statement.where(PublishTask.type == task_type)
            if status:
                statement = statement.where(PublishTask.status == status)
            tasks = list(session.scalars(statement))
            items: list[dict[str, Any]] = []
            search = (query or "").strip().lower()
            for task in tasks:
                view = self._task_view(session, task, include_children=False)
                if search:
                    haystack = " ".join(
                        [
                            str(view["title"]),
                            str(view["type"]),
                            " ".join(str(x) for x in view["target_sites"]),
                        ]
                    ).lower()
                    if search not in haystack:
                        continue
                items.append(view)
            total = len(items)
            start = (page - 1) * page_size
            page_items = items[start : start + page_size]
        return {"items": page_items, "total": total, "page": page, "page_size": page_size}

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self._session_factory() as session:
            task = session.get(PublishTask, task_id)
            if task is None:
                raise _app_error(ErrorCode.PUBLISH_TASK_NOT_FOUND, "发种任务不存在", 404)
            return self._task_view(session, task, include_children=True)

    def get_source_detail(self, source_id: str) -> dict[str, Any]:
        with self._session_factory() as session:
            source = session.get(PublishSource, source_id)
            if source is None:
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源不存在", 404)
            task = session.get(PublishTask, source.task_id)
            draft = session.get(PublishDraft, source_id)
            assets = list(
                session.scalars(
                    select(PublishAsset)
                    .where(PublishAsset.source_id == source_id)
                    .order_by(PublishAsset.kind, PublishAsset.ordinal)
                )
            )
            ai_reviews = list(
                session.scalars(
                    select(PublishAiReview)
                    .where(PublishAiReview.source_id == source_id)
                    .order_by(PublishAiReview.created_at.desc())
                    .limit(10)
                )
            )
            items = list(
                session.scalars(
                    select(PublishItem)
                    .where(PublishItem.source_id == source_id)
                    .order_by(PublishItem.created_at)
                )
            )
            return {
                "source": self._source_view(session, source),
                "task": {
                    "id": task.id,
                    "type": task.type,
                    "title": task.title,
                    "status": task.status,
                    "locked": self._task_locked(session, task.id),
                }
                if task
                else None,
                "draft": self._draft_view(source, draft, assets),
                "ai_reviews": [
                    {
                        "id": review.id,
                        "status": review.status,
                        "summary": review.summary,
                        "changes": review.changes,
                        "warnings": review.warnings,
                        "model": review.model,
                        "draft_revision": review.draft_revision,
                        "created_at": review.created_at.isoformat(),
                    }
                    for review in ai_reviews
                ],
                "items": [self._item_view(session, item) for item in items],
            }

    def _task_locked(self, session: Session, task_id: str) -> bool:
        statuses = list(
            session.scalars(select(PublishItem.status).where(PublishItem.task_id == task_id))
        )
        return is_task_locked(statuses)

    def _task_view(
        self, session: Session, task: PublishTask, *, include_children: bool
    ) -> dict[str, Any]:
        sources = list(
            session.scalars(
                select(PublishSource)
                .where(PublishSource.task_id == task.id)
                .order_by(PublishSource.ordinal)
            )
        )
        items = list(
            session.scalars(
                select(PublishItem)
                .where(PublishItem.task_id == task.id)
                .order_by(PublishItem.created_at)
            )
        )
        status_counts: dict[str, int] = {}
        for item in items:
            status_counts[item.status] = status_counts.get(item.status, 0) + 1
        aggregate = (
            aggregate_task_status([item.status for item in items])
            if items
            else PublishTaskStatus(task.status)
        )
        locked = is_task_locked([item.status for item in items])
        entry_map: dict[str, PublishQueueEntry] = {}
        for entry in session.scalars(
            select(PublishQueueEntry)
            .where(PublishQueueEntry.task_id == task.id)
            .order_by(PublishQueueEntry.created_at.desc())
        ):
            entry_map.setdefault(entry.item_id, entry)
        site_names: dict[str, str] = {}
        for item in items:
            if item.target_site_id not in site_names:
                site = session.get(Site, item.target_site_id)
                site_names[item.target_site_id] = site.name if site else item.target_site_code
        published = sum(
            1
            for item in items
            if item.status in {PublishItemStatus.SUBMITTED.value, PublishItemStatus.SEEDING.value}
        )
        failed = sum(
            1
            for item in items
            if item.status
            in {
                PublishItemStatus.FAILED.value,
                PublishItemStatus.NEEDS_MANUAL.value,
                PublishItemStatus.REJECTED.value,
            }
        )
        view: dict[str, Any] = {
            "id": task.id,
            "type": task.type,
            "title": task.title,
            "status": aggregate.value,
            "raw_status": task.status,
            "locked": locked,
            "source_count": len(sources),
            "target_sites": [
                site_names.get(item.target_site_id, item.target_site_code) for item in items
            ][:1]
            + (
                [f"+{len(items) - 1}"]
                if len(items) > 1 and task.type == PublishTaskType.ONE_SEED_MULTI_SITE
                else []
            ),
            "target_site_ids": list(dict.fromkeys(item.target_site_id for item in items)),
            "published": published,
            "failed": failed,
            "total_items": len(items),
            "status_counts": status_counts,
            "created_at": task.created_at.isoformat(),
            "updated_at": task.updated_at.isoformat(),
            "sources": [
                {
                    "id": source.id,
                    "name": source.name,
                    "source_kind": source.source_kind,
                    "data_state": source.data_state,
                    "error_code": source.error_code,
                    "error_detail": source.error_detail,
                    "torrent_build_state": source.torrent_build_state,
                    "torrent_build_progress": source.torrent_build_progress,
                    "local_ready": source.data_state == PublishSourceDataState.READY.value,
                }
                for source in sources
            ],
            "items": [
                {
                    "id": item.id,
                    "source_id": item.source_id,
                    "target_site_id": item.target_site_id,
                    "target_site_name": site_names.get(item.target_site_id, item.target_site_code),
                    "status": item.status,
                    "reason_code": item.reason_code,
                    "error_message": item.error_message,
                    "remote_url": item.remote_url,
                    "seed_hash": item.seed_hash,
                    "queue_state": entry_map[item.id].state if item.id in entry_map else None,
                    "attempts": entry_map[item.id].attempts if item.id in entry_map else 0,
                }
                for item in items
            ],
        }
        if not include_children:
            view.pop("items", None)
        if task.created_at.tzinfo is None:
            view["created_at"] = task.created_at.replace(tzinfo=UTC).isoformat()
        return view

    def _source_view(self, session: Session, source: PublishSource) -> dict[str, Any]:
        task = session.get(PublishTask, source.task_id)
        return {
            "id": source.id,
            "task_id": source.task_id,
            "task_type": task.type if task else None,
            "ordinal": source.ordinal,
            "source_kind": source.source_kind,
            "source_site_id": source.source_site_id,
            "source_torrent_id": source.source_torrent_id,
            "source_infohash": source.source_infohash,
            "working_infohash": source.working_infohash,
            "name": source.name,
            "total_size": source.total_size,
            "data_state": source.data_state,
            "error_code": source.error_code,
            "error_detail": source.error_detail,
            "local_root": source.local_root,
            "local_evidence": source.local_evidence,
            "torrent_build_state": source.torrent_build_state,
            "torrent_build_progress": source.torrent_build_progress,
            "site_params": source.site_params,
        }

    def _draft_view(
        self,
        source: PublishSource,
        draft: PublishDraft | None,
        assets: Sequence[PublishAsset],
    ) -> dict[str, Any]:
        fields = dict(draft.fields) if draft else {}
        screenshot_assets = [
            {
                "id": asset.id,
                "ordinal": asset.ordinal,
                "file_path": asset.file_path,
                "bytes": asset.bytes,
                "width": asset.width,
                "height": asset.height,
                "selected": asset.selected,
                "warning": asset.warning,
                "url": f"/api/v1/publish/sources/{source.id}/assets/{asset.id}",
            }
            for asset in assets
            if asset.kind == PublishAssetKind.SCREENSHOT.value
        ]
        selected_ids = fields.get("selected_screenshot_ids")
        if not isinstance(selected_ids, list) or not selected_ids:
            fields["selected_screenshot_ids"] = [
                item["id"] for item in screenshot_assets if item["selected"]
            ]
        return {
            "source_id": source.id,
            "revision": draft.revision if draft else 0,
            "fields": fields,
            "ai_changes": dict(draft.ai_changes) if draft else {},
            "screenshots": screenshot_assets,
            "updated_at": draft.updated_at.isoformat() if draft else None,
        }

    def _item_view(self, session: Session, item: PublishItem) -> dict[str, Any]:
        site = session.get(Site, item.target_site_id)
        prechecks = list(
            session.scalars(
                select(PublishPrecheck)
                .where(PublishPrecheck.item_id == item.id)
                .order_by(PublishPrecheck.kind)
            )
        )
        entries = list(
            session.scalars(
                select(PublishQueueEntry)
                .where(PublishQueueEntry.item_id == item.id)
                .order_by(PublishQueueEntry.created_at.desc())
            )
        )
        return {
            "id": item.id,
            "task_id": item.task_id,
            "source_id": item.source_id,
            "target_site_id": item.target_site_id,
            "target_site_name": site.name if site else item.target_site_code,
            "target_site_code": item.target_site_code,
            "status": item.status,
            "reason_code": item.reason_code,
            "error_message": item.error_message,
            "source_revision": item.source_revision,
            "override_fields": item.override_fields,
            "derived_snapshot": item.derived_snapshot,
            "remote_url": item.remote_url,
            "remote_torrent_id": item.remote_torrent_id,
            "downloader_id": item.downloader_id,
            "seed_hash": item.seed_hash,
            "seed_path": item.seed_path,
            "submitted_at": item.submitted_at.isoformat() if item.submitted_at else None,
            "seeded_at": item.seeded_at.isoformat() if item.seeded_at else None,
            "prechecks": [
                {
                    "id": precheck.id,
                    "kind": precheck.kind,
                    "status": precheck.status,
                    "code": precheck.code,
                    "message": precheck.message,
                    "evidence": precheck.evidence,
                }
                for precheck in prechecks
            ],
            "queue_state": entries[0].state if entries else None,
            "attempts": entries[0].attempts if entries else 0,
        }

    # ------------------------------------------------------------------
    # 后台处理：分析 / 制种
    # ------------------------------------------------------------------
    async def process_pending(self, *, limit: int = 5) -> int:
        processed = 0
        with self._session_factory() as session:
            pending_source_ids = list(
                session.scalars(
                    select(PublishSource.id)
                    .where(
                        PublishSource.data_state.in_(
                            [
                                PublishSourceDataState.PENDING.value,
                                PublishSourceDataState.ANALYZING.value,
                            ]
                        )
                    )
                    .order_by(PublishSource.created_at)
                    .limit(limit)
                )
            )
        for source_id in pending_source_ids:
            try:
                await self._process_source(source_id)
            except Exception:  # pragma: no cover - 单个来源异常不拖垮驱动
                _logger.exception("处理发种来源失败 source_id=%s", source_id)
                self._fail_source(source_id, ErrorCode.PUBLISH_INVALID_INPUT.value, "来源处理失败")
            processed += 1
        processed += await self._process_queue(limit=limit)
        return processed

    def _fail_source(self, source_id: str, code: str, detail: str) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                return
            source.data_state = PublishSourceDataState.FAILED.value
            source.error_code = code
            source.error_detail = detail[:900]
            source.updated_at = now
            if source.torrent_build_state in {
                PublishTorrentBuildState.QUEUED.value,
                PublishTorrentBuildState.BUILDING.value,
            }:
                source.torrent_build_state = PublishTorrentBuildState.FAILED.value
            items = list(
                session.scalars(select(PublishItem).where(PublishItem.source_id == source_id))
            )
            for item in items:
                item.status = PublishItemStatus.NEEDS_FIX.value
                item.reason_code = code
                item.error_message = detail[:900]
                item.updated_at = now
            session.commit()

    async def _process_source(self, source_id: str) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None or source.data_state not in {
                PublishSourceDataState.PENDING.value,
                PublishSourceDataState.ANALYZING.value,
            }:
                session.rollback()
                return
            source.data_state = PublishSourceDataState.ANALYZING.value
            source.updated_at = now
            items = list(
                session.scalars(select(PublishItem).where(PublishItem.source_id == source_id))
            )
            for item in items:
                item.status = PublishItemStatus.ANALYZING.value
                item.updated_at = now
            task = session.get(PublishTask, source.task_id)
            kind = PublishSourceKind(source.source_kind)
            params = dict(source.site_params)
            snapshot = {
                "kind": kind.value,
                "task_id": source.task_id,
                "source_id": source.id,
                "source_infohash": source.source_infohash,
                "name": source.name,
                "local_root": source.local_root,
                "local_evidence": dict(source.local_evidence),
                "artifact_path": source.torrent_artifact_path,
                "params": params,
                "source_site_id": source.source_site_id,
                "task_type": task.type if task else "",
            }
            session.commit()
        settings = self.get_settings()
        try:
            (
                manifest,
                local_root,
                source_bytes,
                working_infohash,
                source_name,
            ) = await self._resolve_source(snapshot, settings)
        except _PublishStepError as exc:
            self._fail_source(source_id, exc.code, exc.detail)
            return
        except Exception as exc:  # pragma: no cover
            self._fail_source(source_id, ErrorCode.PUBLISH_INVALID_INPUT.value, str(exc)[:300])
            return

        source_params = dict(cast(dict[str, Any], snapshot.get("params") or {}))
        reuse_source_id = source_params.get("reuse_from_source_id")
        reused = (
            self._reuse_published_source(str(reuse_source_id), source_id)
            if isinstance(reuse_source_id, str) and reuse_source_id
            else None
        )
        if reused is not None:
            fields, assets = reused
            draft_origin = "REUSE"
        else:
            out_dir = self._source_dir(str(snapshot["task_id"]), source_id) / "screenshots"
            out_dir.mkdir(parents=True, exist_ok=True)
            screenshot_count = int(settings["screenshots"].get("default_count", 5) or 5)
            screenshot_count = max(1, min(screenshot_count, 10))
            try:
                analyzer = self._media_analyzer or analyze_media
                analysis = analyzer(
                    local_root,
                    manifest,
                    source_name,
                    out_dir,
                    screenshot_count=screenshot_count,
                )
            except MediaToolsMissing as exc:
                self._fail_source(source_id, ErrorCode.PUBLISH_MEDIA_TOOLS_MISSING.value, str(exc))
                return
            except MediaAnalysisError as exc:
                self._fail_source(
                    source_id, ErrorCode.PUBLISH_MEDIA_ANALYSIS_FAILED.value, str(exc)
                )
                return
            except Exception as exc:  # pragma: no cover
                self._fail_source(
                    source_id, ErrorCode.PUBLISH_MEDIA_ANALYSIS_FAILED.value, str(exc)[:300]
                )
                return
            try:
                fields, assets = self._build_initial_draft(
                    snapshot, analysis, source_bytes, working_infohash, settings
                )
            except Exception as exc:  # pragma: no cover
                self._fail_source(source_id, ErrorCode.PUBLISH_INVALID_INPUT.value, str(exc)[:300])
                return
            try:
                await self._apply_metadata(
                    fields,
                    settings,
                    title=str(fields.get("title") or analysis.title or ""),
                    source_name=str(snapshot.get("name") or source_name or ""),
                )
            except Exception as exc:  # pragma: no cover - 元数据失败不阻塞草稿落库
                _logger.warning(
                    "发种元数据获取失败，已保留基础草稿 source_id=%s err=%s", source_id, exc
                )
            draft_origin = "INIT"

        # 写入来源定位结果、草稿与资产，然后执行 AI 修正与预检
        draft_revision = 1
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                return
            source.data_state = PublishSourceDataState.READY.value
            source.local_root = str(local_root)
            source.local_evidence = dict(cast(dict[str, Any], snapshot.get("local_evidence") or {}))
            source.file_manifest = [{"path": path, "length": size} for path, size in manifest]
            source.total_size = sum(size for _, size in manifest)
            source.working_infohash = working_infohash or source.working_infohash
            source.error_code = None
            source.error_detail = None
            source.torrent_build_state = PublishTorrentBuildState.READY.value
            source.torrent_artifact_path = self._rel(
                self._source_dir(source.task_id, source_id) / "source.torrent"
            )
            source.torrent_build_checkpoint_path = self._rel(
                self._source_dir(source.task_id, source_id) / "build-checkpoint.json"
            )
            source.name = (source.name or source_name)[:1000]
            source.updated_at = utc_now()
            existing = session.get(PublishDraft, source_id)
            if existing is None:
                existing = PublishDraft(
                    source_id=source_id,
                    revision=draft_revision,
                    fields=fields,
                    ai_changes={},
                    updated_at=utc_now(),
                    created_at=utc_now(),
                )
                session.add(existing)
                session.add(
                    PublishDraftRevision(
                        id=new_uuid(),
                        source_id=source_id,
                        revision=draft_revision,
                        fields=fields,
                        ai_changes={},
                        origin=draft_origin,
                        created_at=utc_now(),
                    )
                )
            for asset in assets:
                asset.source_id = source_id
                session.add(asset)
            session.commit()

        # AI 自动修正（可选）
        ai_result = await self._maybe_ai_revise(source_id, settings)
        if ai_result is not None:
            draft_revision, fields = ai_result
        await self._run_prechecks(source_id)

    def _update_progress(self, source_id: str, done: int, total: int) -> None:
        now_ts = time.monotonic()
        last = self._progress_seen.get(source_id, 0.0)
        if done < total and now_ts - last < 1.0:
            return
        self._progress_seen[source_id] = now_ts
        started = self._progress_started.setdefault(source_id, now_ts)
        elapsed = max(now_ts - started, 0.001)
        rate = done / elapsed if done > 0 else 0.0
        eta_seconds = int((total - done) / rate) if rate > 0 and total > done else 0
        percent = int(done * 100 / total) if total > 0 else 100
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                return
            source.torrent_build_progress = {
                "bytes_done": done,
                "total": total,
                "percent": percent,
                "eta_seconds": eta_seconds,
                "updated_at": utc_now().isoformat(),
            }
            source.torrent_build_state = PublishTorrentBuildState.BUILDING.value
            session.commit()
        if done >= total:
            self._progress_started.pop(source_id, None)

    async def _resolve_source(
        self, snapshot: dict[str, Any], settings: dict[str, Any]
    ) -> tuple[list[tuple[str, int]], Path, bytes | None, str | None, str]:
        kind = PublishSourceKind(str(snapshot["kind"]))
        source_id = str(snapshot["source_id"])
        task_id = str(snapshot["task_id"])
        source_dir = self._source_dir(task_id, source_id)
        source_dir.mkdir(parents=True, exist_ok=True)
        artifact_path = source_dir / "source.torrent"
        params = cast(dict[str, Any], snapshot["params"])
        if kind is PublishSourceKind.LOCAL_MEDIA:
            raw_root = Path(str(snapshot.get("local_root") or ""))
            if not raw_root.is_absolute() or not raw_root.exists():
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_PATH_NOT_FOUND, "本地影片目录不存在或不可访问"
                )
            if raw_root.is_file():
                root = raw_root.parent
                relatives = [raw_root.name]
                name = raw_root.name
            else:
                root = raw_root.resolve()
                relatives = sorted(
                    str(path.relative_to(root)).replace("\\", "/")
                    for path in root.rglob("*")
                    if path.is_file()
                    and path.suffix.lower() != ".torrent"
                    and not any(part.startswith(".") for part in path.relative_to(root).parts)
                )
                name = root.name
            if not relatives:
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_FILES_MISMATCH, "目录内没有可制种的文件"
                )
            fmt = str(params.get("format") or "v1").lower()
            piece_length_raw = params.get("piece_length")
            piece_length = (
                int(piece_length_raw)
                if isinstance(piece_length_raw, int) and piece_length_raw > 0
                else None
            )
            already_ready = artifact_path.is_file()
            manifest_from_torrent: list[tuple[str, int]] | None = None
            infohash_hint = snapshot.get("source_infohash")
            if already_ready:
                try:
                    summary = summarize_torrent(artifact_path.read_bytes())
                    if (
                        not infohash_hint
                        or summary.infohash_v1 == infohash_hint
                        or summary.infohash_v2 == infohash_hint
                    ):
                        manifest_from_torrent = [(path, length) for path, length in summary.files]
                except TorrentWriteError:
                    manifest_from_torrent = None
            if manifest_from_torrent is not None:
                manifest = manifest_from_torrent
                torrent_bytes = artifact_path.read_bytes()
                summary = summarize_torrent(torrent_bytes)
                working = summary.infohash_v1 or summary.infohash_v2
            else:
                controller = self._build_controllers.setdefault(source_id, BuildController())
                if controller.cancel.is_set():
                    raise _PublishStepError(ErrorCode.PUBLISH_TORRENT_BUILD_CANCELED, "制种已取消")
                checkpoint_path = source_dir / "build-checkpoint.json"
                checkpoint: dict[str, Any] | None = None
                if checkpoint_path.is_file():
                    try:
                        loaded = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            checkpoint = loaded
                    except (OSError, ValueError):
                        checkpoint = None

                def save_checkpoint(state: dict[str, Any]) -> None:
                    temp_path = checkpoint_path.with_suffix(".json.tmp")
                    temp_path.write_text(
                        json.dumps(state, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    temp_path.replace(checkpoint_path)

                def progress(done: int, total: int) -> None:
                    if controller.cancel.is_set():
                        raise _PublishStepError(
                            ErrorCode.PUBLISH_TORRENT_BUILD_CANCELED, "制种已取消"
                        )
                    if controller.pause.is_set():
                        with self._session_factory() as pause_session:
                            begin_immediate_write(pause_session)
                            paused_source = pause_session.get(PublishSource, source_id)
                            if paused_source is not None:
                                paused_source.torrent_build_state = (
                                    PublishTorrentBuildState.PAUSED.value
                                )
                                paused_source.updated_at = utc_now()
                                pause_session.commit()
                        controller.pause.wait()
                        if controller.cancel.is_set():
                            raise _PublishStepError(
                                ErrorCode.PUBLISH_TORRENT_BUILD_CANCELED, "制种已取消"
                            )
                    self._update_progress(source_id, done, total)

                try:
                    result = await asyncio.to_thread(
                        build_torrent,
                        root,
                        relatives,
                        fmt=fmt,
                        source=params.get("source_tag")
                        if isinstance(params.get("source_tag"), str)
                        else None,
                        piece_length=piece_length,
                        progress=progress,
                        checkpoint=checkpoint,
                        checkpoint_callback=save_checkpoint,
                    )
                except _PublishStepError:
                    raise
                except (TorrentWriteError, OSError) as exc:
                    raise _PublishStepError(
                        ErrorCode.PUBLISH_MEDIA_ANALYSIS_FAILED, f"制种失败：{exc}"
                    ) from exc
                finally:
                    self._build_controllers.pop(source_id, None)
                checkpoint_path.unlink(missing_ok=True)
                artifact_path.write_bytes(result.torrent_bytes)
                torrent_bytes = result.torrent_bytes
                manifest = [
                    (path, length) for path, length in summarize_torrent(torrent_bytes).files
                ]
                working = result.infohash_v1 or result.infohash_v2
            self._update_progress(source_id, 1, 1)
            return manifest, root, torrent_bytes, working, name

        # 已有种子来源：优先使用随来源提供的种子字节；否则向下载器导出
        if not artifact_path.is_file():
            exported: bytes | None = None
            export_downloader_id = (
                params.get("downloader_id")
                if isinstance(params.get("downloader_id"), str)
                else None
            )
            if export_downloader_id is None:
                with self._session_factory() as export_session:
                    watch = export_session.scalar(
                        select(SeedingWatch)
                        .where(
                            SeedingWatch.torrent_hash == str(snapshot.get("source_infohash") or "")
                        )
                        .where(SeedingWatch.downloader_id.is_not(None))
                        .limit(1)
                    )
                    if watch is not None:
                        export_downloader_id = watch.downloader_id
            if export_downloader_id and self._downloader_service is not None:
                try:
                    binding = self._downloader_service.write_binding(export_downloader_id)
                    exporter = cast(DownloaderTorrentExportAdapter, binding.adapter)
                    exported = await exporter.export_torrent(
                        str(snapshot.get("source_infohash") or "")
                    )
                except Exception:
                    exported = None
            if exported:
                artifact_path.write_bytes(exported)
        if not artifact_path.is_file():
            raise _PublishStepError(
                ErrorCode.PUBLISH_TORRENT_ARTIFACT_MISSING,
                "来源种子文件缺失（请随来源一并提供 .torrent 文件）",
            )
        torrent_bytes = artifact_path.read_bytes()
        try:
            summary = summarize_torrent(torrent_bytes)
        except TorrentWriteError as exc:
            raise _PublishStepError(
                ErrorCode.PUBLISH_TORRENT_ARTIFACT_MISSING, f"来源种子无法解析：{exc}"
            ) from exc
        infohash = (
            summary.infohash_v1 or summary.infohash_v2 or str(snapshot.get("source_infohash") or "")
        )
        manifest = [(path, length) for path, length in summary.files]
        local_root_value = snapshot.get("local_root")
        local_root: Path | None = None
        evidence = dict(cast(dict[str, Any], snapshot.get("local_evidence") or {}))
        if isinstance(local_root_value, str) and local_root_value:
            candidate = Path(local_root_value)
            if candidate.is_dir():
                local_root = candidate
        if local_root is None:
            local_root, evidence = self._resolve_local_from_downloader(
                infohash,
                params.get("downloader_id")
                if isinstance(params.get("downloader_id"), str)
                else None,
            )
        self._verify_manifest(local_root, manifest)
        evidence["matched_files"] = len(manifest)
        snapshot["local_evidence"] = evidence
        return manifest, local_root, torrent_bytes, infohash, summary.name

    def _resolve_local_from_downloader(
        self, infohash: str, preferred_downloader_id: str | None
    ) -> tuple[Path, dict[str, Any]]:
        with self._session_factory() as session:
            watches = list(
                session.scalars(
                    select(SeedingWatch)
                    .where(SeedingWatch.torrent_hash == infohash)
                    .where(SeedingWatch.downloader_id.is_not(None))
                )
            )
            enabled_downloaders = list(
                session.scalars(select(Downloader).where(Downloader.enabled.is_(True)))
            )
            if not enabled_downloaders:
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_DOWNLOADER_NOT_FOUND, "没有已启用的下载器"
                )
            if not watches:
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_TASK_NOT_FOUND,
                    "所有下载器都查不到该种子任务，请先下载/做种后再发种",
                )
            ordered = sorted(
                watches,
                key=lambda watch: (
                    0 if watch.downloader_id == preferred_downloader_id else 1,
                    -int(watch.size_bytes),
                ),
            )
            watch = ordered[0]
            downloader = session.get(Downloader, watch.downloader_id)
            if downloader is None:
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_DOWNLOADER_NOT_FOUND, "种子所属下载器不存在"
                )
            mappings_raw = downloader.path_mappings or []
            rules: list[PathMappingRule] = []
            for mapping in mappings_raw:
                if not isinstance(mapping, dict):
                    continue
                remote_prefix = str(
                    mapping.get("remote_prefix") or mapping.get("remote_path") or ""
                )
                container_prefix = str(
                    mapping.get("container_prefix") or mapping.get("container_path") or ""
                )
                if remote_prefix and container_prefix:
                    rules.append(PathMappingRule(remote_prefix, container_prefix))
            save_path = watch.save_path
        mapped_path: Path
        if rules:
            try:
                mapped_path = map_remote_path(save_path, rules).container_path
            except DomainViolation as exc:
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_PATH_MAPPING_MISSING,
                    f"下载器「{downloader.name}」保存路径 {save_path} 未命中路径映射：{exc}",
                ) from exc
        else:
            mapped_path = Path(save_path)
        if not mapped_path.exists():
            raise _PublishStepError(
                ErrorCode.PUBLISH_LOCAL_PATH_NOT_FOUND,
                f"映射后的本地路径不存在：{mapped_path}",
            )
        evidence: dict[str, Any] = {
            "downloader_id": downloader.id,
            "downloader_name": downloader.name,
            "remote_save_path": save_path,
            "mapped_path": str(mapped_path),
        }
        candidates = [mapped_path]
        if mapped_path.is_dir():
            candidates.append(mapped_path / watch.torrent_name)
        # 单文件种子：content_path 指向文件本身，本地目录取父目录
        if watch.content_path and watch.save_path:
            content = watch.content_path.replace("\\", "/")
            if content.startswith(save_path.replace("\\", "/").rstrip("/") + "/"):
                suffix = content[len(save_path.rstrip("/")) + 1 :]
                if "/" not in suffix and mapped_path.is_file():
                    candidates.insert(0, mapped_path.parent)
        for candidate in candidates:
            if candidate.is_dir():
                return candidate, evidence
        if mapped_path.is_file():
            return mapped_path.parent, evidence
        raise _PublishStepError(
            ErrorCode.PUBLISH_LOCAL_PATH_NOT_FOUND, f"映射后的本地路径不存在：{mapped_path}"
        )

    def _verify_manifest(self, local_root: Path, manifest: Sequence[tuple[str, int]]) -> None:
        missing: list[str] = []
        mismatched: list[str] = []
        root = local_root.resolve()
        for relative, length in manifest:
            if ".." in relative.split("/") or relative.startswith("/"):
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_PATH_UNSAFE, f"非法文件路径：{relative}"
                )
            candidate = (root / relative).resolve()
            if not candidate.is_relative_to(root):
                raise _PublishStepError(
                    ErrorCode.PUBLISH_LOCAL_PATH_UNSAFE, f"文件路径越界：{relative}"
                )
            if not candidate.is_file():
                missing.append(relative)
                continue
            if length > 0 and candidate.stat().st_size != length:
                mismatched.append(relative)
        if missing or mismatched:
            detail = "；".join(
                part
                for part in (
                    f"缺失 {len(missing)} 个文件（{', '.join(missing[:3])}）" if missing else "",
                    f"大小不符 {len(mismatched)} 个文件（{', '.join(mismatched[:3])}）"
                    if mismatched
                    else "",
                )
                if part
            )
            raise _PublishStepError(
                ErrorCode.PUBLISH_LOCAL_FILES_MISMATCH, detail or "文件清单不一致"
            )

    async def _apply_metadata(
        self,
        fields: dict[str, Any],
        settings: dict[str, Any],
        *,
        title: str,
        source_name: str,
    ) -> MetadataFetchResult:
        metadata_cfg = (
            settings.get("metadata") if isinstance(settings.get("metadata"), dict) else {}
        )
        links = {
            "imdb": str(fields.get("imdb") or ""),
            "douban": str(fields.get("douban") or ""),
            "tmdb": str(fields.get("tmdb") or ""),
        }
        resolved_title = (title or source_name or "").strip()
        text = "\n".join(part for part in (source_name, resolved_title) if part)
        fetcher = self._metadata_fetcher
        if fetcher is not None:
            result = await fetcher(
                resolved_title,
                links=links,
                metadata_cfg=metadata_cfg,
                source_text=text,
            )
        else:
            result = await fetch_metadata(
                resolved_title,
                links=links,
                metadata_cfg=metadata_cfg,
                source_text=text,
                transport=self._ptgen_transport,
            )
        self._merge_metadata_result(fields, result)
        return result

    @staticmethod
    def _merge_metadata_result(fields: dict[str, Any], result: MetadataFetchResult) -> None:
        for kind in ("imdb", "douban", "tmdb"):
            value = result.links.get(kind)
            if value:
                fields[kind] = value
        fields["metadata"] = {
            "status": result.status,
            "message": result.message,
            "node_id": result.node_id,
            "node_name": result.node_name,
        }
        if result.poster_url:
            fields["poster"] = result.poster_url
        if result.intro:
            fields["description"] = compose_description(
                result.intro, str(fields.get("statement") or "")
            )

    async def refresh_source_metadata(
        self, source_id: str, *, expected_revision: int
    ) -> dict[str, Any]:
        settings = self.get_settings()
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            if source is None or draft is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
            if self._task_locked(session, source.task_id):
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_TASK_LOCKED,
                    "站点发布中/已发布，不可再修改或审核",
                    409,
                )
            if draft.revision != expected_revision:
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_VERSION_CONFLICT,
                    "草稿已被其他修改更新，请刷新后重试",
                    409,
                )
            snapshot_fields = dict(draft.fields)
            source_name = source.name
            task_id = source.task_id
            session.rollback()
        new_fields = dict(snapshot_fields)
        result = await self._apply_metadata(
            new_fields,
            settings,
            title=str(new_fields.get("title") or source_name or ""),
            source_name=source_name,
        )
        if result.status != "OK" or not result.intro:
            return {
                "ok": False,
                "status": result.status,
                "message": result.message or "未获取到有效简介",
                "revision": expected_revision,
            }
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            if source is None or draft is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
            if self._task_locked(session, source.task_id):
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_TASK_LOCKED,
                    "站点发布中/已发布，不可再修改或审核",
                    409,
                )
            if draft.revision != expected_revision:
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_VERSION_CONFLICT,
                    "草稿已被其他修改更新，请刷新后重试",
                    409,
                )
            merged = dict(draft.fields)
            changed: list[str] = []
            for key, value in new_fields.items():
                if key == "metadata" or merged.get(key) != value:
                    merged[key] = value
                    changed.append(key)
            ai_changes = dict(draft.ai_changes)
            for key in ("description", "imdb", "douban", "tmdb", "poster"):
                if key in changed:
                    ai_changes.pop(key, None)
            new_revision = draft.revision + 1
            draft.fields = merged
            draft.ai_changes = ai_changes
            draft.revision = new_revision
            draft.updated_at = now
            draft.updated_by = "metadata"
            session.add(
                PublishDraftRevision(
                    id=new_uuid(),
                    source_id=source_id,
                    revision=new_revision,
                    fields=merged,
                    ai_changes=ai_changes,
                    origin="METADATA",
                    created_at=now,
                )
            )
            for item in session.scalars(
                select(PublishItem).where(PublishItem.source_id == source_id)
            ):
                item.source_revision = new_revision
                item.updated_at = now
            session.commit()
        return {
            "ok": True,
            "status": result.status,
            "message": result.message,
            "revision": new_revision,
            "task_id": task_id,
        }

    def _build_initial_draft(
        self,
        snapshot: dict[str, Any],
        analysis: MediaAnalysis,
        source_bytes: bytes | None,
        working_infohash: str | None,
        settings: dict[str, Any],
    ) -> tuple[dict[str, Any], list[PublishAsset]]:
        del source_bytes, working_infohash, settings
        fields_parsed = dict(analysis.fields)
        title = analysis.title or guess_title(str(snapshot.get("name") or "未命名"))
        resolution = str(fields_parsed.get("resolution") or "1080p")
        medium = str(fields_parsed.get("medium") or "WEB-DL")
        video_codec = str(fields_parsed.get("video_codec") or "H.264")
        audio_codec = str(fields_parsed.get("audio_codec") or "AAC")
        statement = "本资源由原制作者发布，感谢分享；转种请遵守来源站与目标站规则。"
        description = (
            f"【片名】{title}\n"
            f"【分辨率】{resolution}\n"
            f"【媒介】{medium}\n"
            f"【视频编码】{video_codec}\n"
            f"【音频编码】{audio_codec}\n\n"
            f"{statement}\n"
        )
        assets: list[PublishAsset] = []
        source_id = str(snapshot["source_id"])
        source_dir = self._source_dir(str(snapshot["task_id"]), source_id)
        now = utc_now()
        for shot in analysis.screenshots:
            shot_path = Path(shot.path)
            digest = (
                hashlib.sha256(shot_path.read_bytes()).hexdigest() if shot_path.is_file() else ""
            )
            asset = PublishAsset(
                id=new_uuid(),
                source_id=source_id,
                kind=PublishAssetKind.SCREENSHOT.value,
                ordinal=shot.ordinal,
                file_path=self._rel(shot_path),
                bytes=shot.bytes,
                sha256=digest,
                selected=True,
                origin="EXTRACTED",
                status="READY",
                warning=shot.warning,
                created_at=now,
            )
            assets.append(asset)
        fields: dict[str, Any] = {
            "title": title,
            "subtitle": "",
            "category": "movie",
            "resolution": resolution,
            "medium": medium,
            "video_codec": video_codec,
            "audio_codec": audio_codec,
            "team": "",
            "source": medium,
            "tags": [],
            "imdb": "",
            "douban": "",
            "tmdb": "",
            "statement": statement,
            "description": description,
            "media_info": sanitize_mediainfo(analysis.media_info),
            "selected_screenshot_ids": [asset.id for asset in assets],
        }
        if analysis.warnings:
            fields["analysis_warnings"] = list(analysis.warnings)
        del source_dir
        return fields, assets

    # ------------------------------------------------------------------
    # AI 自动修正
    # ------------------------------------------------------------------
    @staticmethod
    def _site_name(session: Session, site_id: str, fallback: str) -> str:
        site = session.get(Site, site_id)
        return site.name if site is not None else fallback

    async def _maybe_ai_revise(
        self, source_id: str, settings: dict[str, Any]
    ) -> tuple[int, dict[str, Any]] | None:
        ai_cfg = settings.get("ai", {})
        if not ai_cfg.get("enabled"):
            return None
        with self._session_factory() as session:
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            task = session.get(PublishTask, source.task_id) if source else None
            if source is None or draft is None or task is None:
                return None
            base_revision = draft.revision
            current_fields = dict(draft.fields)
            source_site = (
                session.get(Site, source.source_site_id) if source.source_site_id else None
            )
            payload: dict[str, Any] = {
                "task_title": task.title,
                "source_name": source.name,
                "source_site": source_site.name if source_site else None,
                "fields": {
                    key: current_fields.get(key, "")
                    for key in (
                        "title",
                        "subtitle",
                        "description",
                        "media_info",
                        "statement",
                        "category",
                        "resolution",
                        "medium",
                        "video_codec",
                        "audio_codec",
                        "tags",
                    )
                },
                "target_sites": [
                    {
                        "code": item.target_site_code,
                        "name": self._site_name(
                            session, item.target_site_id, item.target_site_code
                        ),
                    }
                    for item in session.scalars(
                        select(PublishItem).where(PublishItem.source_id == source_id)
                    )
                ],
                "constraints": "只改文本字段，使用站点通用标题格式，不编造事实；输出严格 JSON。",
            }
        proposal: AiReviseProposal | None = None
        error_code: str | None = None
        try:
            reviewer = self._ai_reviewer or self._default_ai_reviewer
            proposal = await reviewer(payload)
        except Exception as exc:
            error_code = "PUBLISH_AI_REVIEW_FAILED"
            _logger.warning("AI 修正失败 source_id=%s err=%s", source_id, exc)
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            draft = session.get(PublishDraft, source_id)
            source = session.get(PublishSource, source_id)
            if draft is None or source is None:
                session.rollback()
                return None
            if draft.revision != base_revision:
                review = PublishAiReview(
                    id=new_uuid(),
                    task_id=source.task_id,
                    source_id=source_id,
                    base_revision=base_revision,
                    draft_revision=draft.revision,
                    provider=proposal.provider if proposal else "",
                    model=proposal.model if proposal else "",
                    status=PublishAiStatus.STALE.value,
                    summary="草稿已变更，AI 修正结果已丢弃",
                    changes=[],
                    warnings=[],
                    error_code="PUBLISH_AI_REVISION_CONFLICT",
                    created_at=now,
                )
                session.add(review)
                session.commit()
                return None
            if proposal is None:
                review = PublishAiReview(
                    id=new_uuid(),
                    task_id=source.task_id,
                    source_id=source_id,
                    base_revision=base_revision,
                    draft_revision=base_revision,
                    status=PublishAiStatus.FAILED.value,
                    summary="AI 修正失败，已跳过并保留原文待人工审核",
                    changes=[],
                    warnings=[],
                    error_code=error_code,
                    created_at=now,
                )
                session.add(review)
                session.commit()
                return None
            updated_fields = dict(draft.fields)
            ai_changes = dict(draft.ai_changes)
            applied: list[dict[str, Any]] = []
            for raw in proposal.changes:
                field_name = str(raw.get("field") or "")
                if field_name not in _AI_TEXT_FIELDS or field_name not in updated_fields:
                    continue
                new_value: Any = raw.get("value")
                if field_name == "tags" and isinstance(new_value, str):
                    new_value = [item.strip() for item in new_value.split(",") if item.strip()]
                if field_name == "tags" and not isinstance(new_value, list):
                    continue
                if updated_fields.get(field_name) == new_value:
                    continue
                before = updated_fields.get(field_name)
                updated_fields[field_name] = new_value
                reason = str(raw.get("reason") or "AI 建议修正")[:200]
                ai_changes[field_name] = {
                    "before": before,
                    "after": new_value,
                    "reason": reason,
                    "status": "applied",
                }
                applied.append({"field": field_name, "value": new_value, "reason": reason})
            new_revision = draft.revision
            origin = "INIT"
            if applied:
                new_revision = draft.revision + 1
                origin = "AI_APPLIED"
                draft.fields = updated_fields
                draft.ai_changes = ai_changes
                draft.revision = new_revision
                draft.updated_at = now
                draft.updated_by = "ai"
                session.add(
                    PublishDraftRevision(
                        id=new_uuid(),
                        source_id=source_id,
                        revision=new_revision,
                        fields=updated_fields,
                        ai_changes=ai_changes,
                        origin=origin,
                        created_at=now,
                    )
                )
                for item in session.scalars(
                    select(PublishItem).where(PublishItem.source_id == source_id)
                ):
                    item.source_revision = new_revision
                    item.updated_at = now
            review = PublishAiReview(
                id=new_uuid(),
                task_id=source.task_id,
                source_id=source_id,
                base_revision=base_revision,
                draft_revision=new_revision,
                provider=proposal.provider,
                model=proposal.model,
                status=PublishAiStatus.APPLIED.value
                if applied
                else PublishAiStatus.NO_CHANGES.value,
                summary=proposal.summary[:1000],
                changes=applied,
                warnings=list(proposal.warnings),
                created_at=now,
            )
            session.add(review)
            session.commit()
            return new_revision, updated_fields

    async def _default_ai_reviewer(self, payload: dict[str, Any]) -> AiReviseProposal:
        service = self._ai_agent_service
        if service is None:
            raise RuntimeError("AI Provider 未接入")
        runtime = service.runtime_config()
        provider = runtime.provider
        fields_raw = cast(dict[str, Any], payload.get("fields") or {})
        trimmed_fields: dict[str, Any] = {}
        for key, value in fields_raw.items():
            if key in {"description", "media_info"} and isinstance(value, str):
                trimmed_fields[key] = value[:4000]
            elif isinstance(value, (str, list)):
                trimmed_fields[key] = value[:800] if isinstance(value, str) else value[:20]
            else:
                trimmed_fields[key] = value
        instruction = (
            "你是 PT 站点发种审核助手。根据字段与站点列表，返回严格 JSON（不要 markdown 代码块）："
            '{"summary":"一句话总结","changes":[{"field":"title|subtitle|description|media_info|statement|category|resolution|medium|video_codec|audio_codec","value":"新值","reason":"原因"}],"warnings":["..."]}。'
            "只修改文本字段，不编造事实；无修改时 changes 返回空数组。"
        )
        user_payload = json.dumps(
            {
                "fields": trimmed_fields,
                "target_sites": payload.get("target_sites") or [],
                "source_name": payload.get("source_name"),
            },
            ensure_ascii=False,
        )
        turn = await provider.chat(
            messages=[
                {"role": "system", "content": instruction},
                {"role": "user", "content": user_payload},
            ],
            tools=[],
        )
        content = (turn.content or "").strip()
        if content.startswith("```"):
            content = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
        try:
            parsed = json.loads(content)
        except ValueError as exc:
            raise RuntimeError("AI 返回不是合法 JSON") from exc
        if not isinstance(parsed, dict):
            raise RuntimeError("AI 返回不是 JSON 对象")
        raw_changes = parsed.get("changes")
        changes: list[dict[str, str]] = []
        if isinstance(raw_changes, list):
            for entry in raw_changes:
                if not isinstance(entry, dict):
                    continue
                field_name = entry.get("field")
                value = entry.get("value")
                reason = entry.get("reason")
                if not isinstance(field_name, str) or field_name not in _AI_TEXT_FIELDS:
                    continue
                if isinstance(value, list):
                    value = ",".join(str(item) for item in value)
                if not isinstance(value, str):
                    continue
                changes.append(
                    {
                        "field": field_name,
                        "value": value[:4000],
                        "reason": str(reason or "AI 建议修正")[:200],
                    }
                )
        raw_warnings = parsed.get("warnings")
        warnings = (
            tuple(str(item)[:200] for item in raw_warnings[:10])
            if isinstance(raw_warnings, list)
            else ()
        )
        summary = str(parsed.get("summary") or "AI 已完成检查")[:1000]
        model_name = str(getattr(provider, "_model", "") or "")
        return AiReviseProposal(
            summary=summary,
            changes=tuple(changes),
            warnings=warnings,
            model=model_name,
        )

    # ------------------------------------------------------------------
    # 预检 / 草稿 / AI 还原
    # ------------------------------------------------------------------
    async def _run_prechecks(self, source_id: str) -> None:
        settings = self.get_settings()
        with self._session_factory() as session:
            source = session.get(PublishSource, source_id)
            if source is None:
                return
            draft = session.get(PublishDraft, source_id)
            fields = dict(draft.fields) if draft else {}
            revision = draft.revision if draft else 0
            items = list(
                session.scalars(select(PublishItem).where(PublishItem.source_id == source_id))
            )
            source_site = (
                session.get(Site, source.source_site_id) if source.source_site_id else None
            )
            detected_site = source_site or self._detect_source_site(session, source)
            snapshot: dict[str, Any] = {
                "source_id": source.id,
                "source_kind": source.source_kind,
                "source_site_id": source.source_site_id,
                "source_torrent_id": source.source_torrent_id,
                "source_site": self._site_snapshot(source_site),
                "detected_source_site": self._site_snapshot(detected_site),
                "fields": fields,
                "revision": revision,
                "total_size": int(source.total_size or 0),
            }
            had_source_site = bool(source.source_site_id)
            item_snapshots = [
                {
                    "item_id": item.id,
                    "target_site_id": item.target_site_id,
                    "site": self._site_snapshot(session.get(Site, item.target_site_id)),
                }
                for item in items
            ]
            detected_id = detected_site.id if detected_site is not None else None

        transfer_ctx: dict[str, Any] = {}
        source_site_snapshot = snapshot["source_site"] or snapshot["detected_source_site"]
        if snapshot["source_kind"] != PublishSourceKind.LOCAL_MEDIA.value:
            if source_site_snapshot is not None:
                transfer_ctx = await self._fetch_transfer_declaration(
                    source_site_snapshot, snapshot.get("source_torrent_id")
                )
            else:
                transfer_ctx = {"status": "unverified", "reason": "无法识别来源站"}

        async def check_item(item_snapshot: dict[str, Any]) -> dict[str, Any]:
            target = item_snapshot["site"]
            if target is None:
                return {
                    "item_id": item_snapshot["item_id"],
                    "rows": [
                        PrecheckOutcome(
                            kind="ADMISSION",
                            status="BLOCK",
                            code="ADMISSION_SITE_MISSING",
                            message="目标站点不存在或已被删除",
                            evidence={},
                        )
                    ],
                }
            rows = [
                self._precheck_origin_return(snapshot, target),
                self._precheck_no_transfer(snapshot, target, transfer_ctx, settings),
                await self._precheck_dupe(snapshot, target, settings),
                await self._precheck_admission(target),
                self._precheck_rule(snapshot, target),
            ]
            return {"item_id": item_snapshot["item_id"], "rows": rows}

        results = await asyncio.gather(*(check_item(item) for item in item_snapshots))

        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                return
            if detected_id and not had_source_site:
                flags = dict(source.source_flags or {})
                if flags.get("detected_source_site_id") != detected_id:
                    flags["detected_source_site_id"] = detected_id
                    source.source_flags = flags
            finalize_now = utc_now()
            for result in results:
                item = session.get(PublishItem, result["item_id"])
                if item is None:
                    continue
                session.query(PublishPrecheck).filter(PublishPrecheck.item_id == item.id).delete()
                for outcome in result["rows"]:
                    session.add(
                        PublishPrecheck(
                            id=new_uuid(),
                            item_id=item.id,
                            kind=outcome.kind,
                            status=outcome.status,
                            code=outcome.code,
                            message=outcome.message[:1000],
                            evidence=outcome.evidence,
                            checked_at=finalize_now,
                        )
                    )
                item.status = PublishItemStatus.PENDING_REVIEW.value
                item.source_revision = revision
                item.derived_snapshot = {
                    "title": fields.get("title", ""),
                    "category": fields.get("category", "movie"),
                    "resolution": fields.get("resolution", ""),
                    "medium": fields.get("medium", ""),
                }
                item.updated_at = finalize_now
            source.data_state = PublishSourceDataState.READY.value
            source.updated_at = finalize_now
            session.commit()

    @staticmethod
    def _site_snapshot(site: Site | None) -> dict[str, Any] | None:
        if site is None:
            return None
        return {
            "id": site.id,
            "name": site.name,
            "type": site.type,
            "base_url": site.base_url,
            "secret_id": site.secret_id,
            "enabled": bool(site.enabled),
        }

    def _detect_source_site(self, session: Session, source: PublishSource) -> Site | None:
        flags = source.source_flags if isinstance(source.source_flags, dict) else {}
        flagged = flags.get("detected_source_site_id")
        if isinstance(flagged, str) and flagged:
            site = session.get(Site, flagged)
            if site is not None:
                return site
        artifact = self._resolve_rel(source.torrent_artifact_path)
        if artifact is None or not artifact.is_file():
            return None
        try:
            summary = summarize_torrent(artifact.read_bytes())
        except Exception:  # noqa: BLE001 - 来源识别失败按未知处理
            return None
        announce = (summary.announce or "").strip()
        if not announce.startswith(("http://", "https://")):
            return None
        host = (urlsplit(announce).hostname or "").lower()
        if not host:
            return None
        for site in session.scalars(select(Site)):
            site_host = (urlsplit(site.base_url).hostname or "").lower() if site.base_url else ""
            if not site_host:
                continue
            if (
                host == site_host
                or host.endswith("." + site_host)
                or site_host.endswith("." + host)
            ):
                return site
        return None

    def _read_submit_cookie(self, *, site: Any, site_secret_id: str | None) -> str:
        """读取提交用凭证：ROUSI_PRO 走独立的浏览器会话 Cookie 槽位。

        ROUSI_PRO 上传依赖 Web 会话 Cookie（SITE_DOWNLOAD_COOKIE），它与主
        API_KEY 分槽存储；其它站点仍用主凭证槽位。
        """
        if str(getattr(site, "type", "")) == "ROUSI_PRO":
            download_secret_id = getattr(site, "download_secret_id", None)
            if download_secret_id:
                try:
                    raw = self._secret_store.get(
                        download_secret_id, expected_kind="SITE_DOWNLOAD_COOKIE"
                    )
                    value = raw.decode("utf-8", errors="replace").strip()
                    if value:
                        return value
                except Exception:  # noqa: BLE001 - 退回空串由上层报错
                    pass
            return ""
        return self._read_site_cookie(
            secret_id=site_secret_id, site_type=str(getattr(site, "type", ""))
        )

    def _read_site_cookie(self, *, secret_id: str | None, site_type: str) -> str:
        if not secret_id:
            return ""
        api_site = site_type in {"MTEAM", "ROUSI_PRO"}
        try:
            kind = "SITE_API_KEY" if api_site else "SITE_COOKIE"
            raw = self._secret_store.get(secret_id, expected_kind=kind)
            value = raw.decode("utf-8", errors="replace").strip()
            if not value and api_site:
                raw = self._secret_store.get(secret_id, expected_kind="SITE_COOKIE")
                value = raw.decode("utf-8", errors="replace").strip()
            return value
        except Exception:  # noqa: BLE001 - 凭证缺失按空串处理
            return ""

    async def _fetch_transfer_declaration(
        self, source_site: dict[str, Any], torrent_id: str | None
    ) -> dict[str, Any]:
        cleaned_id = (torrent_id or "").strip()
        if not cleaned_id:
            return {"status": "unverified", "reason": "缺少来源种子 ID"}
        source_type = str(source_site.get("type") or "")
        spec = spec_for_code(source_type)
        if spec is None or spec.platform != "nexusphp" or not spec.adapter_ready:
            return {"status": "unverified", "reason": "来源站平台暂不支持读取详情页"}
        cookie = self._read_site_cookie(
            secret_id=source_site.get("secret_id"), site_type=source_type
        )
        if not cookie:
            return {"status": "unverified", "reason": "来源站凭证缺失"}
        client = NexusPhpPublishClient(
            base_url=str(source_site.get("base_url") or ""),
            cookie=cookie,
            timeout_seconds=10.0,
            transport=self._precheck_transport,
        )
        try:
            page_html = await client.fetch_torrent_details(cleaned_id)
        except PublishSiteError as exc:
            return {
                "status": "unverified",
                "reason": f"读取来源详情页失败：{exc}",
                "error_code": exc.code,
            }
        except Exception as exc:  # noqa: BLE001
            return {"status": "unverified", "reason": f"读取来源详情页失败：{exc}"}
        text = extract_kdescr_text(page_html)
        if not text:
            return {"status": "unverified", "reason": "来源详情页未找到种子声明文本"}
        return {"status": "ok", "text": text}

    @staticmethod
    def _precheck_origin_return(
        snapshot: dict[str, Any], target: dict[str, Any]
    ) -> PrecheckOutcome:
        source_site = snapshot.get("source_site") or snapshot.get("detected_source_site")
        source_site_id = source_site.get("id") if isinstance(source_site, dict) else None
        if source_site_id and source_site_id == target.get("id"):
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ORIGIN_RETURN.value,
                status=PublishPrecheckStatus.BLOCK.value,
                code="ORIGIN_RETURN",
                message="目标站与原来源站相同，已禁止原路回发",
                evidence={"source_site_id": source_site_id},
            )
        if not source_site_id:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ORIGIN_RETURN.value,
                status=PublishPrecheckStatus.PASS.value,
                code="PASS",
                message="未识别来源站，未触发原路回发拦截",
                evidence={"source_site_id": None},
            )
        return PrecheckOutcome(
            kind=PublishPrecheckKind.ORIGIN_RETURN.value,
            status=PublishPrecheckStatus.PASS.value,
            code="PASS",
            message="未回发来源站",
            evidence={"source_site_id": source_site_id},
        )

    @staticmethod
    def _precheck_no_transfer(
        snapshot: dict[str, Any],
        target: dict[str, Any],
        transfer_ctx: dict[str, Any],
        settings: dict[str, Any],
    ) -> PrecheckOutcome:
        raw_pre = settings.get("prechecks")
        pre: dict[str, Any] = raw_pre if isinstance(raw_pre, dict) else {}
        if not pre.get("transfer_check_enabled", True):
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.PASS.value,
                code="TRANSFER_CHECK_DISABLED",
                message="禁转/限转检查已关闭（配置 prechecks.transfer_check_enabled=false）",
                evidence={},
            )
        if snapshot.get("source_kind") == PublishSourceKind.LOCAL_MEDIA.value:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.PASS.value,
                code="TRANSFER_NA",
                message="自制发种无来源站，跳过禁转/限转检查",
                evidence={},
            )
        source_site = snapshot.get("source_site") or snapshot.get("detected_source_site")
        if not isinstance(source_site, dict):
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.WARN.value,
                code="TRANSFER_SOURCE_UNKNOWN",
                message="无法识别来源站，禁转/限转状态未知，请人工确认",
                evidence={},
            )
        source_code = str(source_site.get("type") or "")
        if spec_for_code(source_code) is None:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.WARN.value,
                code="TRANSFER_SOURCE_UNSUPPORTED",
                message=(
                    f"来源站 {source_site.get('name') or source_code} 不在内置站点目录中，"
                    "禁转状态未知，请人工确认"
                ),
                evidence={"source_site_code": source_code},
            )
        target_code = str(target.get("type") or "")
        evidence: dict[str, Any] = {
            "source_site_code": source_code,
            "source_site_id": source_site.get("id"),
            "target_site_code": target_code,
            "source_torrent_id": snapshot.get("source_torrent_id") or "",
        }
        if source_site.get("id") == target.get("id"):
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.PASS.value,
                code="TRANSFER_ORIGIN_SAME",
                message="来源站与目标站相同，由原路回发检查拦截",
                evidence=evidence,
            )
        if target_code in _SOURCE_FORBIDDEN_TARGETS.get(source_code, frozenset()):
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.BLOCK.value,
                code="TRANSFER_FORBIDDEN_TARGET",
                message=f"来源站 {source_site.get('name') or source_code} 禁止转载到目标站",
                evidence=evidence,
            )
        if transfer_ctx.get("status") != "ok":
            reason = str(transfer_ctx.get("reason") or "无法读取来源声明")
            return PrecheckOutcome(
                kind=PublishPrecheckKind.NO_TRANSFER.value,
                status=PublishPrecheckStatus.WARN.value,
                code="TRANSFER_RULE_UNVERIFIED",
                message=f"{reason}，禁转/限转状态未知，请人工确认",
                evidence=evidence,
            )
        outcome = evaluate_transfer_text(str(transfer_ctx.get("text") or ""))
        merged_evidence = {**evidence, **outcome.evidence}
        return PrecheckOutcome(
            kind=PublishPrecheckKind.NO_TRANSFER.value,
            status=outcome.status,
            code=outcome.code,
            message=outcome.message,
            evidence=merged_evidence,
        )

    async def _precheck_dupe(
        self,
        snapshot: dict[str, Any],
        target: dict[str, Any],
        settings: dict[str, Any],
    ) -> PrecheckOutcome:
        raw_pre = settings.get("prechecks")
        pre: dict[str, Any] = raw_pre if isinstance(raw_pre, dict) else {}
        if not pre.get("dupe_enabled", True):
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=PublishPrecheckStatus.PASS.value,
                code="DUPE_DISABLED",
                message="查重已关闭（配置 prechecks.dupe_enabled=false）",
                evidence={},
            )
        target_type = str(target.get("type") or "")
        spec = spec_for_code(target_type)
        if spec is None or not spec.adapter_ready:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=PublishPrecheckStatus.WARN.value,
                code="DUPE_UNSUPPORTED",
                message="该站点发布适配器未就绪，无法自动查重，请人工确认",
                evidence={},
            )
        fields = snapshot.get("fields") or {}
        title = str(fields.get("title") or "").strip()
        if not title:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=PublishPrecheckStatus.WARN.value,
                code="DUPE_NO_TITLE",
                message="标题为空，无法自动查重",
                evidence={},
            )
        cookie = self._read_site_cookie(secret_id=target.get("secret_id"), site_type=target_type)
        if not cookie:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=PublishPrecheckStatus.WARN.value,
                code="DUPE_CREDENTIAL_MISSING",
                message="目标站凭证缺失，无法自动查重，请人工确认",
                evidence={},
            )
        base_url = str(target.get("base_url") or "")
        client = NexusPhpPublishClient(
            base_url=base_url,
            cookie=cookie,
            timeout_seconds=10.0,
            transport=self._precheck_transport,
        )
        tolerance = parse_size_tolerance(settings)
        target_size = int(snapshot.get("total_size") or 0)
        config = spec.config
        plans = (
            build_dupe_search_plans(spec, fields) if config and config.dupe_check.enabled else []
        )

        def candidate_dicts(candidates: list[Any]) -> list[dict[str, Any]]:
            return [
                {
                    "torrent_id": candidate.torrent_id,
                    "title": candidate.title,
                    "size_bytes": candidate.size_bytes,
                    "url": candidate.url,
                }
                for candidate in candidates
            ]

        def check_outcome(
            *,
            candidates: list[Any],
            search_url: str,
            filters_applied: bool,
            external_id: bool,
        ) -> PrecheckOutcome:
            outcome = evaluate_dupe(
                title=title,
                target_size=target_size,
                candidates=candidate_dicts(candidates),
                tolerance_bytes=tolerance,
                base_url=base_url,
                search_url=search_url,
                site_filters_applied=filters_applied,
                external_id_search=external_id,
            )
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=outcome.status,
                code=outcome.code,
                message=outcome.message,
                evidence=outcome.evidence,
            )

        if plans:
            warned: PrecheckOutcome | None = None
            passed: PrecheckOutcome | None = None
            for plan in plans:
                attempts = [plan.filters, {}] if plan.filters else [{}]
                for filters in attempts:
                    try:
                        candidates, search_url = await client.search_torrents(
                            plan.keyword,
                            search_area=plan.search_area,
                            search_area_param=plan.search_area_param,
                            search_path=plan.search_path,
                            params=filters,
                        )
                    except PublishSiteError as exc:
                        return PrecheckOutcome(
                            kind=PublishPrecheckKind.DUPE.value,
                            status=PublishPrecheckStatus.WARN.value,
                            code="DUPE_CHECK_FAILED",
                            message=f"目标站查重失败：{exc}",
                            evidence={"error_code": exc.code},
                        )
                    except Exception as exc:  # noqa: BLE001
                        return PrecheckOutcome(
                            kind=PublishPrecheckKind.DUPE.value,
                            status=PublishPrecheckStatus.WARN.value,
                            code="DUPE_CHECK_FAILED",
                            message=f"目标站查重失败：{exc}",
                            evidence={},
                        )
                    if not candidates and filters:
                        # 带筛选 0 候选时去掉筛选再查一次，避免筛错被当成无重复。
                        continue
                    outcome = check_outcome(
                        candidates=candidates,
                        search_url=search_url,
                        filters_applied=bool(filters),
                        external_id="ID" in plan.label,
                    )
                    if outcome.status == PublishPrecheckStatus.BLOCK.value:
                        return outcome
                    if outcome.status == PublishPrecheckStatus.WARN.value and warned is None:
                        warned = outcome
                    passed = outcome
                    break
            if warned is not None:
                return warned
            if passed is not None:
                return passed
        try:
            candidates, search_url = await client.search_torrents(title)
        except PublishSiteError as exc:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=PublishPrecheckStatus.WARN.value,
                code="DUPE_CHECK_FAILED",
                message=f"目标站查重失败：{exc}",
                evidence={"error_code": exc.code},
            )
        except Exception as exc:  # noqa: BLE001
            return PrecheckOutcome(
                kind=PublishPrecheckKind.DUPE.value,
                status=PublishPrecheckStatus.WARN.value,
                code="DUPE_CHECK_FAILED",
                message=f"目标站查重失败：{exc}",
                evidence={},
            )
        return check_outcome(
            candidates=candidates,
            search_url=search_url,
            filters_applied=False,
            external_id=False,
        )

    async def _precheck_admission(self, target: dict[str, Any]) -> PrecheckOutcome:
        target_type = str(target.get("type") or "")
        spec = spec_for_code(target_type)
        if spec is None or not spec.adapter_ready:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ADMISSION.value,
                status=PublishPrecheckStatus.WARN.value,
                code="ADMISSION_UNSUPPORTED",
                message="该站点发布适配器未就绪，无法预检准入",
                evidence={},
            )
        cookie = self._read_site_cookie(secret_id=target.get("secret_id"), site_type=target_type)
        if not cookie:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ADMISSION.value,
                status=PublishPrecheckStatus.BLOCK.value,
                code="ADMISSION_CREDENTIAL_MISSING",
                message="站点凭证缺失，无法打开发种页，请先在站点配置中补齐凭证",
                evidence={},
            )
        if spec.platform != "nexusphp":
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ADMISSION.value,
                status=PublishPrecheckStatus.PASS.value,
                code="ADMISSION_SKIPPED_CUSTOM",
                message="专用 API 站点准入在提交阶段校验，跳过 NexusPHP 上传页探测",
                evidence={"platform": spec.platform},
            )
        client = NexusPhpPublishClient(
            base_url=str(target.get("base_url") or ""),
            cookie=cookie,
            timeout_seconds=10.0,
            transport=self._precheck_transport,
        )
        try:
            form, _page = await client.probe()
        except PublishSiteError as exc:
            if exc.code == "PUBLISH_SITE_AUTH_EXPIRED":
                status = PublishPrecheckStatus.BLOCK.value
                code = "ADMISSION_AUTH_EXPIRED"
                message = "站点登录已失效，请更新 Cookie 后重跑预检"
            elif exc.code == "PUBLISH_SITE_CAPTCHA_REQUIRED":
                status = PublishPrecheckStatus.WARN.value
                code = "ADMISSION_CAPTCHA_REQUIRED"
                message = "上传页需要验证码，提交时将转人工处理"
            elif exc.code == "PUBLISH_SITE_REJECTED":
                status = PublishPrecheckStatus.BLOCK.value
                code = "ADMISSION_NO_UPLOAD_FORM"
                message = "未找到上传表单，站点可能未开放发种或账号无发种权限"
            else:
                status = PublishPrecheckStatus.WARN.value
                code = "ADMISSION_UNREACHABLE"
                message = f"站点暂不可达或预检失败：{exc}"
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ADMISSION.value,
                status=status,
                code=code,
                message=message,
                evidence={"error_code": exc.code},
            )
        except Exception as exc:  # noqa: BLE001
            return PrecheckOutcome(
                kind=PublishPrecheckKind.ADMISSION.value,
                status=PublishPrecheckStatus.WARN.value,
                code="ADMISSION_UNREACHABLE",
                message=f"站点暂不可达或预检失败：{exc}",
                evidence={},
            )
        action = urlsplit(form.action_url).path or form.action_url
        return PrecheckOutcome(
            kind=PublishPrecheckKind.ADMISSION.value,
            status=PublishPrecheckStatus.PASS.value,
            code="ADMISSION_PASS",
            message="站点上传页可访问（分类与限额将在提交时复核）",
            evidence={"action_path": action, "file_field": form.file_field},
        )

    @staticmethod
    def _precheck_rule(snapshot: dict[str, Any], target: dict[str, Any]) -> PrecheckOutcome:
        fields = snapshot.get("fields") or {}
        spec = spec_for_code(str(target.get("type") or ""))
        if spec is not None and spec.config is not None:
            try:
                rejection = build_publish_form_fields(
                    spec,
                    fields,
                    description=str(fields.get("description") or ""),
                    raw_description=str(fields.get("description") or ""),
                    media_info=str(fields.get("media_info") or ""),
                ).rejection
            except Exception:  # noqa: BLE001 - 规则构造异常不阻断其余预检项
                rejection = None
            if rejection:
                return PrecheckOutcome(
                    kind=PublishPrecheckKind.RULE.value,
                    status=PublishPrecheckStatus.BLOCK.value,
                    code="RULE_SITE_RESTRICTED",
                    message=rejection,
                    evidence={"site_code": spec.code, "site_config_code": spec.config_code},
                )
        issues: list[tuple[str, str]] = []
        title = str(fields.get("title") or "").strip()
        if not title:
            issues.append(("RULE_TITLE_EMPTY", "标题为空，请补充"))
        elif spec and len(title) > spec.title_max_length:
            issues.append(
                (
                    "RULE_TITLE_TOO_LONG",
                    f"标题长度 {len(title)} 超过站点上限 {spec.title_max_length}",
                )
            )
        if not str(fields.get("description") or "").strip():
            issues.append(("RULE_DESCRIPTION_EMPTY", "简介为空，请补充"))
        if not str(fields.get("media_info") or "").strip():
            issues.append(("RULE_MEDIAINFO_EMPTY", "MediaInfo 为空，请补充"))
        shots = fields.get("selected_screenshot_ids") or []
        shot_count = len(shots) if isinstance(shots, list) else 0
        if spec and shot_count < spec.screenshot_min:
            issues.append(
                (
                    "RULE_SCREENSHOTS_LOW",
                    f"截图 {shot_count} 张，少于站点建议的 {spec.screenshot_min} 张",
                )
            )
        elif spec and shot_count > spec.screenshot_max:
            issues.append(
                (
                    "RULE_SCREENSHOTS_HIGH",
                    f"截图 {shot_count} 张，超过站点建议的 {spec.screenshot_max} 张",
                )
            )
        evidence = {"selected_screenshots": shot_count, "issues": [code for code, _ in issues]}
        if issues:
            return PrecheckOutcome(
                kind=PublishPrecheckKind.RULE.value,
                status=PublishPrecheckStatus.WARN.value,
                code=issues[0][0],
                message="；".join(message for _, message in issues),
                evidence=evidence,
            )
        return PrecheckOutcome(
            kind=PublishPrecheckKind.RULE.value,
            status=PublishPrecheckStatus.PASS.value,
            code="RULE_PASS",
            message="标题、简介、截图与 MediaInfo 已就绪",
            evidence=evidence,
        )

    def pause_build(self, source_id: str) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源不存在", 404)
            if source.torrent_build_state not in {
                PublishTorrentBuildState.QUEUED.value,
                PublishTorrentBuildState.BUILDING.value,
            }:
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "只有制种中或排队的来源可以暂停",
                    409,
                )
            source.torrent_build_state = PublishTorrentBuildState.PAUSED.value
            progress = dict(source.torrent_build_progress or {})
            progress["paused_at"] = now.isoformat()
            source.torrent_build_progress = progress
            source.updated_at = now
            session.commit()
        controller = self._build_controllers.get(source_id)
        if controller is not None:
            controller.pause.set()
        return self.get_source_detail(source_id)

    def resume_build(self, source_id: str) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源不存在", 404)
            if source.torrent_build_state not in {
                PublishTorrentBuildState.PAUSED.value,
                PublishTorrentBuildState.CANCELED.value,
            }:
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "只有已暂停或已取消的来源可以继续制种",
                    409,
                )
            controller = self._build_controllers.get(source_id)
            self._progress_started.pop(source_id, None)
            if controller is not None:
                controller.pause.clear()
                controller.cancel.clear()
                source.torrent_build_state = PublishTorrentBuildState.BUILDING.value
            else:
                # 进程重启后没有在途控制器：重新排队执行，保留已落库的草稿与素材。
                source.torrent_build_state = PublishTorrentBuildState.QUEUED.value
                source.data_state = PublishSourceDataState.PENDING.value
                source.error_code = None
                source.error_detail = None
                source.torrent_build_progress = {"requeued_at": now.isoformat()}
                for item in session.scalars(
                    select(PublishItem).where(PublishItem.source_id == source_id)
                ):
                    item.status = PublishItemStatus.ANALYZING.value
                    item.reason_code = None
                    item.error_message = None
                    item.updated_at = now
            source.updated_at = now
            session.commit()
        return self.get_source_detail(source_id)

    def cancel_build(self, source_id: str) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源不存在", 404)
            if source.torrent_build_state not in {
                PublishTorrentBuildState.QUEUED.value,
                PublishTorrentBuildState.BUILDING.value,
                PublishTorrentBuildState.PAUSED.value,
            }:
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "只有未完成制种的来源可以取消",
                    409,
                )
            source.torrent_build_state = PublishTorrentBuildState.CANCELED.value
            source.data_state = PublishSourceDataState.NEEDS_FIX.value
            source.error_code = ErrorCode.PUBLISH_TORRENT_BUILD_CANCELED.value
            source.error_detail = "制种已取消"
            source.updated_at = now
            for item in session.scalars(
                select(PublishItem).where(PublishItem.source_id == source_id)
            ):
                item.status = PublishItemStatus.FAILED.value
                item.reason_code = ErrorCode.PUBLISH_TORRENT_BUILD_CANCELED.value
                item.error_message = "制种已取消"
                item.updated_at = now
            session.commit()
        controller = self._build_controllers.get(source_id)
        if controller is not None:
            controller.cancel.set()
            controller.pause.clear()
        return self.get_source_detail(source_id)

    async def regenerate_screenshots(
        self, source_id: str, *, expected_revision: int | None = None
    ) -> dict[str, Any]:
        """重新提取视频截图，替换截图资产并生成新的草稿 revision。"""
        with self._session_factory() as session:
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            if source is None or draft is None:
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
            if self._task_locked(session, source.task_id):
                raise _app_error(
                    ErrorCode.PUBLISH_TASK_LOCKED, "站点发布中/已发布，不可重取截图", 409
                )
            if expected_revision is not None and draft.revision != expected_revision:
                raise _app_error(
                    ErrorCode.PUBLISH_VERSION_CONFLICT,
                    "草稿已被其他修改更新，请刷新后重试",
                    409,
                )
            local_root_raw = source.local_root
            source_name = source.name
            task_id = source.task_id
            manifest_pairs: list[tuple[str, int]] = []
            raw_manifest = source.file_manifest or []
            if isinstance(raw_manifest, list):
                for entry in raw_manifest:
                    if not isinstance(entry, dict):
                        continue
                    rel = str(entry.get("path") or "").strip()
                    length = entry.get("length")
                    if rel and isinstance(length, (int, float)) and not isinstance(length, bool):
                        manifest_pairs.append((rel, int(length)))
            revision_before = draft.revision
        local_root = Path(str(local_root_raw or ""))
        if not local_root_raw or not local_root.exists():
            raise _app_error(
                ErrorCode.PUBLISH_LOCAL_PATH_NOT_FOUND, "本地源目录不存在或不可访问", 409
            )
        if not manifest_pairs:
            raise _app_error(
                ErrorCode.PUBLISH_LOCAL_FILES_MISMATCH, "来源文件清单为空，无法重取截图", 409
            )
        settings = self.get_settings()
        default_count = settings.get("screenshots", {}).get("default_count", 5)
        try:
            screenshot_count = max(1, min(int(default_count or 5), 10))
        except (TypeError, ValueError):
            screenshot_count = 5
        out_dir = self._source_dir(task_id, source_id) / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        analyzer = self._media_analyzer or analyze_media
        try:
            analysis = analyzer(
                local_root,
                manifest_pairs,
                source_name,
                out_dir,
                screenshot_count=screenshot_count,
            )
        except MediaToolsMissing as exc:
            raise _app_error(ErrorCode.PUBLISH_MEDIA_TOOLS_MISSING, str(exc), 409) from exc
        except MediaAnalysisError as exc:
            raise _app_error(ErrorCode.PUBLISH_MEDIA_ANALYSIS_FAILED, str(exc), 409) from exc
        now = utc_now()
        new_revision = revision_before + 1
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            if source is None or draft is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
            if self._task_locked(session, source.task_id):
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_TASK_LOCKED, "站点发布中/已发布，不可重取截图", 409
                )
            if draft.revision != revision_before or (
                expected_revision is not None and draft.revision != expected_revision
            ):
                session.rollback()
                raise _app_error(
                    ErrorCode.PUBLISH_VERSION_CONFLICT,
                    "草稿已被其他修改更新，请刷新后重试",
                    409,
                )
            old_assets = list(
                session.scalars(
                    select(PublishAsset).where(
                        PublishAsset.source_id == source_id,
                        PublishAsset.kind == PublishAssetKind.SCREENSHOT.value,
                    )
                )
            )
            for old in old_assets:
                session.delete(old)
            new_assets: list[PublishAsset] = []
            for shot in analysis.screenshots:
                shot_path = Path(shot.path)
                digest = (
                    hashlib.sha256(shot_path.read_bytes()).hexdigest()
                    if shot_path.is_file()
                    else ""
                )
                asset = PublishAsset(
                    id=new_uuid(),
                    source_id=source_id,
                    kind=PublishAssetKind.SCREENSHOT.value,
                    ordinal=shot.ordinal,
                    file_path=self._rel(shot_path),
                    bytes=shot.bytes,
                    sha256=digest,
                    selected=True,
                    origin="REGENERATED",
                    status="READY",
                    warning=shot.warning,
                    created_at=now,
                )
                session.add(asset)
                new_assets.append(asset)
            fields = dict(draft.fields)
            fields["selected_screenshot_ids"] = [asset.id for asset in new_assets]
            draft.fields = fields
            draft.revision = new_revision
            draft.updated_at = now
            draft.updated_by = "screenshots"
            session.add(
                PublishDraftRevision(
                    id=new_uuid(),
                    source_id=source_id,
                    revision=new_revision,
                    fields=fields,
                    ai_changes=dict(draft.ai_changes or {}),
                    origin="SCREENSHOT",
                    created_at=now,
                )
            )
            for item in session.scalars(
                select(PublishItem).where(PublishItem.source_id == source_id)
            ):
                item.source_revision = new_revision
                item.updated_at = now
            session.commit()
        await self._run_prechecks(source_id)
        return self.get_source_detail(source_id)

    def patch_draft(
        self,
        source_id: str,
        *,
        expected_revision: int,
        fields: dict[str, Any],
        operator: str = "admin",
    ) -> dict[str, Any]:
        if not isinstance(fields, dict):
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "草稿字段必须是对象")
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            if source is None or draft is None:
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
            if self._task_locked(session, source.task_id):
                raise _app_error(
                    ErrorCode.PUBLISH_TASK_LOCKED,
                    "站点发布中/已发布，不可再修改或审核",
                    409,
                )
            if draft.revision != expected_revision:
                raise _app_error(
                    ErrorCode.PUBLISH_VERSION_CONFLICT,
                    "草稿已被其他修改更新，请刷新后重试",
                    409,
                )
            merged = dict(draft.fields)
            ai_changes = dict(draft.ai_changes)
            for key, value in fields.items():
                if not isinstance(key, str):
                    continue
                if key in ai_changes:
                    change = dict(ai_changes[key]) if isinstance(ai_changes[key], dict) else {}
                    change["status"] = "human_edited"
                    ai_changes[key] = change
                merged[key] = value
            new_revision = draft.revision + 1
            draft.fields = merged
            draft.ai_changes = ai_changes
            draft.revision = new_revision
            draft.updated_at = now
            draft.updated_by = operator
            session.add(
                PublishDraftRevision(
                    id=new_uuid(),
                    source_id=source_id,
                    revision=new_revision,
                    fields=merged,
                    ai_changes=ai_changes,
                    origin="HUMAN",
                    created_at=now,
                )
            )
            for item in session.scalars(
                select(PublishItem).where(PublishItem.source_id == source_id)
            ):
                item.source_revision = new_revision
                item.updated_at = now
            session.commit()
            assets = list(
                session.scalars(
                    select(PublishAsset)
                    .where(PublishAsset.source_id == source_id)
                    .order_by(PublishAsset.kind, PublishAsset.ordinal)
                )
            )
            return self._draft_view(source, draft, assets)

    async def rerun_ai_revise(self, source_id: str) -> dict[str, Any] | None:
        with self._session_factory() as session:
            if session.get(PublishSource, source_id) is None:
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源不存在", 404)
        settings = self.get_settings()
        forced = dict(settings)
        forced["ai"] = {**settings.get("ai", {}), "enabled": True}
        result = await self._maybe_ai_revise(source_id, forced)
        if result is None:
            return None
        revision, _fields = result
        return {"source_id": source_id, "revision": revision}

    def revert_ai_change(
        self, source_id: str, review_id: str, field_name: str | None = None
    ) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            draft = session.get(PublishDraft, source_id)
            if source is None or draft is None:
                raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
            if self._task_locked(session, source.task_id):
                raise _app_error(
                    ErrorCode.PUBLISH_TASK_LOCKED, "站点发布中/已发布，不可再修改", 409
                )
            merged = dict(draft.fields)
            ai_changes = {
                key: dict(value)
                for key, value in draft.ai_changes.items()
                if isinstance(value, dict)
            }
            changed = False
            for key, value in ai_changes.items():
                if field_name and key != field_name:
                    continue
                if value.get("status") != "applied":
                    continue
                merged[key] = value.get("before")
                value["status"] = "reverted"
                changed = True
            if changed:
                new_revision = draft.revision + 1
                draft.fields = merged
                draft.ai_changes = ai_changes
                draft.revision = new_revision
                draft.updated_at = now
                draft.updated_by = "admin"
                session.add(
                    PublishDraftRevision(
                        id=new_uuid(),
                        source_id=source_id,
                        revision=new_revision,
                        fields=merged,
                        ai_changes=ai_changes,
                        origin="HUMAN",
                        created_at=now,
                    )
                )
                for item in session.scalars(
                    select(PublishItem).where(PublishItem.source_id == source_id)
                ):
                    item.source_revision = new_revision
                    item.updated_at = now
            session.commit()
            del review_id
            assets = list(
                session.scalars(
                    select(PublishAsset)
                    .where(PublishAsset.source_id == source_id)
                    .order_by(PublishAsset.kind, PublishAsset.ordinal)
                )
            )
            return self._draft_view(source, draft, assets)

    async def rerun_precheck(self, source_id: str) -> dict[str, Any]:
        await self._run_prechecks(source_id)
        return self.get_source_detail(source_id)

    # ------------------------------------------------------------------
    # 审核 / 队列
    # ------------------------------------------------------------------
    def review_items(
        self,
        *,
        item_ids: Sequence[str],
        decision: PublishReviewDecision,
        mode: str = "QUEUE",
        downloader_id: str | None = None,
        reason: str | None = None,
        skip_dupe: bool = False,
        operator: str = "admin",
    ) -> dict[str, Any]:
        if not item_ids:
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "至少选中一条发布项")
        mode_normalized = mode.strip().upper()
        if mode_normalized not in {"NOW", "QUEUE"}:
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "mode 只能是 NOW 或 QUEUE")
        settings = self.get_settings()
        now = utc_now()
        processed: list[str] = []
        touched_task_ids: set[str] = set()
        with self._session_factory() as session:
            begin_immediate_write(session)
            chosen_downloader = downloader_id
            if decision is PublishReviewDecision.APPROVE and settings["seeding"].get(
                "auto_seed", True
            ):
                if chosen_downloader:
                    downloader = session.get(Downloader, chosen_downloader)
                    if downloader is None or not downloader.enabled:
                        raise _app_error(
                            ErrorCode.PUBLISH_DOWNLOADER_UNAVAILABLE, "所选下载器不可用"
                        )
                else:
                    first = session.scalar(
                        select(Downloader)
                        .where(Downloader.enabled.is_(True))
                        .order_by(Downloader.created_at)
                    )
                    if first is None:
                        raise _app_error(
                            ErrorCode.PUBLISH_DOWNLOADER_UNAVAILABLE, "没有可用下载器，无法自动加种"
                        )
                    chosen_downloader = first.id
                    settings["seeding"]["default_downloader_id"] = first.id
            for item_id in item_ids:
                item = session.get(PublishItem, item_id)
                if item is None:
                    raise _app_error(ErrorCode.PUBLISH_ITEM_NOT_FOUND, "发布项不存在", 404)
                source = session.get(PublishSource, item.source_id)
                draft = session.get(PublishDraft, item.source_id)
                if source is None or draft is None:
                    raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "来源或草稿不存在", 404)
                if source.torrent_build_state not in {
                    PublishTorrentBuildState.NOT_REQUIRED.value,
                    PublishTorrentBuildState.READY.value,
                }:
                    raise _app_error(
                        ErrorCode.PUBLISH_TORRENT_BUILD_NOT_READY,
                        "种子仍在制种中或已暂停/取消，不能确认发布",
                        409,
                    )
                try:
                    if decision is PublishReviewDecision.REJECT:
                        ensure_item_transition(item.status, PublishItemStatus.REJECTED.value)
                    else:
                        ensure_item_transition(item.status, PublishItemStatus.APPROVED.value)
                except ValueError as exc:
                    raise _app_error(
                        ErrorCode.PUBLISH_INVALID_STATE_TRANSITION, str(exc), 409
                    ) from exc
                session.add(
                    PublishReviewDecisionRecord(
                        id=new_uuid(),
                        item_id=item.id,
                        source_revision=draft.revision,
                        decision=decision.value,
                        reason=(reason or "")[:500] or None,
                        operator=operator,
                        created_at=now,
                    )
                )
                if decision is PublishReviewDecision.REJECT:
                    item.status = PublishItemStatus.REJECTED.value
                    item.reason_code = "REJECTED"
                    item.error_message = (reason or "").strip()[:900] or None
                    item.updated_at = now
                    processed.append(item.id)
                    continue
                if item.source_revision != draft.revision:
                    raise _app_error(
                        ErrorCode.PUBLISH_VERSION_CONFLICT,
                        "草稿已更新，请重新打开审核页确认后再发布",
                        409,
                    )
                if item.status == PublishItemStatus.PENDING_REVIEW.value:
                    blockers = list(
                        session.scalars(
                            select(PublishPrecheck).where(
                                PublishPrecheck.item_id == item.id,
                                PublishPrecheck.status == PublishPrecheckStatus.BLOCK.value,
                            )
                        )
                    )
                    hard = [
                        entry
                        for entry in blockers
                        if not (entry.kind == PublishPrecheckKind.DUPE.value and skip_dupe)
                    ]
                    if hard:
                        raise _app_error(
                            ErrorCode.PUBLISH_PRECONDITION_FAILED,
                            f"预检未通过：{hard[0].message}",
                            409,
                        )
                item.status = PublishItemStatus.APPROVED.value
                item.reason_code = None
                item.error_message = None
                item.downloader_id = chosen_downloader
                item.updated_at = now
                queue_entry = PublishQueueEntry(
                    id=new_uuid(),
                    task_id=item.task_id,
                    item_id=item.id,
                    priority=0 if mode_normalized == "NOW" else 10,
                    state=PublishQueueState.WAITING.value,
                    scheduled_at=now,
                    attempts=0,
                    created_at=now,
                    updated_at=now,
                )
                session.add(queue_entry)
                processed.append(item.id)
                touched_task_ids.add(item.task_id)
            for touched in touched_task_ids:
                self._refresh_task_status(session, touched, now)
            session.commit()
        return {"items": processed, "decision": decision.value, "mode": mode_normalized}

    def _refresh_task_status(self, session: Session, task_id: str, now: datetime) -> None:
        if not task_id:
            return
        task = session.get(PublishTask, task_id)
        if task is None:
            return
        statuses = list(
            session.scalars(select(PublishItem.status).where(PublishItem.task_id == task_id))
        )
        if statuses:
            aggregate = aggregate_task_status(statuses)
            task.status = aggregate.value
            if aggregate in {
                PublishTaskStatus.COMPLETED,
                PublishTaskStatus.PARTIAL_SUCCESS,
                PublishTaskStatus.FAILED,
                PublishTaskStatus.CANCELED,
            }:
                task.finished_at = task.finished_at or now
        task.updated_at = now

    async def _process_queue(self, *, limit: int = 5) -> int:
        now = utc_now()
        processed = 0
        with self._session_factory() as session:
            entries = list(
                session.scalars(
                    select(PublishQueueEntry)
                    .where(PublishQueueEntry.state.in_([PublishQueueState.WAITING.value]))
                    .where(PublishQueueEntry.scheduled_at <= now)
                    .order_by(PublishQueueEntry.priority, PublishQueueEntry.scheduled_at)
                    .limit(limit)
                )
            )
            entry_ids = [entry.id for entry in entries]
        for entry_id in entry_ids:
            with self._session_factory() as session:
                begin_immediate_write(session)
                entry = session.get(PublishQueueEntry, entry_id)
                if entry is None or entry.state != PublishQueueState.WAITING.value:
                    session.rollback()
                    continue
                entry.state = PublishQueueState.RUNNING.value
                entry.started_at = utc_now()
                entry.attempts += 1
                entry.lease_until = utc_now() + timedelta(minutes=10)
                entry.updated_at = utc_now()
                item = session.get(PublishItem, entry.item_id)
                if item is None:
                    entry.state = PublishQueueState.FAILED.value
                    session.commit()
                    continue
                with contextlib.suppress(ValueError):
                    ensure_item_transition(
                        PublishItemStatus.APPROVED.value, PublishItemStatus.PUBLISHING.value
                    )
                item.status = PublishItemStatus.PUBLISHING.value
                item.updated_at = utc_now()
                session.commit()
            try:
                await self._publish_item(entry_id)
            except Exception as exc:  # pragma: no cover - 兜底避免卡死
                _logger.exception("发布队列处理异常 entry_id=%s", entry_id)
                self._finish_entry_failure(
                    entry_id,
                    PublishItemStatus.FAILED.value,
                    ErrorCode.PUBLISH_SITE_REJECTED.value,
                    str(exc)[:300],
                )
            processed += 1
        return processed

    def _finish_entry_failure(
        self,
        entry_id: str,
        item_status: str,
        code: str,
        message: str,
        *,
        queue_state: str = "FAILED",
    ) -> None:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            entry = session.get(PublishQueueEntry, entry_id)
            if entry is None:
                session.rollback()
                return
            item = session.get(PublishItem, entry.item_id)
            entry.state = queue_state
            entry.finished_at = now
            entry.updated_at = now
            if item is not None:
                item.status = item_status
                item.reason_code = code
                item.error_message = message[:900]
                item.updated_at = now
            self._refresh_task_status(session, entry.task_id, now)
            session.commit()

    def _add_journal(
        self,
        item_id: str,
        action: str,
        *,
        result: str,
        request_summary: str = "",
        response_summary: str = "",
        remote_ref: str | None = None,
        attempt: int = 1,
    ) -> None:
        with self._session_factory() as session:
            begin_immediate_write(session)
            session.add(
                PublishJournal(
                    id=new_uuid(),
                    item_id=item_id,
                    action=action,
                    attempt=attempt,
                    intent_at=utc_now(),
                    result=result,
                    request_summary=request_summary[:500],
                    response_summary=response_summary[:1000],
                    remote_ref=remote_ref[:500] if remote_ref else None,
                    created_at=utc_now(),
                )
            )
            session.commit()

    async def test_image_host(self) -> dict[str, Any]:
        settings = self.get_settings()
        raw = settings.get("image_host")
        config: dict[str, Any] = raw if isinstance(raw, dict) else {}
        return await test_upload(config, transport=self._image_host_transport)

    async def _prepare_publish_media(
        self,
        *,
        source_id: str,
        source_flags: dict[str, Any],
        fields: dict[str, Any],
        description: str,
        screenshots: list[dict[str, Any]],
        settings: dict[str, Any],
    ) -> tuple[str, list[str], str, list[str]]:
        raw_config = settings.get("image_host")
        config: dict[str, Any] = dict(raw_config) if isinstance(raw_config, dict) else {}
        provider = str(config.get("provider") or "none").strip().lower()
        if provider == "none":
            return description, [], "", []
        block = bool(config.get("block_publish_on_failure", True))
        warnings: list[str] = []
        selected_ids = fields.get("selected_screenshot_ids")
        if isinstance(selected_ids, list) and selected_ids:
            wanted = [str(item_id) for item_id in selected_ids]
            by_id = {str(shot["id"]): shot for shot in screenshots}
            ordered = [by_id[item_id] for item_id in wanted if item_id in by_id]
        else:
            ordered = [shot for shot in screenshots if shot.get("selected")]
        uploaded_urls: list[str] = []
        for shot in ordered:
            cached_url = str(shot.get("upload_url") or "")
            if cached_url and shot.get("upload_provider") == provider:
                uploaded_urls.append(cached_url)
                continue
            path = self._resolve_rel(str(shot.get("file_path") or ""))
            if path is None or not path.is_file():
                message = f"截图文件缺失（第 {shot.get('ordinal', '?')} 张）"
                if block:
                    raise ImageHostError(message)
                warnings.append(message)
                continue
            try:
                data = path.read_bytes()
            except OSError as exc:
                message = f"读取截图失败（第 {shot.get('ordinal', '?')} 张）：{exc}"
                if block:
                    raise ImageHostError(message) from exc
                warnings.append(message)
                continue
            if len(data) > 25 * 1024 * 1024:
                message = f"第 {shot.get('ordinal', '?')} 张截图超过 25MB 上限"
                if block:
                    raise ImageHostError(message)
                warnings.append(message)
                continue
            suffix = path.suffix.lower()
            content_type = (
                "image/png"
                if suffix == ".png"
                else "image/webp"
                if suffix == ".webp"
                else "image/gif"
                if suffix == ".gif"
                else "image/jpeg"
            )
            try:
                url = await upload_image_bytes(
                    config,
                    data,
                    filename=path.name,
                    content_type=content_type,
                    transport=self._image_host_transport,
                )
            except ImageHostError as exc:
                message = f"第 {shot.get('ordinal', '?')} 张截图上传图床失败：{exc}"
                if block:
                    raise ImageHostError(message) from exc
                warnings.append(message)
                continue
            self._save_asset_upload(str(shot["id"]), url=url, provider=provider)
            uploaded_urls.append(url)

        poster_url = ""
        poster_src = str(fields.get("poster") or "").strip()
        if poster_src.lower().startswith(("http://", "https://")):
            cached = source_flags.get("poster_hosted")
            if (
                isinstance(cached, dict)
                and cached.get("provider") == provider
                and cached.get("source") == poster_src
                and isinstance(cached.get("url"), str)
            ):
                poster_url = str(cached["url"])
            else:
                try:
                    downloaded = await download_remote_image(
                        poster_src, transport=self._image_host_transport
                    )
                    poster_url = await upload_image_bytes(
                        config,
                        downloaded.data,
                        filename=downloaded.filename,
                        content_type=downloaded.content_type,
                        transport=self._image_host_transport,
                    )
                    self._save_poster_cache(
                        source_id,
                        provider=provider,
                        source_url=poster_src,
                        hosted_url=poster_url,
                    )
                except ImageHostError as exc:
                    warnings.append(f"海报转存图床失败，已跳过：{exc}")
        final_description = compose_publish_description(
            description, image_urls=uploaded_urls, poster_url=poster_url
        )
        return final_description, warnings, poster_url, uploaded_urls

    def _save_asset_upload(self, asset_id: str, *, url: str, provider: str) -> None:
        with self._session_factory() as session:
            begin_immediate_write(session)
            asset = session.get(PublishAsset, asset_id)
            if asset is None:
                session.rollback()
                return
            asset.upload_url = url
            asset.upload_provider = provider
            asset.status = "UPLOADED"
            asset.warning = None
            session.commit()

    def _save_poster_cache(
        self, source_id: str, *, provider: str, source_url: str, hosted_url: str
    ) -> None:
        with self._session_factory() as session:
            begin_immediate_write(session)
            source = session.get(PublishSource, source_id)
            if source is None:
                session.rollback()
                return
            flags = dict(source.source_flags or {})
            flags["poster_hosted"] = {
                "provider": provider,
                "source": source_url,
                "url": hosted_url,
            }
            source.source_flags = flags
            session.commit()

    async def _publish_item(self, entry_id: str) -> None:
        with self._session_factory() as session:
            entry = session.get(PublishQueueEntry, entry_id)
            if entry is None:
                return
            item = session.get(PublishItem, entry.item_id)
            if item is None:
                self._finish_entry_failure(
                    entry_id, "FAILED", "PUBLISH_ITEM_NOT_FOUND", "发布项不存在"
                )
                return
            source = session.get(PublishSource, item.source_id)
            draft = session.get(PublishDraft, item.source_id)
            site = session.get(Site, item.target_site_id)
            task = session.get(PublishTask, item.task_id)
            attempt = entry.attempts
            if source is None or draft is None or site is None or task is None:
                self._finish_entry_failure(
                    entry_id, "FAILED", "PUBLISH_INVALID_INPUT", "发布上下文缺失"
                )
                return
            spec = self._spec_for_site(site)
            if spec is None or not spec.adapter_ready:
                self._finish_entry_failure(
                    entry_id,
                    "FAILED",
                    ErrorCode.PUBLISH_SITE_UNSUPPORTED.value,
                    "站点发布适配器未就绪",
                )
                return
            if not site.enabled:
                self._finish_entry_failure(
                    entry_id, "FAILED", ErrorCode.PUBLISH_SITE_DISABLED.value, "站点已停用"
                )
                return
            already_submitted = item.submitted_at is not None
            site_name = site.name
            site_base_url = site.base_url
            site_secret_id = site.secret_id
            item_id = item.id
            title_value = str(draft.fields.get("title") or "").strip()
            subtitle_value = str(draft.fields.get("subtitle") or "")
            description_value = str(draft.fields.get("description") or "")
            raw_description_value = description_value
            category_value = str(draft.fields.get("category") or "movie")
            resolution_value = str(draft.fields.get("resolution") or "")
            medium_value = str(draft.fields.get("medium") or "")
            fields_snapshot = dict(draft.fields)
            local_root_value = source.local_root
            result_path = self._source_dir(task.id, source.id) / f"published-{item_id}.torrent"
            source_bytes_path = self._resolve_rel(source.torrent_artifact_path)
            downloader_id = item.downloader_id
            source_id = source.id
            raw_flags = source.source_flags
            source_flags = dict(raw_flags) if isinstance(raw_flags, dict) else {}
            asset_rows = list(
                session.scalars(
                    select(PublishAsset)
                    .where(
                        PublishAsset.source_id == source.id,
                        PublishAsset.kind == PublishAssetKind.SCREENSHOT.value,
                    )
                    .order_by(PublishAsset.ordinal)
                )
            )
            screenshot_snapshots = [
                {
                    "id": asset.id,
                    "ordinal": asset.ordinal,
                    "file_path": asset.file_path,
                    "upload_url": asset.upload_url,
                    "upload_provider": asset.upload_provider,
                    "status": asset.status,
                    "selected": bool(asset.selected),
                }
                for asset in asset_rows
            ]
        del task
        if already_submitted:
            target_path = result_path
            await self._seed_after_publish(
                entry_id,
                item_id,
                target_path,
                local_root_value,
                downloader_id,
                tracker_url=spec.announce_url,
            )
            return
        if not source_bytes_path or not source_bytes_path.is_file():
            self._add_journal(
                item_id, "SUBMIT", result="FAILED", response_summary="来源种子文件缺失"
            )
            self._finish_entry_failure(
                entry_id,
                "FAILED",
                ErrorCode.PUBLISH_TORRENT_ARTIFACT_MISSING.value,
                "来源种子文件缺失",
            )
            return
        try:
            target_bytes = rewrite_torrent_bytes(
                source_bytes_path.read_bytes(),
                announce=spec.announce_url,
                info_source=spec.info_source_tag,
            )
        except TorrentWriteError as exc:
            self._finish_entry_failure(
                entry_id,
                "FAILED",
                ErrorCode.PUBLISH_TORRENT_ARTIFACT_MISSING.value,
                f"种子改写失败：{exc}",
            )
            return
        cookie = self._read_submit_cookie(site=site, site_secret_id=site_secret_id)
        if not cookie:
            self._add_journal(item_id, "SUBMIT", result="FAILED", response_summary="站点凭证缺失")
            self._finish_entry_failure(
                entry_id,
                "NEEDS_MANUAL",
                ErrorCode.PUBLISH_SITE_AUTH_EXPIRED.value,
                "站点凭证缺失或已失效",
            )
            return
        settings = self.get_settings()
        image_urls: list[str] = []
        poster_url = ""
        try:
            (
                description_value,
                image_warnings,
                poster_url,
                image_urls,
            ) = await self._prepare_publish_media(
                source_id=source_id,
                source_flags=source_flags,
                fields=fields_snapshot,
                description=description_value,
                screenshots=screenshot_snapshots,
                settings=settings,
            )
        except ImageHostError as exc:
            self._add_journal(
                item_id,
                "IMAGE_HOST",
                result="FAILED",
                response_summary=str(exc)[:900],
                attempt=attempt,
            )
            self._finish_entry_failure(
                entry_id,
                "FAILED",
                ErrorCode.PUBLISH_IMAGE_HOST_FAILED.value,
                str(exc),
            )
            return
        if image_warnings:
            self._add_journal(
                item_id,
                "IMAGE_HOST",
                result="DEGRADED",
                response_summary="；".join(image_warnings)[:900],
                attempt=attempt,
            )
        form_fields: dict[str, str] | None = None
        config = spec.config
        if config is not None:
            form_result = build_publish_form_fields(
                spec,
                fields_snapshot,
                description=description_value,
                raw_description=raw_description_value,
                media_info=str(fields_snapshot.get("media_info") or ""),
                poster_url=poster_url,
                image_urls=image_urls,
            )
            if form_result.rejection:
                self._add_journal(
                    item_id,
                    "SUBMIT",
                    result="FAILED",
                    response_summary=form_result.rejection[:900],
                    attempt=attempt,
                )
                self._finish_entry_failure(
                    entry_id,
                    "FAILED",
                    ErrorCode.PUBLISH_SITE_REJECTED.value,
                    form_result.rejection,
                )
                return
            form_fields = form_result.fields
        self._add_journal(
            item_id,
            "SUBMIT",
            result="PENDING",
            request_summary=f"POST upload.php site={site_name} title={title_value[:80]}",
        )
        try:
            factory = self._publisher_factory
            if factory is not None:
                client: PublishClient = factory(base_url=site_base_url, cookie=cookie, timeout=20.0)
            elif spec.platform == "nexusphp":
                client = _DefaultNexusClient(
                    base_url=site_base_url,
                    cookie=cookie,
                    timeout=20.0,
                    spec=spec,
                    form_fields=form_fields,
                    transport=self._publisher_transport,
                )
            else:
                client = _CustomSiteClient(
                    base_url=site_base_url,
                    cookie=cookie,
                    timeout=20.0,
                    spec=spec,
                    form_fields=form_fields,
                    transport=self._publisher_transport,
                )
            screenshots: list[tuple[str, bytes]] = []
            if site.type == "ROUSI_PRO":
                selected_ids = {
                    str(item_id_)
                    for item_id_ in (fields_snapshot.get("selected_screenshot_ids") or [])
                }
                seen_shot_paths: set[str] = set()
                for shot in screenshot_snapshots:
                    if not shot.get("selected") and shot["id"] not in selected_ids:
                        continue
                    shot_path = self._resolve_rel(str(shot.get("file_path") or ""))
                    if shot_path is None or not shot_path.is_file():
                        continue
                    shot_key = str(shot_path)
                    if shot_key in seen_shot_paths:
                        continue
                    seen_shot_paths.add(shot_key)
                    screenshots.append((shot_path.name, shot_path.read_bytes()))
                    if len(screenshots) >= 6:
                        break
            submit_kwargs: dict[str, Any] = {
                "title": title_value,
                "subtitle": subtitle_value,
                "description": description_value,
                "category": category_value,
                "resolution": resolution_value,
                "medium": medium_value,
                "torrent_bytes": target_bytes,
                "torrent_filename": f"{_safe_filename(title_value)}.torrent",
            }
            if site.type == "ROUSI_PRO":
                submit_kwargs["screenshots"] = screenshots
            outcome = await client.submit_upload(**submit_kwargs)
        except PublishSiteError as exc:
            result_path.parent.mkdir(parents=True, exist_ok=True)
            if exc.unknown_result:
                self._add_journal(
                    item_id,
                    "SUBMIT",
                    result="UNKNOWN",
                    response_summary=str(exc)[:900],
                    attempt=attempt,
                )
                self._finish_entry_failure(entry_id, "NEEDS_MANUAL", exc.code, str(exc))
            else:
                self._add_journal(
                    item_id,
                    "SUBMIT",
                    result="FAILED",
                    response_summary=str(exc)[:900],
                    attempt=attempt,
                )
                target_status = (
                    "NEEDS_MANUAL"
                    if exc.code in {"PUBLISH_SITE_CAPTCHA_REQUIRED", "PUBLISH_SITE_AUTH_EXPIRED"}
                    else "FAILED"
                )
                self._finish_entry_failure(entry_id, target_status, exc.code, str(exc))
            return
        except Exception as exc:
            self._add_journal(
                item_id,
                "SUBMIT",
                result="UNKNOWN",
                response_summary=str(exc)[:900],
                attempt=attempt,
            )
            self._finish_entry_failure(
                entry_id,
                "NEEDS_MANUAL",
                ErrorCode.PUBLISH_SITE_UNKNOWN_RESULT.value,
                f"提交结果未知：{exc}",
            )
            return
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_bytes(target_bytes)
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            item = session.get(PublishItem, item_id)
            if item is None:
                session.rollback()
                return
            item.status = PublishItemStatus.SUBMITTED.value
            item.remote_url = outcome.remote_url
            item.remote_torrent_id = outcome.remote_torrent_id
            item.published_torrent_path = self._rel(result_path)
            item.submitted_at = now
            item.reason_code = None
            item.error_message = None
            if image_urls or poster_url:
                snapshot = dict(item.derived_snapshot or {})
                snapshot["image_urls"] = image_urls
                if poster_url:
                    snapshot["poster_url"] = poster_url
                item.derived_snapshot = snapshot
            item.updated_at = now
            session.commit()
        self._add_journal(
            item_id,
            "SUBMIT",
            result="OK",
            response_summary=outcome.remote_url or "站点已接收种子",
            remote_ref=outcome.remote_url or outcome.remote_torrent_id,
            attempt=attempt,
        )
        await self._seed_after_publish(
            entry_id,
            item_id,
            result_path,
            local_root_value,
            downloader_id,
            tracker_url=spec.announce_url,
        )

    async def _seed_after_publish(
        self,
        entry_id: str,
        item_id: str,
        torrent_path: Path,
        local_root: str | None,
        downloader_id: str | None,
        *,
        tracker_url: str = "",
    ) -> None:
        settings = self.get_settings()
        if not settings["seeding"].get("auto_seed", True):
            with self._session_factory() as session:
                begin_immediate_write(session)
                entry = session.get(PublishQueueEntry, entry_id)
                if entry is not None:
                    entry.state = PublishQueueState.DONE.value
                    entry.finished_at = utc_now()
                    entry.updated_at = utc_now()
                session.commit()
            return
        try:
            target_bytes = torrent_path.read_bytes()
            seed_hash, seed_path, seed_mode = await self._default_seed(
                target_bytes, local_root, downloader_id, tracker_url=tracker_url
            )
        except PublishSeedError as exc:
            self._add_journal(
                item_id, "ADD_DOWNLOADER", result="FAILED", response_summary=str(exc)[:900]
            )
            self._finish_entry_failure(
                entry_id,
                "NEEDS_MANUAL",
                exc.code,
                str(exc),
                queue_state=PublishQueueState.FAILED.value,
            )
            return
        except Exception as exc:
            self._add_journal(
                item_id, "ADD_DOWNLOADER", result="FAILED", response_summary=str(exc)[:900]
            )
            self._finish_entry_failure(
                entry_id,
                "NEEDS_MANUAL",
                ErrorCode.PUBLISH_SEED_ADD_FAILED.value,
                f"加种失败：{exc}",
                queue_state=PublishQueueState.FAILED.value,
            )
            return
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            item = session.get(PublishItem, item_id)
            entry = session.get(PublishQueueEntry, entry_id)
            if item is not None:
                item.status = PublishItemStatus.SEEDING.value
                item.seed_hash = seed_hash
                item.seed_path = seed_path
                item.seeded_at = now
                item.reason_code = None
                item.error_message = None
                item.updated_at = now
            if entry is not None:
                entry.state = PublishQueueState.DONE.value
                entry.finished_at = now
                entry.updated_at = now
                self._refresh_task_status(session, entry.task_id, now)
            session.commit()
        if seed_mode == "ADD_TRACKERS":
            self._add_journal(
                item_id,
                "ADD_TRACKERS",
                result="OK",
                response_summary="下载器已有同 hash 任务，已追加目标站 tracker",
            )
        else:
            self._add_journal(
                item_id, "ADD_DOWNLOADER", result="OK", response_summary="已加入下载器并开始做种"
            )

    async def _default_seed(
        self,
        torrent_bytes: bytes,
        local_root: str | None,
        downloader_id: str | None,
        *,
        tracker_url: str = "",
    ) -> tuple[str, str, str]:
        """加入下载器做种；同 hash 任务已存在时改为追加目标站 tracker。"""
        if not local_root:
            raise PublishSeedError(
                ErrorCode.PUBLISH_LOCAL_PATH_NOT_FOUND.value, "缺少源目录，无法计算加种保存路径"
            )
        service = self._downloader_service
        if service is None:
            raise PublishSeedError(
                ErrorCode.PUBLISH_DOWNLOADER_UNAVAILABLE.value, "下载器服务不可用"
            )
        chosen_id = downloader_id
        if not chosen_id:
            settings = self.get_settings()
            default_id = settings["seeding"].get("default_downloader_id")
            chosen_id = default_id if isinstance(default_id, str) and default_id else None
        if not chosen_id:
            raise PublishSeedError(ErrorCode.PUBLISH_DOWNLOADER_UNAVAILABLE.value, "未选择下载器")
        try:
            view = service.get(chosen_id)
        except Exception as exc:
            raise PublishSeedError(
                ErrorCode.PUBLISH_DOWNLOADER_UNAVAILABLE.value, f"下载器不存在：{exc}"
            ) from exc
        try:
            summary = summarize_torrent(torrent_bytes)
            torrent_hash = summary.infohash_v1 or summary.infohash_v2 or ""
        except TorrentWriteError as exc:
            raise PublishSeedError(
                ErrorCode.PUBLISH_SITE_REJECTED.value, f"种子无法解析：{exc}"
            ) from exc
        clean_tracker = tracker_url.strip()
        try:
            if view.type == "qbittorrent":
                binding = service.qbittorrent_write_binding(chosen_id)
                existing = await binding.adapter.get_torrents((torrent_hash,))
                if existing:
                    return (
                        torrent_hash,
                        self._existing_seed_path(binding, existing[0].save_path),
                        await self._append_tracker_and_start(
                            binding.adapter, torrent_hash, existing[0].save_path, clean_tracker
                        ),
                    )
                remote_save_path = binding.remote_save_path(Path(local_root))
                request = QbittorrentAddRequest(
                    torrent_content=torrent_bytes,
                    save_path=remote_save_path,
                    verification_level=VerificationLevel.CLIENT_CHECK_REQUIRED,
                    skip_checking=False,
                    tags=("packbreaker-publish",),
                    paused=True,
                )
                result = await binding.adapter.add_torrent(request)
                if result.failure_count and not result.success_count and not result.pending_count:
                    raise PublishSeedError(
                        ErrorCode.PUBLISH_SEED_ADD_FAILED.value, "下载器拒绝了加种请求"
                    )
                await binding.adapter.start_torrent(torrent_hash)
            elif view.type == "transmission":
                binding_t = service.transmission_write_binding(chosen_id)
                existing_t = await binding_t.adapter.get_torrents((torrent_hash,))
                if existing_t:
                    return (
                        torrent_hash,
                        self._existing_seed_path(binding_t, existing_t[0].download_dir),
                        await self._append_tracker_and_start(
                            binding_t.adapter,
                            torrent_hash,
                            existing_t[0].download_dir,
                            clean_tracker,
                        ),
                    )
                remote_save_path_t = binding_t.remote_save_path(Path(local_root))
                request_t = TransmissionAddRequest(
                    torrent_content=torrent_bytes,
                    save_path=remote_save_path_t,
                    labels=("packbreaker-publish",),
                    paused=True,
                )
                await binding_t.adapter.add_torrent(request_t)
                await binding_t.adapter.start_torrent(torrent_hash)
            else:
                raise PublishSeedError(
                    ErrorCode.PUBLISH_DOWNLOADER_UNAVAILABLE.value, "不支持的下载器类型"
                )
        except PublishSeedError:
            raise
        except DomainViolation as exc:
            raise PublishSeedError(
                ErrorCode.PUBLISH_SEED_PATH_MAPPING_MISSING.value,
                f"源目录无法按路径映射换算为下载器可见路径：{exc}",
            ) from exc
        except Exception as exc:
            raise PublishSeedError(
                ErrorCode.PUBLISH_SEED_ADD_FAILED.value, f"加入下载器失败：{exc}"
            ) from exc
        return torrent_hash, local_root, "ADDED"

    @staticmethod
    def _existing_seed_path(binding: Any, remote_path: str) -> str:
        try:
            return str(binding.container_path(remote_path))
        except DomainViolation:
            return remote_path

    @staticmethod
    async def _append_tracker_and_start(
        adapter: Any, torrent_hash: str, seed_path: str, tracker_url: str
    ) -> str:
        if not tracker_url:
            raise PublishSeedError(
                ErrorCode.PUBLISH_SEED_ADD_FAILED.value,
                f"下载器已存在同 hash 任务（{seed_path}），但缺少目标站 tracker，无法追加",
            )
        try:
            await adapter.add_trackers(torrent_hash, (tracker_url,))
            await adapter.start_torrent(torrent_hash)
        except Exception as exc:
            raise PublishSeedError(
                ErrorCode.PUBLISH_SEED_ADD_FAILED.value,
                f"下载器已有同 hash 任务，追加目标站 tracker 失败：{exc}",
            ) from exc
        return "ADD_TRACKERS"

    @staticmethod
    def _latest_submit_journal(session: Session, item_id: str) -> PublishJournal | None:
        return session.scalar(
            select(PublishJournal)
            .where(PublishJournal.item_id == item_id, PublishJournal.action == "SUBMIT")
            .order_by(PublishJournal.created_at.desc())
            .limit(1)
        )

    def _item_needs_reconcile(self, session: Session, item: PublishItem) -> bool:
        if item.submitted_at is not None:
            return False
        if item.reason_code == ErrorCode.PUBLISH_SITE_UNKNOWN_RESULT.value:
            return True
        journal = self._latest_submit_journal(session, item.id)
        return journal is not None and journal.result == "UNKNOWN"

    async def reconcile_item(self, item_id: str) -> dict[str, Any]:
        """回查未知提交结果：只做只读检索，命中则标记已提交并继续加种，不重复上传。"""
        with self._session_factory() as session:
            item = session.get(PublishItem, item_id)
            if item is None:
                raise _app_error(ErrorCode.PUBLISH_ITEM_NOT_FOUND, "发布项不存在", 404)
            if item.status in {
                PublishItemStatus.SUBMITTED.value,
                PublishItemStatus.SEEDING.value,
            }:
                return {
                    "item_id": item.id,
                    "result": "ALREADY_SUBMITTED",
                    "status": item.status,
                    "message": "该条目已确认提交，无需回查",
                }
            if item.status not in {
                PublishItemStatus.NEEDS_MANUAL.value,
                PublishItemStatus.FAILED.value,
            }:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "只有需人工处理或失败的条目可以回查",
                    409,
                )
            source = session.get(PublishSource, item.source_id)
            draft = session.get(PublishDraft, item.source_id)
            site = session.get(Site, item.target_site_id)
            task = session.get(PublishTask, item.task_id)
            if source is None or draft is None or site is None or task is None:
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "发布上下文缺失", 409)
            spec = self._spec_for_site(site)
            if spec is None or not spec.adapter_ready:
                raise _app_error(
                    ErrorCode.PUBLISH_SITE_UNSUPPORTED, f"{site.name} 的发布适配器尚未就绪", 409
                )
            title = str(draft.fields.get("title") or "").strip()
            site_name = site.name
            site_base_url = site.base_url
            site_secret_id = site.secret_id
            task_id = task.id
            source_id = source.id
            source_artifact = source.torrent_artifact_path
            local_root = source.local_root
            downloader_id = item.downloader_id
            total_size = int(source.total_size or 0)
            announce = spec.announce_url
            info_source = spec.info_source_tag
        if not title:
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "标题为空，无法回查", 409)
        cookie = self._read_submit_cookie(site=site, site_secret_id=site_secret_id)
        if not cookie:
            raise _app_error(
                ErrorCode.PUBLISH_SITE_AUTH_EXPIRED, "站点凭证缺失，无法回查发布结果", 409
            )
        client = NexusPhpPublishClient(
            base_url=site_base_url,
            cookie=cookie,
            timeout_seconds=15.0,
            transport=self._precheck_transport,
        )
        try:
            candidates, search_url = await client.search_torrents(title)
        except PublishSiteError as exc:
            self._add_journal(
                item_id,
                "VERIFY_RESULT",
                result="FAILED",
                response_summary=f"回查检索失败：{exc}",
            )
            raise _app_error(
                ErrorCode.PUBLISH_SITE_UNREACHABLE,
                f"回查 {site_name} 失败：{exc}",
                502,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            self._add_journal(
                item_id,
                "VERIFY_RESULT",
                result="FAILED",
                response_summary=f"回查检索失败：{exc}",
            )
            raise _app_error(
                ErrorCode.PUBLISH_SITE_UNREACHABLE, f"回查 {site_name} 失败：{exc}", 502
            ) from exc
        target_norm = normalize_title(title)
        tolerance = parse_size_tolerance(self.get_settings())
        matched: Any | None = None
        for candidate in candidates:
            if normalize_title(candidate.title) != target_norm:
                continue
            if (
                total_size > 0
                and candidate.size_bytes > 0
                and abs(candidate.size_bytes - total_size) > tolerance
            ):
                continue
            matched = candidate
            break
        if matched is None:
            self._add_journal(
                item_id,
                "VERIFY_RESULT",
                result="FAILED",
                response_summary=f"回查未在 {site_name} 检索到匹配标题的种子",
                remote_ref=search_url,
            )
            now = utc_now()
            with self._session_factory() as session:
                begin_immediate_write(session)
                item = session.get(PublishItem, item_id)
                if item is not None and item.status not in {
                    PublishItemStatus.SUBMITTED.value,
                    PublishItemStatus.SEEDING.value,
                }:
                    item.status = PublishItemStatus.NEEDS_MANUAL.value
                    item.reason_code = ErrorCode.PUBLISH_SITE_UNKNOWN_RESULT.value
                    item.error_message = (
                        "回查未发现已提交种子，请人工确认站点上是否已发布后再决定重试"
                    )
                    item.updated_at = now
                    self._refresh_task_status(session, item.task_id, now)
                session.commit()
            return {
                "item_id": item_id,
                "result": "NOT_FOUND",
                "status": PublishItemStatus.NEEDS_MANUAL.value,
                "message": "回查未发现已提交种子，已保留需人工处理",
            }
        matched_url = matched.url or (
            f"{site_base_url.rstrip('/')}/details.php?id={matched.torrent_id}"
        )
        result_path = self._source_dir(task_id, source_id) / f"published-{item_id}.torrent"
        target_bytes: bytes | None = None
        source_path = self._resolve_rel(source_artifact)
        try:
            if source_path is not None and source_path.is_file():
                target_bytes = rewrite_torrent_bytes(
                    source_path.read_bytes(), announce=announce, info_source=info_source
                )
                result_path.parent.mkdir(parents=True, exist_ok=True)
                result_path.write_bytes(target_bytes)
        except (TorrentWriteError, OSError):
            target_bytes = None
        now = utc_now()
        entry_id: str | None = None
        with self._session_factory() as session:
            begin_immediate_write(session)
            item = session.get(PublishItem, item_id)
            if item is None:
                session.rollback()
                raise _app_error(ErrorCode.PUBLISH_ITEM_NOT_FOUND, "发布项不存在", 404)
            if item.status in {
                PublishItemStatus.SUBMITTED.value,
                PublishItemStatus.SEEDING.value,
            }:
                session.rollback()
                return {
                    "item_id": item_id,
                    "result": "ALREADY_SUBMITTED",
                    "status": item.status,
                    "message": "该条目已确认提交",
                }
            item.status = PublishItemStatus.SUBMITTED.value
            item.remote_url = matched_url
            item.remote_torrent_id = str(matched.torrent_id)
            item.submitted_at = now
            item.reason_code = None
            item.error_message = None
            if target_bytes is not None:
                item.published_torrent_path = self._rel(result_path)
            item.updated_at = now
            entry = session.scalar(
                select(PublishQueueEntry)
                .where(PublishQueueEntry.item_id == item_id)
                .order_by(PublishQueueEntry.created_at.desc())
                .limit(1)
            )
            if entry is None:
                entry = PublishQueueEntry(
                    id=new_uuid(),
                    task_id=item.task_id,
                    item_id=item.id,
                    priority=0,
                    state=PublishQueueState.DONE.value,
                    scheduled_at=now,
                    started_at=now,
                    finished_at=now,
                    attempts=1,
                    created_at=now,
                    updated_at=now,
                )
                session.add(entry)
            else:
                entry.state = PublishQueueState.DONE.value
                entry.finished_at = now
                entry.updated_at = now
            entry_id = entry.id
            self._refresh_task_status(session, item.task_id, now)
            session.commit()
        self._add_journal(
            item_id,
            "VERIFY_RESULT",
            result="OK",
            response_summary=f"回查命中目标站种子：{matched.title}",
            remote_ref=matched_url,
        )
        if entry_id is not None and target_bytes is not None:
            await self._seed_after_publish(
                entry_id,
                item_id,
                result_path,
                local_root,
                downloader_id,
                tracker_url=announce,
            )
        with self._session_factory() as session:
            fresh = session.get(PublishItem, item_id)
            status = fresh.status if fresh is not None else PublishItemStatus.SUBMITTED.value
            reason = fresh.reason_code if fresh is not None else None
        return {
            "item_id": item_id,
            "result": "SUBMITTED",
            "status": status,
            "remote_url": matched_url,
            "reason_code": reason,
            "message": f"回查成功，已确认提交到 {site_name}",
        }

    async def re_add_seed(self, item_id: str) -> dict[str, Any]:
        """对已提交站点的条目重新加种（不重复上传种子）。"""
        with self._session_factory() as session:
            item = session.get(PublishItem, item_id)
            if item is None:
                raise _app_error(ErrorCode.PUBLISH_ITEM_NOT_FOUND, "发布项不存在", 404)
            if item.status == PublishItemStatus.SEEDING.value:
                return {
                    "item_id": item.id,
                    "status": item.status,
                    "seed_hash": item.seed_hash,
                    "seed_path": item.seed_path,
                    "action": "ALREADY_SEEDING",
                }
            if item.submitted_at is None:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "条目尚未提交站点，不能重新加种",
                    409,
                )
            if item.status not in {
                PublishItemStatus.SUBMITTED.value,
                PublishItemStatus.NEEDS_MANUAL.value,
                PublishItemStatus.FAILED.value,
            }:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "只有已提交或加种失败的条目可以重新加种",
                    409,
                )
            source = session.get(PublishSource, item.source_id)
            site = session.get(Site, item.target_site_id)
            if source is None or site is None:
                raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "发布上下文缺失", 409)
            spec = self._spec_for_site(site)
            if spec is None or not spec.adapter_ready:
                raise _app_error(
                    ErrorCode.PUBLISH_SITE_UNSUPPORTED, f"{site.name} 的发布适配器尚未就绪", 409
                )
            task_id = item.task_id
            source_id = source.id
            local_root = source.local_root
            downloader_id = item.downloader_id
            published_rel = item.published_torrent_path
            source_artifact = source.torrent_artifact_path
            announce = spec.announce_url
            info_source = spec.info_source_tag
        result_path = self._resolve_rel(published_rel)
        if result_path is None or not result_path.is_file():
            source_path = self._resolve_rel(source_artifact)
            if source_path is None or not source_path.is_file():
                raise _app_error(
                    ErrorCode.PUBLISH_TORRENT_ARTIFACT_MISSING,
                    "已发布种子文件缺失，无法重新加种",
                    409,
                )
            try:
                target_bytes = rewrite_torrent_bytes(
                    source_path.read_bytes(), announce=announce, info_source=info_source
                )
            except TorrentWriteError as exc:
                raise _app_error(
                    ErrorCode.PUBLISH_TORRENT_ARTIFACT_MISSING, f"种子改写失败：{exc}", 409
                ) from exc
            result_path = self._source_dir(task_id, source_id) / f"published-{item_id}.torrent"
            result_path.parent.mkdir(parents=True, exist_ok=True)
            result_path.write_bytes(target_bytes)
        target_bytes = result_path.read_bytes()
        try:
            seed_hash, seed_path, seed_mode = await self._default_seed(
                target_bytes, local_root, downloader_id, tracker_url=announce
            )
        except PublishSeedError as exc:
            self._add_journal(
                item_id, "ADD_DOWNLOADER", result="FAILED", response_summary=str(exc)[:900]
            )
            now = utc_now()
            with self._session_factory() as session:
                begin_immediate_write(session)
                item = session.get(PublishItem, item_id)
                if item is not None:
                    item.status = PublishItemStatus.NEEDS_MANUAL.value
                    item.reason_code = exc.code
                    item.error_message = str(exc)[:900]
                    item.updated_at = now
                    self._refresh_task_status(session, item.task_id, now)
                session.commit()
            raise ApplicationError(
                code=exc.code, status=409, title="重新加种失败", detail=str(exc)
            ) from exc
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            item = session.get(PublishItem, item_id)
            if item is not None:
                item.status = PublishItemStatus.SEEDING.value
                item.seed_hash = seed_hash
                item.seed_path = seed_path
                item.seeded_at = now
                item.reason_code = None
                item.error_message = None
                item.updated_at = now
                entry = session.scalar(
                    select(PublishQueueEntry)
                    .where(PublishQueueEntry.item_id == item_id)
                    .order_by(PublishQueueEntry.created_at.desc())
                    .limit(1)
                )
                if entry is not None:
                    entry.state = PublishQueueState.DONE.value
                    entry.finished_at = now
                    entry.updated_at = now
                self._refresh_task_status(session, item.task_id, now)
            session.commit()
        if seed_mode == "ADD_TRACKERS":
            self._add_journal(
                item_id,
                "ADD_TRACKERS",
                result="OK",
                response_summary="重新加种：已向已有任务追加目标站 tracker",
            )
        else:
            self._add_journal(
                item_id, "ADD_DOWNLOADER", result="OK", response_summary="重新加种成功"
            )
        return {
            "item_id": item_id,
            "status": PublishItemStatus.SEEDING.value,
            "seed_hash": seed_hash,
            "seed_path": seed_path,
            "action": seed_mode,
        }

    async def resolve_manual(self, item_id: str, *, action: str = "auto") -> dict[str, Any]:
        normalized = (action or "auto").strip().lower()
        if normalized not in {"auto", "reconcile", "re_add_seed", "retry"}:
            raise _app_error(ErrorCode.PUBLISH_INVALID_INPUT, "不支持的人工处理动作", 400)
        if normalized == "auto":
            with self._session_factory() as session:
                item = session.get(PublishItem, item_id)
                if item is None:
                    raise _app_error(ErrorCode.PUBLISH_ITEM_NOT_FOUND, "发布项不存在", 404)
                if item.submitted_at is not None:
                    normalized = "re_add_seed"
                elif self._item_needs_reconcile(session, item):
                    normalized = "reconcile"
                else:
                    normalized = "retry"
        if normalized == "reconcile":
            result = await self.reconcile_item(item_id)
        elif normalized == "re_add_seed":
            result = await self.re_add_seed(item_id)
        else:
            result = self.retry_item(item_id)
        return {**result, "action": normalized}

    def retry_item(self, item_id: str) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            item = session.get(PublishItem, item_id)
            if item is None:
                raise _app_error(ErrorCode.PUBLISH_ITEM_NOT_FOUND, "发布项不存在", 404)
            if item.status not in {
                PublishItemStatus.NEEDS_MANUAL.value,
                PublishItemStatus.FAILED.value,
            }:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "只有失败或需人工处理的条目可以重试",
                    409,
                )
            if item.submitted_at is not None:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION,
                    "该条目已提交站点，不能重新发布；请使用重新加种或回查",
                    409,
                )
            if self._item_needs_reconcile(session, item):
                raise _app_error(
                    ErrorCode.PUBLISH_SITE_UNKNOWN_RESULT,
                    "上次提交结果未知，请先执行回查，不能直接重新上传",
                    409,
                )
            draft = session.get(PublishDraft, item.source_id)
            if draft is not None and item.source_revision != draft.revision:
                raise _app_error(
                    ErrorCode.PUBLISH_VERSION_CONFLICT, "草稿已更新，请重新审核后再发布", 409
                )
            item.status = PublishItemStatus.APPROVED.value
            item.reason_code = None
            item.error_message = None
            item.updated_at = now
            session.add(
                PublishQueueEntry(
                    id=new_uuid(),
                    task_id=item.task_id,
                    item_id=item.id,
                    priority=0,
                    state=PublishQueueState.WAITING.value,
                    scheduled_at=now,
                    attempts=0,
                    created_at=now,
                    updated_at=now,
                )
            )
            self._refresh_task_status(session, item.task_id, now)
            session.commit()
            return {"item_id": item.id, "status": item.status}

    def cancel_queue_entry(self, entry_id: str) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            entry = session.get(PublishQueueEntry, entry_id)
            if entry is None:
                raise _app_error(ErrorCode.PUBLISH_QUEUE_ENTRY_NOT_FOUND, "队列记录不存在", 404)
            if entry.state != PublishQueueState.WAITING.value:
                raise _app_error(
                    ErrorCode.PUBLISH_INVALID_STATE_TRANSITION, "只有排队中的记录可以取消", 409
                )
            entry.state = PublishQueueState.CANCELED.value
            entry.finished_at = now
            entry.updated_at = now
            item = session.get(PublishItem, entry.item_id)
            if item is not None and item.status == PublishItemStatus.APPROVED.value:
                item.status = PublishItemStatus.PENDING_REVIEW.value
                item.updated_at = now
            self._refresh_task_status(session, entry.task_id, now)
            session.commit()
            return {"entry_id": entry_id, "state": entry.state}

    def task_queue(self, task_id: str) -> dict[str, Any]:
        with self._session_factory() as session:
            task = session.get(PublishTask, task_id)
            if task is None:
                raise _app_error(ErrorCode.PUBLISH_TASK_NOT_FOUND, "发种任务不存在", 404)
            entries = list(
                session.scalars(
                    select(PublishQueueEntry)
                    .where(PublishQueueEntry.task_id == task_id)
                    .order_by(PublishQueueEntry.created_at.desc())
                )
            )
            records: list[dict[str, Any]] = []
            counts = {
                "success": 0,
                "existing": 0,
                "failed": 0,
                "queued": 0,
                "publishing": 0,
                "needs_manual": 0,
            }
            for entry in entries:
                item = session.get(PublishItem, entry.item_id)
                if item is None:
                    continue
                site = session.get(Site, item.target_site_id)
                journals = list(
                    session.scalars(
                        select(PublishJournal)
                        .where(PublishJournal.item_id == item.id)
                        .order_by(PublishJournal.created_at)
                    )
                )
                needs_reconcile = self._item_needs_reconcile(session, item)
                if item.status in {
                    PublishItemStatus.SUBMITTED.value,
                    PublishItemStatus.SEEDING.value,
                }:
                    counts["success"] += 1
                elif item.reason_code == ErrorCode.PUBLISH_SITE_DUPLICATE.value:
                    counts["existing"] += 1
                elif item.status == PublishItemStatus.NEEDS_MANUAL.value:
                    counts["needs_manual"] += 1
                elif item.status == PublishItemStatus.FAILED.value:
                    counts["failed"] += 1
                elif item.status == PublishItemStatus.PUBLISHING.value:
                    counts["publishing"] += 1
                elif entry.state in {
                    PublishQueueState.WAITING.value,
                    PublishQueueState.RUNNING.value,
                }:
                    counts["queued"] += 1
                can_re_add = item.submitted_at is not None and item.status in {
                    PublishItemStatus.NEEDS_MANUAL.value,
                    PublishItemStatus.FAILED.value,
                }
                can_retry = (
                    item.status
                    in {PublishItemStatus.FAILED.value, PublishItemStatus.NEEDS_MANUAL.value}
                    and item.submitted_at is None
                    and not needs_reconcile
                )
                records.append(
                    {
                        "entry_id": entry.id,
                        "item_id": item.id,
                        "source_id": item.source_id,
                        "seed_title": self._source_title(session, item.source_id),
                        "target_site_id": item.target_site_id,
                        "target_site_name": site.name if site else item.target_site_code,
                        "item_status": item.status,
                        "state": entry.state,
                        "attempts": entry.attempts,
                        "scheduled_at": entry.scheduled_at.isoformat(),
                        "started_at": entry.started_at.isoformat() if entry.started_at else None,
                        "finished_at": entry.finished_at.isoformat() if entry.finished_at else None,
                        "remote_url": item.remote_url,
                        "seed_hash": item.seed_hash,
                        "seed_path": item.seed_path,
                        "error_code": item.reason_code,
                        "error_message": item.error_message,
                        "can_retry": can_retry,
                        "can_reconcile": needs_reconcile,
                        "can_re_add_seed": can_re_add,
                        "can_resolve_manual": item.status == PublishItemStatus.NEEDS_MANUAL.value,
                        "can_cancel": entry.state == PublishQueueState.WAITING.value,
                        "journals": [
                            {
                                "action": journal.action,
                                "result": journal.result,
                                "summary": _mask_secrets(
                                    " / ".join(
                                        part
                                        for part in (
                                            journal.request_summary,
                                            journal.response_summary,
                                        )
                                        if part
                                    )
                                ),
                                "at": journal.intent_at.isoformat(),
                                "remote_ref": journal.remote_ref,
                            }
                            for journal in journals
                        ],
                    }
                )
            return {
                "task_id": task_id,
                "task_title": task.title,
                "counts": counts,
                "records": records,
            }

    def _source_title(self, session: Session, source_id: str) -> str:
        source = session.get(PublishSource, source_id)
        return source.name if source else ""

    def _source_summary(self, session: Session, source_id: str) -> str:
        draft = session.get(PublishDraft, source_id)
        if draft and isinstance(draft.fields.get("title"), str):
            return str(draft.fields["title"])
        return self._source_title(session, source_id)

    # ------------------------------------------------------------------
    # 删除 / 统计
    # ------------------------------------------------------------------
    def delete_task(self, task_id: str, *, purge_assets: bool = False) -> dict[str, Any]:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            task = session.get(PublishTask, task_id)
            if task is None:
                raise _app_error(ErrorCode.PUBLISH_TASK_NOT_FOUND, "发种任务不存在", 404)
            items = list(session.scalars(select(PublishItem).where(PublishItem.task_id == task_id)))
            in_flight = [
                item
                for item in items
                if item.status
                in {
                    PublishItemStatus.APPROVED.value,
                    PublishItemStatus.PUBLISHING.value,
                }
            ]
            if in_flight:
                raise _app_error(
                    ErrorCode.PUBLISH_DELETE_BLOCKED,
                    "存在排队中或发布中的条目，请先在队列取消/等待完成后再删除",
                    409,
                )
            session.delete(task)
            session.commit()
            del now
        if purge_assets:
            shutil.rmtree(self._publish_root / task_id, ignore_errors=True)
        return {"task_id": task_id, "deleted_items": len(items)}

    def stats(self, *, site_id: str | None = None) -> dict[str, Any]:
        with self._session_factory() as session:
            items = list(session.scalars(select(PublishItem)))
            sites = {site.id: site.name for site in session.scalars(select(Site))}
        filtered = [item for item in items if site_id is None or item.target_site_id == site_id]
        per_site: dict[str, dict[str, Any]] = {}
        for item in filtered:
            bucket = per_site.setdefault(
                item.target_site_id,
                {
                    "site_id": item.target_site_id,
                    "site_name": sites.get(item.target_site_id, item.target_site_code),
                    "success": 0,
                    "existing": 0,
                    "failed": 0,
                    "last_submitted_at": None,
                },
            )
            if item.status in {PublishItemStatus.SUBMITTED.value, PublishItemStatus.SEEDING.value}:
                bucket["success"] += 1
                if item.submitted_at and (
                    bucket["last_submitted_at"] is None
                    or item.submitted_at.isoformat() > bucket["last_submitted_at"]
                ):
                    bucket["last_submitted_at"] = item.submitted_at.isoformat()
            elif item.status in {
                PublishItemStatus.FAILED.value,
                PublishItemStatus.NEEDS_MANUAL.value,
            }:
                bucket["failed"] += 1
        items_list = list(per_site.values())
        return {
            "total_success": sum(bucket["success"] for bucket in items_list),
            "total_failed": sum(bucket["failed"] for bucket in items_list),
            "sites": items_list,
        }


class _PublishStepError(RuntimeError):
    def __init__(self, code: ErrorCode, detail: str) -> None:
        self.code = code.value
        self.detail = detail
        super().__init__(detail)


def _safe_filename(value: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", value).strip(" .")
    return (cleaned or "torrent")[:80]


def _mask_secrets(text: str) -> str:
    masked = re.sub(r"(passkey|token|password|api_key)=([^&\s/]+)", r"\1=***", text, flags=re.I)
    return masked[:600]


# ------------------------------------------------------------------
# 资产内容读取（API 鉴权后返回截图文件）
# ------------------------------------------------------------------
def read_asset_file(service: PublishService, source_id: str, asset_id: str) -> tuple[Path, str]:
    with service._session_factory() as session:  # noqa: SLF001 - 同模块协作
        asset = session.get(PublishAsset, asset_id)
        if asset is None or asset.source_id != source_id:
            raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "素材不存在", 404)
        path = service._resolve_rel(asset.file_path)  # noqa: SLF001
    if path is None or not path.is_file():
        raise _app_error(ErrorCode.PUBLISH_SOURCE_NOT_FOUND, "素材文件不存在", 404)
    media_type = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
    return path, media_type


# ------------------------------------------------------------------
# 后台驱动
# ------------------------------------------------------------------
class PublishDriver:
    def __init__(self, service: PublishService, *, interval_seconds: float = 2.0) -> None:
        self._service = service
        self._interval = interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def start(self) -> None:
        if self._task is None:
            self._stopping = asyncio.Event()
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping.set()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self._service.process_pending()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - 驱动循环兜底
                _logger.exception("发种后台驱动执行失败")
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self._interval)
            except TimeoutError:
                continue


__all__ = [
    "AiReviseProposal",
    "CreateTaskInput",
    "DEFAULT_PUBLISH_SETTINGS",
    "PublishDriver",
    "PublishSeedError",
    "PublishService",
    "SourceInput",
    "SubmitOutcome",
    "read_asset_file",
]

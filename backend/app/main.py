import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response

from backend.app.api.ai_agent import router as ai_agent_router
from backend.app.api.auth import router as auth_router
from backend.app.api.cookiecloud import router as cookiecloud_router
from backend.app.api.cross_seeding import router as cross_seeding_router
from backend.app.api.downloaders import router as downloader_router
from backend.app.api.health import router as health_router
from backend.app.api.media_coverage import router as media_coverage_router
from backend.app.api.monitoring import router as monitoring_router
from backend.app.api.movie_dedup import router as movie_dedup_router
from backend.app.api.notifications import router as notification_router
from backend.app.api.onboarding import router as onboarding_router
from backend.app.api.publish import router as publish_router
from backend.app.api.site_assets import router as site_assets_router
from backend.app.api.sites import router as site_router
from backend.app.api.system import router as system_router
from backend.app.api.torrent_yield import router as torrent_yield_router
from backend.app.api.unpack import router as unpack_router
from backend.app.application.admin_notifications import AdminNotificationService
from backend.app.application.ai_agent import AIAgentService
from backend.app.application.ai_runtime import AIReadOnlyAgent
from backend.app.application.ai_telegram import AITelegramService
from backend.app.application.ai_telegram_driver import AITelegramDriver
from backend.app.application.ai_tools import AIToolService
from backend.app.application.auth import AuthService
from backend.app.application.backup_schedule import BackupDriver, BackupScheduleService
from backend.app.application.cookiecloud import CookieCloudService
from backend.app.application.cookiecloud_driver import CookieCloudDriver
from backend.app.application.cross_seed_index_driver import CrossSeedIndexRefreshDriver
from backend.app.application.cross_seeding import CrossSeedService
from backend.app.application.cross_seeding_driver import CrossSeedDriver
from backend.app.application.cross_seeding_index import (
    HashIndexService,
    IyuuProvider,
    load_site_api_providers,
)
from backend.app.application.cross_seeding_index_settings import (
    CrossSeedIndexSettingService,
    IndexRuntimeConfig,
)
from backend.app.application.downloaders import DownloaderService
from backend.app.application.errors import ApplicationError
from backend.app.application.media_coverage import MediaCoverageService
from backend.app.application.media_coverage_driver import MediaCoverageDriver
from backend.app.application.movie_dedup import MovieDedupService
from backend.app.application.movie_dedup_driver import MovieDedupDriver
from backend.app.application.notification_driver import NotificationDriver
from backend.app.application.notifications import NotificationService
from backend.app.application.publish import PublishDriver, PublishService
from backend.app.application.secrets import SecretStore
from backend.app.application.seeding_health import (
    SeedingHealthService,
    SeedingHealthSettings,
)
from backend.app.application.seeding_health_driver import SeedingHealthDriver
from backend.app.application.site_assets import SiteAssetsService
from backend.app.application.site_statistics_driver import SiteStatisticsDriver
from backend.app.application.sites import SiteService, sync_fixed_site_base_urls
from backend.app.application.system_health import SystemResourceSampler
from backend.app.application.system_upgrades import SystemUpgradeService
from backend.app.application.torrent_yield import TorrentYieldService
from backend.app.application.unpack_acceptance import UnpackAcceptanceScope
from backend.app.application.unpack_auxiliary import UnpackAuxiliaryStagingService
from backend.app.application.unpack_content_verification import (
    UnpackContentVerificationService,
)
from backend.app.application.unpack_definitions import UnpackDefinitionService
from backend.app.application.unpack_discovery import UnpackDiscoveryService
from backend.app.application.unpack_driver import UnpackDriver
from backend.app.application.unpack_execution_plans import UnpackExecutionPlanService
from backend.app.application.unpack_executions import UnpackExecutionQueryService
from backend.app.application.unpack_item_actions import UnpackItemActionService
from backend.app.application.unpack_item_reconcile import UnpackItemReconcileService
from backend.app.application.unpack_lifecycle import refresh_stale_review_executions
from backend.app.application.unpack_manual_candidates import UnpackManualCandidateService
from backend.app.application.unpack_manual_torrents import (
    ManualTorrentStore,
    ManualTorrentStoreError,
)
from backend.app.application.unpack_matching import UnpackMatchCoordinator
from backend.app.application.unpack_materialization import UnpackMaterializationService
from backend.app.application.unpack_monitor import UnpackMonitorService
from backend.app.application.unpack_seeding import UnpackSeedingService
from backend.app.application.unpack_source_scans import UnpackSourceScanService
from backend.app.application.unpack_template_driver import UnpackTemplateImportDriver
from backend.app.application.unpack_template_transfer import (
    UnpackTemplateTransferService,
    install_builtin_templates,
)
from backend.app.application.unpack_templates import UnpackTemplateService
from backend.app.config import AppSettings
from backend.app.infrastructure.authorized_paths import AuthorizedPathScope
from backend.app.infrastructure.http_security import TrustedProxyPolicy, apply_security_headers
from backend.app.infrastructure.runtime import RuntimeManager
from backend.app.infrastructure.safe_filesystem import SafeFilesystemGateway
from backend.app.infrastructure.site_reliability import SiteReliabilityRegistry
from backend.app.versioning import app_version

_request_logger = logging.getLogger("packbreaker.http")
_startup_logger = logging.getLogger("packbreaker.startup")
_recovery_logger = logging.getLogger("packbreaker.recovery")
_QUIET_SUCCESSFUL_GET_PATHS = frozenset(
    {
        "/api/v1/health/live",
        "/api/v1/health/ready",
        "/api/v1/notifications/inbox/unread-count",
        "/api/v1/auth/me",
    }
)

_HTTP_EXACT_RESOURCE_LABELS: dict[str, str] = {
    "/": "管理页面",
    "/api/v1/notification-channels": "通知渠道列表",
    "/api/v1/notifications/inbox/unread-count": "站内通知未读数量",
    "/api/v1/system/health": "系统健康状态",
    "/api/v1/system/logs": "运行日志列表",
    "/api/v1/downloaders": "下载器列表",
    "/api/v1/movie-dedup/jobs": "影片去重任务列表",
    "/api/v1/unpack/definitions": "数据拆包任务列表",
    "/api/v1/unpack/source-scans": "数据拆包目录扫描",
    "/api/v1/sites": "站点列表",
    "/api/v1/task-definitions": "任务定义列表",
}

_HTTP_RESOURCE_LABELS: tuple[tuple[str, str], ...] = (
    ("/api/v1/notifications/inbox", "站内通知"),
    ("/api/v1/notification-channels", "通知渠道"),
    ("/api/v1/onboarding", "新手引导"),
    ("/api/v1/system/health", "系统健康状态"),
    ("/api/v1/system/logs/export", "运行日志导出"),
    ("/api/v1/system/logs", "运行日志"),
    ("/api/v1/system/backups", "备份配置"),
    ("/api/v1/system/upgrade", "系统升级"),
    ("/api/v1/movie-dedup", "影片去重"),
    ("/api/v1/unpack", "数据拆包"),
    ("/api/v1/files/tree", "目录选择"),
    ("/api/v1/health/live", "服务存活状态"),
    ("/api/v1/health/ready", "服务就绪状态"),
    ("/api/v1/task-definitions", "任务定义"),
    ("/api/v1/tasks", "执行引擎任务"),
    ("/api/v1/downloaders", "下载器"),
    ("/api/v1/sites", "站点"),
    ("/api/v1/ai-agent", "AI 助手"),
    ("/api/v1/auth/me", "管理员会话状态"),
    ("/api/v1/auth/login", "管理员登录"),
    ("/api/v1/auth/logout", "管理员退出"),
    ("/api/v1/auth/password", "管理员密码"),
    ("/assets", "前端静态资源"),
)


def _trace_id(value: str | None) -> UUID:
    if value:
        try:
            return UUID(value)
        except ValueError:
            return uuid4()
    return uuid4()


def _http_resource_label(path: str) -> str:
    exact = _HTTP_EXACT_RESOURCE_LABELS.get(path)
    if exact is not None:
        return exact
    for prefix, label in _HTTP_RESOURCE_LABELS:
        if path == prefix or path.startswith(f"{prefix}/"):
            return label
    return f"接口 {path}"


def _http_request_message(method: str, path: str, status_code: int) -> str:
    resource = _http_resource_label(path)
    if method == "GET":
        action = f"获取{resource}"
    elif method == "DELETE":
        action = f"删除{resource}"
    elif method in {"PUT", "PATCH"}:
        action = f"更新{resource}"
    elif method == "POST" and path.endswith("/test"):
        action = f"测试{resource}连接"
    elif method == "POST" and "/actions" in path:
        action = f"执行{resource}操作"
    elif method == "POST":
        action = f"提交{resource}操作"
    else:
        action = f"{method} {resource}"
    return f"{action}{'失败' if status_code >= 400 else '完成'}"


def _should_log_http_request(method: str, path: str, status_code: int, duration_ms: float) -> bool:
    # Suppress high-frequency successful polling only. Errors and unusually
    # slow requests still produce the full trace_id and status diagnostics.
    return not (
        method == "GET"
        and path in _QUIET_SUCCESSFUL_GET_PATHS
        and 200 <= status_code < 300
        and duration_ms < 1000
    )


_DEFAULT_FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def _attach_frontend(app: FastAPI, settings: AppSettings) -> None:
    frontend_dir = settings.frontend_dir
    if frontend_dir is None:
        # 开发环境常直接用 `python -m backend.app.server` 启动，未必设置
        # PACKBREAKER_FRONTEND_DIR；仓库内已有构建产物时自动挂载，避免首页 404。
        if (
            _DEFAULT_FRONTEND_DIR.is_dir()
            and (_DEFAULT_FRONTEND_DIR / "index.html").is_file()
            and (_DEFAULT_FRONTEND_DIR / "assets").is_dir()
        ):
            frontend_dir = _DEFAULT_FRONTEND_DIR
        else:
            return

    index_path = frontend_dir / "index.html"
    assets_dir = frontend_dir / "assets"
    if not frontend_dir.is_dir() or not index_path.is_file() or not assets_dir.is_dir():
        raise ValueError("前端静态目录必须包含 index.html 与 assets 目录")

    app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")
    icons_dir = frontend_dir / "icons"
    if icons_dir.is_dir():
        app.mount("/icons", StaticFiles(directory=icons_dir), name="frontend-icons")

    @app.get("/", include_in_schema=False)
    async def frontend_index() -> FileResponse:
        return FileResponse(index_path)


def create_app(
    *,
    settings: AppSettings | None = None,
    runtime: RuntimeManager | None = None,
) -> FastAPI:
    if runtime is not None:
        resolved_settings = settings or runtime.settings
        if runtime.settings != resolved_settings:
            raise ValueError("注入的 runtime 与 settings 不一致")
        resolved_runtime = runtime
    else:
        resolved_settings = settings or AppSettings()
        resolved_runtime = RuntimeManager(resolved_settings)

    proxy_policy = TrustedProxyPolicy(resolved_settings.trusted_proxy_list)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved_runtime.start()
        app.state.runtime = resolved_runtime
        path_scope = AuthorizedPathScope.from_runtime(
            legacy_data_root=resolved_settings.data_dir,
            config_dir=resolved_settings.config_dir,
        )
        app.state.authorized_path_scope = path_scope
        # 种子暂存放在必须持久化的 config 卷：与 PUID/PGID 一致，随备份走，
        # 且不要求用户额外挂载数据卷。旧版写在 data 根下的文件启动时搬迁。
        manual_torrent_store = ManualTorrentStore(resolved_settings.resolved_torrent_store_dir)
        try:
            migrated_torrent_count = manual_torrent_store.import_legacy_directory(
                resolved_settings.data_dir / "unpack-manual-torrents"
            )
        except ManualTorrentStoreError:
            migrated_torrent_count = 0
        if migrated_torrent_count:
            _recovery_logger.warning(
                "已把 %s 个旧版种子暂存文件迁移到 config 卷", migrated_torrent_count
            )
        unpack_source_scan_service = UnpackSourceScanService(
            resolved_runtime.session_factory,
            path_scope=path_scope,
        )
        app.state.unpack_source_scan_service = unpack_source_scan_service
        acceptance_scope = UnpackAcceptanceScope(resolved_settings.config_dir)
        app.state.unpack_definition_service = UnpackDefinitionService(
            resolved_runtime.session_factory,
            data_root=resolved_settings.data_dir,
            timezone=resolved_settings.timezone,
            path_scope=path_scope,
            acceptance_scope=acceptance_scope,
            manual_torrent_store=manual_torrent_store,
        )
        unpack_discovery_service = UnpackDiscoveryService(
            resolved_runtime.session_factory,
            path_scope=path_scope,
        )
        app.state.unpack_discovery_service = unpack_discovery_service
        app.state.unpack_execution_query_service = UnpackExecutionQueryService(
            resolved_runtime.session_factory
        )
        app.state.unpack_item_action_service = UnpackItemActionService(
            resolved_runtime.session_factory
        )
        app.state.auth_service = AuthService(resolved_runtime.session_factory)
        app.state.admin_notification_service = AdminNotificationService(
            resolved_runtime.session_factory
        )
        secret_store = SecretStore(
            resolved_runtime.session_factory,
            resolved_runtime.secret_cipher,
        )
        app.state.secret_store = secret_store
        ai_agent_service = AIAgentService(resolved_runtime.session_factory, secret_store)
        ai_agent_service.ensure_default()
        app.state.ai_agent_service = ai_agent_service
        notification_service = NotificationService(resolved_runtime.session_factory, secret_store)
        app.state.notification_service = notification_service
        movie_dedup_service = MovieDedupService(
            resolved_runtime.session_factory,
            data_root=resolved_settings.data_dir,
            path_scope=path_scope,
        )
        app.state.movie_dedup_service = movie_dedup_service
        downloader_service = DownloaderService(
            resolved_runtime.session_factory,
            secret_store,
            data_root=resolved_settings.data_dir,
            transmission_torrent_dir=resolved_settings.transmission_torrent_dir,
        )
        app.state.downloader_service = downloader_service
        torrent_yield_service = TorrentYieldService(
            resolved_runtime.session_factory,
            downloader_service,
            timezone=resolved_settings.timezone,
            history_days=resolved_settings.torrent_yield_history_days,
            refresh_min_interval_seconds=(
                resolved_settings.torrent_yield_refresh_min_interval_seconds
            ),
        )
        app.state.torrent_yield_service = torrent_yield_service
        unpack_monitor_service = UnpackMonitorService(
            resolved_runtime.session_factory,
            downloader_service,
        )
        app.state.unpack_monitor_service = unpack_monitor_service
        site_reliability_registry = SiteReliabilityRegistry(
            event_sink=notification_service.record_site_reliability_event
        )
        app.state.site_reliability_registry = site_reliability_registry
        site_service = SiteService(
            resolved_runtime.session_factory,
            secret_store,
            reliability_registry=site_reliability_registry,
            acceptance_scope=acceptance_scope,
            statistics_timezone=resolved_settings.timezone,
            statistics_history_days=resolved_settings.site_statistics_history_days,
        )
        app.state.site_service = site_service
        publish_service = PublishService(
            resolved_runtime.session_factory,
            secret_store,
            data_root=resolved_settings.data_dir,
            config_root=resolved_settings.config_dir,
            downloader_service=downloader_service,
            ai_agent_service=ai_agent_service,
            path_scope=path_scope,
            local_media_roots=resolved_settings.publish_local_root_list,
        )
        app.state.publish_service = publish_service
        site_assets_service = SiteAssetsService(
            resolved_runtime.session_factory,
            timezone=resolved_settings.timezone,
        )
        app.state.site_assets_service = site_assets_service
        media_coverage_service = MediaCoverageService(
            resolved_runtime.session_factory,
            path_scope=path_scope,
            site_service=site_service,
            site_probe_enabled=resolved_settings.media_coverage_site_probe_enabled,
            site_probe_budget=resolved_settings.media_coverage_site_probe_budget,
            max_site_items=resolved_settings.media_coverage_max_site_items,
            max_movies=resolved_settings.media_coverage_max_movies,
        )
        app.state.media_coverage_service = media_coverage_service
        media_coverage_service.reconcile_stale_runs()
        media_coverage_driver = MediaCoverageDriver(
            media_coverage_service, timezone=resolved_settings.timezone
        )
        app.state.media_coverage_driver = media_coverage_driver
        env_sid_map: dict[str, str] = {}
        raw_sid_map = resolved_settings.cross_seed_iyuu_sid_map.strip()
        if raw_sid_map:
            try:
                parsed = json.loads(raw_sid_map)
            except ValueError:
                _startup_logger.warning("cross_seed_iyuu_sid_map 不是合法 JSON，已忽略")
            else:
                if isinstance(parsed, dict):
                    env_sid_map = {str(key): str(value) for key, value in parsed.items()}
        env_index_config = IndexRuntimeConfig(
            enabled=resolved_settings.cross_seed_index_enabled,
            token=(
                resolved_settings.cross_seed_iyuu_token.get_secret_value()
                if resolved_settings.cross_seed_iyuu_token is not None
                else None
            ),
            base_url=resolved_settings.cross_seed_iyuu_base_url,
            batch_size=resolved_settings.cross_seed_iyuu_batch_size,
            sid_map=env_sid_map,
        )
        hash_index_service = HashIndexService(resolved_runtime.session_factory, [])

        def _build_index_providers(config: IndexRuntimeConfig) -> list[Any]:
            providers: list[Any] = []
            if config.enabled and config.token:
                providers.append(
                    IyuuProvider(
                        config.token,
                        base_url=config.base_url,
                        batch_size=config.batch_size,
                        sid_map=config.sid_map,
                    )
                )
            if config.enabled:
                providers.extend(
                    load_site_api_providers(resolved_runtime.session_factory, secret_store)
                )
            return providers

        index_setting_service = CrossSeedIndexSettingService(
            resolved_runtime.session_factory,
            secret_store,
            provider_factory=_build_index_providers,
            index_service=hash_index_service,
            env_defaults=env_index_config,
        )
        index_setting_service.ensure_default()
        app.state.cross_seed_index_setting_service = index_setting_service
        app.state.cross_seed_index_service = hash_index_service
        index_refresh_driver = CrossSeedIndexRefreshDriver(index_setting_service)
        app.state.cross_seed_index_refresh_driver = index_refresh_driver
        index_refresh_driver.start()
        app.state.cross_seed_service = CrossSeedService(
            resolved_runtime.session_factory,
            downloader_service,
            site_service,
            path_scope=path_scope,
            sample_pieces=resolved_settings.unpack_verify_sample_pieces,
            timezone=resolved_settings.timezone,
            hash_index=hash_index_service,
            notification_service=notification_service,
        )
        unpack_template_service = UnpackTemplateService(
            resolved_runtime.session_factory,
            data_dir=resolved_settings.data_dir,
            mapping_root=resolved_settings.unpack_template_mapping_root,
        )
        app.state.unpack_template_service = unpack_template_service
        unpack_template_import_driver = UnpackTemplateImportDriver(
            unpack_template_service,
            site_service,
        )
        app.state.unpack_template_import_driver = unpack_template_import_driver
        site_statistics_driver = SiteStatisticsDriver(
            site_service,
            timezone=resolved_settings.timezone,
        )
        app.state.site_statistics_driver = site_statistics_driver
        seeding_health_settings = SeedingHealthSettings(
            interval_hours=resolved_settings.seeding_health_interval_hours,
            confirm_threshold=resolved_settings.seeding_health_confirm_threshold,
            detail_ttl_hours=resolved_settings.seeding_health_detail_ttl_hours,
            degrade_ratio=resolved_settings.seeding_health_degrade_ratio,
            tracker_batch=resolved_settings.seeding_health_tracker_batch,
            max_watches=resolved_settings.seeding_health_max_watches,
            site_probe_budget=resolved_settings.seeding_health_site_probe_budget,
            site_probe_enabled=resolved_settings.seeding_health_site_probe_enabled,
            run_timeout_seconds=resolved_settings.seeding_health_run_timeout_seconds,
        )
        seeding_health_service = SeedingHealthService(
            resolved_runtime.session_factory,
            downloader_service,
            site_service,
            settings=seeding_health_settings,
            torrent_yield_service=torrent_yield_service,
        )
        app.state.seeding_health_service = seeding_health_service
        seeding_health_driver = SeedingHealthDriver(
            seeding_health_service,
            interval_hours=resolved_settings.seeding_health_interval_hours,
            enabled=resolved_settings.seeding_health_enabled,
            startup_delay_seconds=resolved_settings.seeding_health_startup_delay_seconds,
        )
        app.state.seeding_health_driver = seeding_health_driver
        unpack_manual_candidate_service = UnpackManualCandidateService(
            resolved_runtime.session_factory,
            site_service,
            manual_torrent_store,
            fetch_timeout_seconds=resolved_settings.unpack_content_fetch_timeout_seconds,
        )
        app.state.unpack_manual_candidate_service = unpack_manual_candidate_service
        unpack_match_coordinator = UnpackMatchCoordinator(
            resolved_runtime.session_factory,
            site_service,
            max_site_concurrency=resolved_settings.unpack_match_site_concurrency,
            max_queries_per_site=resolved_settings.unpack_match_max_queries_per_site,
            max_pages_per_query=resolved_settings.unpack_match_max_pages_per_query,
            extra_exclude_names=tuple(
                value.strip().casefold()
                for value in resolved_settings.unpack_match_extra_exclude_names.split(",")
                if value.strip()
            ),
            site_timeout_seconds=resolved_settings.unpack_match_site_timeout_seconds,
            max_candidates_per_item=resolved_settings.unpack_match_candidate_limit,
        )
        app.state.unpack_match_coordinator = unpack_match_coordinator
        recovered_match_count = unpack_match_coordinator.recover_interrupted_matches()
        if recovered_match_count:
            _recovery_logger.warning(
                "已恢复上次进程中断的数据拆包匹配 item_count=%d",
                recovered_match_count,
            )
        unpack_content_verification_service = UnpackContentVerificationService(
            resolved_runtime.session_factory,
            site_service,
            path_scope=path_scope,
            fetch_timeout_seconds=resolved_settings.unpack_content_fetch_timeout_seconds,
            manual_torrent_store=manual_torrent_store,
            sample_pieces=resolved_settings.unpack_verify_sample_pieces,
        )
        app.state.unpack_content_verification_service = unpack_content_verification_service
        recovered_verification_count = (
            unpack_content_verification_service.recover_interrupted_verifications()
        )
        if recovered_verification_count:
            _recovery_logger.warning(
                "已恢复上次进程中断的数据拆包内容验证 item_count=%d",
                recovered_verification_count,
            )
        unpack_auxiliary_service = UnpackAuxiliaryStagingService(
            resolved_runtime.session_factory,
            site_service,
            downloader_service,
            path_scope=path_scope,
            fetch_timeout_seconds=resolved_settings.unpack_auxiliary_fetch_timeout_seconds,
            manual_torrent_store=manual_torrent_store,
        )
        app.state.unpack_auxiliary_service = unpack_auxiliary_service
        unpack_execution_plan_service = UnpackExecutionPlanService(
            resolved_runtime.session_factory,
            site_service,
            downloader_service,
            path_scope=path_scope,
            fetch_timeout_seconds=resolved_settings.unpack_content_fetch_timeout_seconds,
            manual_torrent_store=manual_torrent_store,
        )
        app.state.unpack_execution_plan_service = unpack_execution_plan_service
        unpack_materialization_service = UnpackMaterializationService(
            resolved_runtime.session_factory,
            data_root=resolved_settings.data_dir,
            path_scope=path_scope,
        )
        app.state.unpack_materialization_service = unpack_materialization_service
        # 旧版本把“存在未决审核”固化成不可调度的执行状态，升级后一次性重算。
        refresh_stale_review_executions(resolved_runtime.session_factory)
        if sync_fixed_site_base_urls(resolved_runtime.session_factory):
            _recovery_logger.info("站点地址已按受信任 Profile 自动同步")
        install_builtin_templates(
            resolved_runtime.session_factory,
            resolved_settings.official_template_dir,
            app_version_value=app_version(),
        )
        app.state.unpack_template_transfer_service = UnpackTemplateTransferService(
            resolved_runtime.session_factory
        )
        app.state.unpack_item_reconcile_service = UnpackItemReconcileService(
            resolved_runtime.session_factory,
            downloader_service,
            SafeFilesystemGateway(
                Path(resolved_settings.data_dir),
                path_scope=path_scope,
            ),
        )
        unpack_seeding_service = UnpackSeedingService(
            resolved_runtime.session_factory,
            site_service,
            downloader_service,
            path_scope=path_scope,
            fetch_timeout_seconds=resolved_settings.unpack_content_fetch_timeout_seconds,
            manual_torrent_store=manual_torrent_store,
        )
        app.state.unpack_seeding_service = unpack_seeding_service
        cookiecloud_service = CookieCloudService(
            resolved_runtime.session_factory,
            secret_store,
            site_service=site_service,
        )
        cookiecloud_service.ensure_default()
        app.state.cookiecloud_service = cookiecloud_service
        cookiecloud_driver = CookieCloudDriver(
            cookiecloud_service,
            interval_seconds=resolved_settings.cookiecloud_driver_interval_seconds,
            timezone=resolved_settings.timezone,
        )
        app.state.cookiecloud_driver = cookiecloud_driver
        unpack_driver = UnpackDriver(
            unpack_discovery_service,
            unpack_monitor_service,
            unpack_match_coordinator,
            unpack_content_verification_service,
            unpack_auxiliary_service,
            unpack_execution_plan_service,
            unpack_materialization_service,
            unpack_seeding_service,
            notification_service,
            interval_seconds=resolved_settings.unpack_driver_interval_seconds,
            execution_limit=resolved_settings.unpack_driver_execution_limit,
            discovery_batch_size=resolved_settings.unpack_discovery_batch_size,
            match_batch_size=resolved_settings.unpack_match_batch_size,
            content_verification_batch_size=resolved_settings.unpack_content_verify_batch_size,
            auxiliary_batch_size=resolved_settings.unpack_auxiliary_batch_size,
            execution_plan_batch_size=resolved_settings.unpack_execution_plan_batch_size,
            materialization_batch_size=resolved_settings.unpack_materialization_batch_size,
            seeding_batch_size=resolved_settings.unpack_seeding_batch_size,
        )
        app.state.unpack_driver = unpack_driver
        unpack_driver.start()
        movie_dedup_driver = MovieDedupDriver(
            movie_dedup_service,
            interval_seconds=resolved_settings.movie_dedup_driver_interval_seconds,
            job_limit=resolved_settings.movie_dedup_driver_job_limit,
            scan_batch_size=resolved_settings.movie_dedup_scan_batch_size,
            match_batch_size=resolved_settings.movie_dedup_match_batch_size,
            verify_batch_size=resolved_settings.movie_dedup_verify_batch_size,
        )
        app.state.movie_dedup_driver = movie_dedup_driver
        movie_dedup_driver.start()
        cross_seed_driver = CrossSeedDriver(
            app.state.cross_seed_service,
            interval_seconds=resolved_settings.cross_seed_driver_interval_seconds,
            run_limit=resolved_settings.cross_seed_driver_run_limit,
            schedule_limit=resolved_settings.cross_seed_schedule_limit,
            scan_limit=resolved_settings.cross_seed_scan_limit,
            stale_seconds=resolved_settings.cross_seed_driver_stale_seconds,
            catch_up_limit=resolved_settings.cross_seed_catch_up_limit,
        )
        app.state.cross_seed_driver = cross_seed_driver
        cross_seed_driver.start()
        notification_driver = NotificationDriver(
            notification_service,
            interval_seconds=resolved_settings.notification_driver_interval_seconds,
            limit=resolved_settings.notification_driver_limit,
            max_attempts=resolved_settings.notification_max_attempts,
        )
        app.state.notification_driver = notification_driver
        notification_driver.start()
        backup_schedule_service = BackupScheduleService(resolved_runtime.session_factory)
        app.state.backup_schedule_service = backup_schedule_service
        backup_driver = BackupDriver(
            backup_schedule_service,
            settings=resolved_settings,
            interval_seconds=resolved_settings.backup_driver_interval_seconds,
        )
        app.state.backup_driver = backup_driver
        system_upgrade_service = SystemUpgradeService(resolved_settings)
        app.state.system_upgrade_service = system_upgrade_service
        ai_tool_service = AIToolService(
            resolved_runtime.session_factory,
            settings=resolved_settings,
            runtime=resolved_runtime,
            site_reliability_registry=site_reliability_registry,
            unpack_definition_service=app.state.unpack_definition_service,
            unpack_execution_query_service=app.state.unpack_execution_query_service,
            downloader_service=downloader_service,
            site_service=site_service,
            system_upgrade_service=system_upgrade_service,
            unpack_driver=unpack_driver,
            notification_driver=notification_driver,
            backup_driver=backup_driver,
            help_root=Path(__file__).resolve().parents[2],
        )
        app.state.ai_tool_service = ai_tool_service
        app.state.ai_read_only_agent = AIReadOnlyAgent(ai_agent_service, ai_tool_service)
        ai_telegram_service = AITelegramService(
            resolved_runtime.session_factory,
            notification_service=notification_service,
            ai_agent_service=ai_agent_service,
            agent=app.state.ai_read_only_agent,
        )
        ai_telegram_service.ensure_default()
        app.state.ai_telegram_service = ai_telegram_service
        ai_telegram_driver = AITelegramDriver(
            ai_telegram_service,
            notification_service,
            interval_seconds=resolved_settings.ai_telegram_driver_interval_seconds,
            poll_timeout_seconds=resolved_settings.ai_telegram_poll_timeout_seconds,
            poll_limit=resolved_settings.ai_telegram_poll_limit,
            approval_service=None,
        )
        app.state.ai_telegram_driver = ai_telegram_driver
        publish_driver = PublishDriver(
            app.state.publish_service,
            interval_seconds=2.0,
        )
        app.state.publish_driver = publish_driver
        cookiecloud_driver.start()
        site_statistics_driver.start()
        media_coverage_driver.start()
        seeding_health_driver.start()
        unpack_template_import_driver.start()
        backup_driver.start()
        ai_telegram_driver.start()
        publish_driver.start()
        resource_sampler = SystemResourceSampler()
        app.state.resource_sampler = resource_sampler
        resource_sampler.start()
        try:
            yield
        finally:
            # 先停驱动再关服务：反过来的话关机窗口里驱动还能触发一次扫描，
            # 撞上已经在关闭的服务。
            await media_coverage_driver.stop()
            await index_refresh_driver.stop()
            await media_coverage_service.shutdown()
            await resource_sampler.stop()
            await publish_driver.stop()
            await ai_telegram_driver.stop()
            await backup_driver.stop()
            await site_statistics_driver.stop()
            await seeding_health_driver.stop()
            await unpack_template_import_driver.stop()
            await cookiecloud_driver.stop()
            await notification_driver.stop()
            await movie_dedup_driver.stop()
            await cross_seed_driver.stop()
            await unpack_driver.stop()
            resolved_runtime.stop()

    app = FastAPI(
        title="PackBreaker",
        version=app_version(),
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.runtime = resolved_runtime

    @app.exception_handler(ApplicationError)
    async def handle_application_error(request: Request, exc: ApplicationError) -> JSONResponse:
        trace_id = getattr(request.state, "trace_id", str(uuid4()))
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
        problem_type = exc.code.lower().replace("_", "-")
        return JSONResponse(
            status_code=exc.status,
            media_type="application/problem+json",
            headers=headers,
            content={
                "type": f"https://packbreaker.dev/problems/{problem_type}",
                "title": exc.title,
                "status": exc.status,
                "detail": exc.detail,
                "code": exc.code,
                "trace_id": trace_id,
            },
        )

    @app.middleware("http")
    async def request_context(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        started_at = time.perf_counter()
        trace_id = _trace_id(request.headers.get("X-Trace-Id"))
        request.state.trace_id = str(trace_id)
        network = proxy_policy.resolve(
            direct_host=request.client.host if request.client is not None else None,
            direct_scheme=request.url.scheme,
            forwarded_for=request.headers.get("X-Forwarded-For"),
            forwarded_proto=request.headers.get("X-Forwarded-Proto"),
        )
        request.state.client_source = network.client_source
        request.state.effective_scheme = network.scheme
        try:
            response = await call_next(request)
        except Exception:
            _request_logger.error(
                "请求处理失败",
                extra={
                    "fields": {
                        "trace_id": str(trace_id),
                        "method": request.method,
                        "path": request.url.path,
                        "client_source": network.client_source,
                        "duration_ms": round((time.perf_counter() - started_at) * 1000, 3),
                    }
                },
                exc_info=True,
            )
            raise
        response.headers["X-Trace-Id"] = str(trace_id)
        apply_security_headers(
            path=request.url.path, scheme=network.scheme, headers=response.headers
        )
        duration_ms = round((time.perf_counter() - started_at) * 1000, 3)
        if _should_log_http_request(
            request.method, request.url.path, response.status_code, duration_ms
        ):
            _request_logger.info(
                _http_request_message(request.method, request.url.path, response.status_code),
                extra={
                    "fields": {
                        "trace_id": str(trace_id),
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": response.status_code,
                        "client_source": network.client_source,
                        "duration_ms": duration_ms,
                    }
                },
            )
        return response

    app.include_router(ai_agent_router, prefix="/api/v1")
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(cookiecloud_router, prefix="/api/v1")
    app.include_router(cross_seeding_router, prefix="/api/v1")
    app.include_router(downloader_router, prefix="/api/v1")
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(movie_dedup_router, prefix="/api/v1")
    app.include_router(media_coverage_router, prefix="/api/v1")
    app.include_router(site_assets_router, prefix="/api/v1")
    app.include_router(notification_router, prefix="/api/v1")
    app.include_router(monitoring_router, prefix="/api/v1")
    app.include_router(onboarding_router, prefix="/api/v1")
    app.include_router(publish_router, prefix="/api/v1")
    app.include_router(site_router, prefix="/api/v1")
    app.include_router(system_router, prefix="/api/v1")
    app.include_router(torrent_yield_router, prefix="/api/v1")
    app.include_router(unpack_router, prefix="/api/v1")
    _attach_frontend(app, resolved_settings)
    return app


app = create_app()

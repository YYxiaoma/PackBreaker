from ipaddress import ip_network
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[2]


class AppSettings(BaseSettings):
    """只包含应用启动前必须知道的非业务配置。"""

    model_config = SettingsConfigDict(
        env_prefix="PACKBREAKER_",
        case_sensitive=False,
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)
    config_dir: Path = Path("/config")
    data_dir: Path = Path("/data")
    # 种子暂存属于应用私有状态，默认落在必须持久化的 config 卷：用户不必为它
    # 额外挂载数据卷，也不会再因为 PUID 与镜像内 /data 属主不一致而写不进去。
    torrent_store_dir: Path | None = None
    unpack_template_mapping_root: Path | None = None
    # Transmission 4.1 起 torrent-get 只返回容器内 .torrent 路径、不再返回内容。
    # 这里配置宿主侧可读的 <transmission-config>/torrents 目录（挂载或镜像），
    # 适配器就能按 hash 回读种子文件，恢复 pieces-hash 召回层。
    transmission_torrent_dir: Path | None = None
    # 镜像内置官方模板目录；可由 PACKBREAKER_OFFICIAL_TEMPLATE_DIR 覆盖。
    official_template_dir: Path = _REPO_ROOT / "resources" / "official_templates"
    # 随镜像发布的升级日志（关于页展示）；可由 PACKBREAKER_RELEASE_NOTES_PATH 覆盖。
    release_notes_path: Path = _REPO_ROOT / "resources" / "release_notes.json"
    frontend_dir: Path | None = None
    secret_key_file: Path | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_file_max_bytes: int = Field(default=2 * 1024 * 1024, ge=64 * 1024, le=64 * 1024 * 1024)
    log_file_backup_count: int = Field(default=4, ge=1, le=20)
    timezone: str = "Asia/Shanghai"
    # 站点资产趋势保留天数；曲线无法回填启用前的数据，只保留窗口内日快照。
    site_statistics_history_days: int = Field(default=90, ge=30, le=365)
    # 种子收益归因保留天数与手动刷新最小间隔。
    torrent_yield_history_days: int = Field(default=60, ge=30, le=180)
    torrent_yield_refresh_min_interval_seconds: int = Field(default=300, ge=30, le=3600)
    # 辅种覆盖率扫描：默认只做本地巡查，站点侧列表需要显式开启以控制外站请求。
    media_coverage_site_probe_enabled: bool = False
    media_coverage_site_probe_budget: int = Field(default=20, ge=1, le=200)
    media_coverage_max_site_items: int = Field(default=5000, ge=100, le=100000)
    media_coverage_max_movies: int = Field(default=100000, ge=100, le=200000)
    trusted_proxies: str = ""
    # 发种「自制发种 / 本地路径检查」允许访问的额外本地媒体根目录（逗号分隔绝对路径）。
    publish_local_roots: str = ""
    admin_username: str = "admin"
    admin_password: SecretStr | None = None
    task_driver_interval_seconds: float = Field(default=15.0, ge=1.0, le=3600.0)
    task_driver_limit: int = Field(default=100, ge=1, le=1000)
    task_driver_max_steps_per_task: int = Field(default=4, ge=1, le=16)
    task_definition_driver_interval_seconds: float = Field(default=15.0, ge=1.0, le=3600.0)
    task_definition_driver_scan_limit: int = Field(default=20, ge=1, le=500)
    task_definition_driver_retry_limit: int = Field(default=20, ge=1, le=500)
    task_definition_directory_scan_batch_size: int = Field(default=250, ge=1, le=5000)
    unpack_driver_interval_seconds: float = Field(default=2.0, ge=0.5, le=3600.0)
    unpack_driver_execution_limit: int = Field(default=20, ge=1, le=500)
    unpack_discovery_batch_size: int = Field(default=100, ge=1, le=500)
    unpack_match_batch_size: int = Field(default=20, ge=1, le=200)
    unpack_match_site_concurrency: int = Field(default=4, ge=1, le=32)
    unpack_match_max_queries_per_site: int = Field(default=8, ge=1, le=8)
    unpack_match_max_pages_per_query: int = Field(default=3, ge=1, le=5)
    unpack_match_extra_exclude_names: str = (
        "sp.,featurette,behind the scenes,making of,"
        "deleted scene,short film,bonus feature,interview"
    )
    # 站点最小请求间隔可能长达 90 秒（M-Team），这里的超时预算必须覆盖
    # 「排队等待若干次请求间隔 + 单次请求耗时」，否则会把排队误判成站点故障。
    unpack_match_site_timeout_seconds: float = Field(default=180.0, ge=1.0, le=1800.0)
    unpack_match_candidate_limit: int = Field(default=50, ge=1, le=500)
    unpack_content_verify_batch_size: int = Field(default=5, ge=1, le=100)
    # v1 torrent 抽样校验分片数：>0 时只校验首/末片与均匀间隔分片，结论记为
    # SAMPLED_VERIFIED；0 表示逐片全量校验。v2/hybrid torrent 始终全量校验。
    unpack_verify_sample_pieces: int = Field(default=24, ge=0, le=200)
    # M-Team enforces a 90-second minimum request interval. This budget must
    # include the rate-limit wait plus the bounded token/download HTTP requests.
    # 取种是「详情页 + 下载」两次请求，90 秒间隔下光间隔就要 180 秒，
    # 180 秒的旧默认值必然超时；这里放宽到覆盖两次请求与排队。
    unpack_content_fetch_timeout_seconds: float = Field(default=600.0, ge=1.0, le=1800.0)
    unpack_auxiliary_batch_size: int = Field(default=2, ge=1, le=50)
    unpack_auxiliary_fetch_timeout_seconds: float = Field(default=600.0, ge=1.0, le=1800.0)
    unpack_execution_plan_batch_size: int = Field(default=5, ge=1, le=100)
    unpack_materialization_batch_size: int = Field(default=5, ge=1, le=100)
    unpack_seeding_batch_size: int = Field(default=5, ge=1, le=100)
    movie_dedup_driver_interval_seconds: float = Field(default=2.0, ge=0.5, le=3600.0)
    movie_dedup_driver_job_limit: int = Field(default=4, ge=1, le=64)
    # 跨站辅种：执行走后台队列，driver 串行推进；stale 超时后未收尾的运行
    # 会被重新认领（候选级 journal + infohash 查重保证不重复 ADD）。
    cross_seed_driver_interval_seconds: float = Field(default=5.0, ge=0.5, le=3600.0)
    cross_seed_driver_run_limit: int = Field(default=2, ge=1, le=32)
    cross_seed_driver_stale_seconds: int = Field(default=600, ge=60, le=86400)
    cross_seed_schedule_limit: int = Field(default=10, ge=1, le=100)
    cross_seed_scan_limit: int = Field(default=1, ge=1, le=8)
    # 停机后每个 tick 全局最多补跑几条运行：重启瞬间多个任务同时到点时，
    # 避免对站点发起一波集中召回。剩余窗口下个 tick 继续。
    cross_seed_catch_up_limit: int = Field(default=4, ge=1, le=64)
    # pieces-hash 索引层：默认关闭。开启后需要配置 IYUU token；出站只发 hash，
    # 不发种子名或文件列表。
    cross_seed_index_enabled: bool = False
    cross_seed_iyuu_token: SecretStr | None = None
    cross_seed_iyuu_base_url: str = "https://2025.iyuu.cn"
    cross_seed_iyuu_batch_size: int = Field(default=200, ge=1, le=200)
    # IYUU 的 sid → 本地站点 key；留空时按 sid 小写直接匹配站点 key。
    cross_seed_iyuu_sid_map: str = ""
    movie_dedup_scan_batch_size: int = Field(default=250, ge=1, le=5000)
    movie_dedup_match_batch_size: int = Field(default=100, ge=1, le=1000)
    movie_dedup_verify_batch_size: int = Field(default=1, ge=1, le=16)
    notification_driver_interval_seconds: float = Field(default=5.0, ge=1.0, le=3600.0)
    notification_driver_limit: int = Field(default=50, ge=1, le=500)
    notification_max_attempts: int = Field(default=5, ge=1, le=20)
    ai_telegram_driver_interval_seconds: float = Field(default=1.0, ge=0.2, le=3600.0)
    # 做种健康巡查：定时读库展示，不做实时跟踪。默认 6 小时一轮。
    seeding_health_enabled: bool = True
    seeding_health_interval_hours: int = Field(default=6, ge=1, le=24)
    seeding_health_startup_delay_seconds: float = Field(default=60.0, ge=0.0, le=3600.0)
    seeding_health_run_timeout_seconds: float = Field(default=1200.0, ge=30.0, le=7200.0)
    seeding_health_confirm_threshold: int = Field(default=2, ge=1, le=10)
    seeding_health_detail_ttl_hours: int = Field(default=72, ge=1, le=336)
    seeding_health_degrade_ratio: float = Field(default=0.5, ge=0.1, le=1.0)
    seeding_health_tracker_batch: int = Field(default=50, ge=1, le=200)
    seeding_health_max_watches: int = Field(default=20000, ge=100, le=200000)
    seeding_health_site_probe_budget: int = Field(default=20, ge=1, le=2000)
    # 站点侧核对会按站点请求间隔逐个访问详情页，7k 规模的库建议按需开启。
    seeding_health_site_probe_enabled: bool = False
    ai_telegram_poll_timeout_seconds: int = Field(default=20, ge=5, le=50)
    ai_telegram_poll_limit: int = Field(default=20, ge=1, le=100)
    backup_driver_interval_seconds: float = Field(default=60.0, ge=1.0, le=3600.0)
    cookiecloud_driver_interval_seconds: float = Field(default=60.0, ge=5.0, le=3600.0)

    @field_validator("config_dir", "data_dir")
    @classmethod
    def require_absolute_directory(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("启动目录必须使用绝对路径")
        return value

    @field_validator(
        "secret_key_file",
        "frontend_dir",
        "torrent_store_dir",
        "unpack_template_mapping_root",
        "transmission_torrent_dir",
    )
    @classmethod
    def require_absolute_optional_path(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("可选启动路径必须使用绝对路径")
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("trusted_proxies")
    @classmethod
    def validate_trusted_proxies(cls, value: str) -> str:
        entries = [entry.strip() for entry in value.split(",") if entry.strip()]
        for entry in entries:
            try:
                ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError("可信代理必须使用合法 IP 或 CIDR") from exc
        return ",".join(entries)

    @field_validator("publish_local_roots")
    @classmethod
    def validate_publish_local_roots(cls, value: str) -> str:
        entries = [entry.strip() for entry in value.split(",") if entry.strip()]
        for entry in entries:
            if not Path(entry).is_absolute():
                raise ValueError("发种本地媒体目录白名单必须使用绝对路径")
        return ",".join(entries)

    @field_validator("admin_username")
    @classmethod
    def validate_admin_username(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or len(normalized) > 80:
            raise ValueError("管理员用户名不能为空且最长 80 个字符")
        if any(char in normalized for char in ("\r", "\n", "\x00")):
            raise ValueError("管理员用户名不能包含控制字符")
        return normalized

    @field_validator("admin_password")
    @classmethod
    def validate_admin_password(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        password = value.get_secret_value()
        if not 12 <= len(password) <= 256:
            raise ValueError("管理员密码长度必须在 12 到 256 个字符之间")
        return value

    @field_validator("timezone")
    @classmethod
    def require_known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("未知时区") from exc
        return value

    @property
    def database_path(self) -> Path:
        return self.config_dir / "packbreaker.db"

    @property
    def instance_lock_path(self) -> Path:
        return self.config_dir / "packbreaker.lock"

    @property
    def log_dir(self) -> Path:
        return self.config_dir / "logs"

    @property
    def updater_socket_path(self) -> Path:
        return self.config_dir / "updater" / "updater.sock"

    @property
    def updater_token_path(self) -> Path:
        return self.config_dir / "updater" / "token"

    @property
    def resolved_torrent_store_dir(self) -> Path:
        """种子暂存根；默认随 config 卷持久化，可用环境变量单独覆盖。"""

        return self.torrent_store_dir or self.config_dir / "torrents"

    @property
    def resolved_secret_key_file(self) -> Path:
        return self.secret_key_file or self.config_dir / "secret.key"

    @property
    def trusted_proxy_list(self) -> tuple[str, ...]:
        return tuple(value.strip() for value in self.trusted_proxies.split(",") if value.strip())

    @property
    def publish_local_root_list(self) -> tuple[Path, ...]:
        return tuple(Path(entry) for entry in self.publish_local_roots.split(",") if entry)

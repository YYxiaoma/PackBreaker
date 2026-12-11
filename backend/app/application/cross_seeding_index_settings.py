"""跨站辅种：索引配置（IYUU Token、分批全量刷新进度）。

这一层是「配置」与「运行」的接缝：
- 凭证只经过 ``SecretStore``，接口永远只返回 ``token_configured``；
- 配置变更后立即重建 provider，不必重启进程；
- 分批全量刷新把 ``cursor/processed/total`` 落在同一行上，重启后接着跑。

环境变量仍然是首次建配置行时的种子值（兼容已有部署），一旦落库就以库为准，
避免「界面改了、重启又被环境变量覆盖」这种最难排查的问题。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import httpx2
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.application.cross_seeding_index import (
    HashIndexProvider,
    HashIndexService,
    IyuuProvider,
)
from backend.app.application.errors import ApplicationError
from backend.app.application.secrets import SecretNotFound, SecretStore
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    CrossSeedIndexSetting,
    CrossSeedSource,
    utc_now,
)

_TOKEN_KIND = "cross_seed_iyuu_token"
_MIN_TOKEN_LENGTH = 8
_MAX_TOKEN_LENGTH = 512
_DEFAULT_BASE_URL = "https://2025.iyuu.cn"


def _invalid(detail: str) -> ApplicationError:
    return ApplicationError(
        code="CROSS_SEED_INDEX_SETTING_INVALID",
        status=422,
        title="索引配置无效",
        detail=detail,
    )


@dataclass(frozen=True, slots=True)
class IndexRuntimeConfig:
    """装配 provider 所需的运行期配置（含明文 Token，不要外传）。"""

    enabled: bool
    token: str | None
    base_url: str
    batch_size: int
    sid_map: dict[str, str]
    auto_refresh_enabled: bool = False
    refresh_interval_minutes: int = 30
    refresh_batch_size: int = 200


@dataclass(frozen=True, slots=True)
class CrossSeedIndexSettingUpdate:
    enabled: bool = False
    token_action: Literal["KEEP", "SET", "CLEAR"] = "KEEP"
    token: str | None = None
    base_url: str = _DEFAULT_BASE_URL
    batch_size: int = 200
    sid_map: dict[str, str] | None = None
    auto_refresh_enabled: bool = False
    refresh_interval_minutes: int = 30
    refresh_batch_size: int = 200


ProviderFactory = Callable[[IndexRuntimeConfig], Sequence[HashIndexProvider]]


class CrossSeedIndexSettingService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        secret_store: SecretStore,
        *,
        provider_factory: ProviderFactory,
        index_service: HashIndexService,
        env_defaults: IndexRuntimeConfig | None = None,
        iyuu_transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secrets = secret_store
        self._provider_factory = provider_factory
        self._index = index_service
        self._env_defaults = env_defaults
        # 仅测试与自检使用：生产由 httpx2 默认传输发请求
        self._iyuu_transport = iyuu_transport

    # ---------------------------------------------------------------- 读取

    def ensure_default(self) -> dict[str, Any]:
        """首次启动时用环境变量播种配置行；已存在则原样返回。"""

        with self._session_factory() as session:
            record = self._record(session)
            if record is None:
                record = self._create_from_env(session)
                session.commit()
            view = _view(record)
        # 播种后立即装配 provider：调用方不必记住「还要 reload 一次」
        self.reload_providers()
        return view

    def get(self) -> dict[str, Any]:
        with self._session_factory() as session:
            record = self._record(session)
            if record is None:
                record = self._create_from_env(session)
                session.commit()
            return _view(record)

    def runtime_config(self) -> IndexRuntimeConfig:
        with self._session_factory() as session:
            record = self._record(session)
            if record is None:
                record = self._create_from_env(session)
                session.commit()
            token = self._read_token(session, record)
            return IndexRuntimeConfig(
                enabled=bool(record.enabled),
                token=token,
                base_url=record.base_url or _DEFAULT_BASE_URL,
                batch_size=int(record.batch_size or 200),
                sid_map=_sid_map(record),
                auto_refresh_enabled=bool(record.auto_refresh_enabled),
                refresh_interval_minutes=int(record.refresh_interval_minutes or 30),
                refresh_batch_size=int(record.refresh_batch_size or 200),
            )

    # ---------------------------------------------------------------- 写入

    def update(
        self,
        change: CrossSeedIndexSettingUpdate,
        *,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        token_text = ""
        if change.token_action == "SET":
            normalized = _normalize_token(change.token)
            if normalized is None:
                raise _invalid("Token 不能为空")
            token_text = normalized
        base_url = _normalize_base_url(change.base_url)
        sid_map = _normalize_sid_map(change.sid_map or {})
        if not 1 <= int(change.batch_size) <= 200:
            raise _invalid("单批 hash 数必须在 1-200 之间")
        if not 1 <= int(change.refresh_batch_size) <= 2000:
            raise _invalid("每轮刷新 hash 数必须在 1-2000 之间")
        if not 5 <= int(change.refresh_interval_minutes) <= 1440:
            raise _invalid("自动刷新间隔必须在 5-1440 分钟之间")

        with self._session_factory() as session:
            begin_immediate_write(session)
            record = self._record_for_update(session)
            if record is None:
                record = self._create_from_env(session)
            if expected_version is not None and record.version != expected_version:
                raise ApplicationError(
                    code="CROSS_SEED_INDEX_SETTING_CONFLICT",
                    status=409,
                    title="索引配置已被修改",
                    detail="配置版本不一致，请刷新后重试",
                )
            if change.token_action == "SET":
                old_id = record.token_secret_id
                record.token_secret_id = self._secrets.put_in_session(
                    session, kind=_TOKEN_KIND, value=token_text.encode("utf-8")
                )
                if old_id:
                    self._secrets.delete_in_session(session, old_id)
            elif change.token_action == "CLEAR":
                if record.token_secret_id:
                    self._secrets.delete_in_session(session, record.token_secret_id)
                record.token_secret_id = None

            record.enabled = bool(change.enabled)
            base_url_changed = base_url != record.base_url
            record.base_url = base_url
            record.batch_size = int(change.batch_size)
            record.sid_map = sid_map
            record.auto_refresh_enabled = bool(change.auto_refresh_enabled)
            record.refresh_interval_minutes = int(change.refresh_interval_minutes)
            record.refresh_batch_size = int(change.refresh_batch_size)
            record.version += 1
            record.updated_at = utc_now()
            # 换了 Token / 地址就要重新验证：沿用旧的 OK 会骗人
            if change.token_action in ("SET", "CLEAR") or base_url_changed:
                record.connection_status = "UNTESTED"
                record.last_error_code = None
            session.commit()
            view = _view(record)

        self.reload_providers()
        return view

    def reload_providers(self) -> tuple[str, ...]:
        config = self.runtime_config()
        providers = list(self._provider_factory(config))
        self._index.set_providers(providers)
        return tuple(provider.key for provider in providers)

    # ---------------------------------------------------------------- 探测

    async def probe(
        self,
        *,
        token: str | None = None,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        """验证 Token 与地址；``token`` 为空时用已保存的凭证。"""

        draft = _normalize_token(token)
        effective_token: str | None
        if draft is not None:
            effective_token = draft
            resolved_base = _normalize_base_url(base_url or _DEFAULT_BASE_URL)
            persist = False
        else:
            config = self.runtime_config()
            effective_token = config.token
            resolved_base = _normalize_base_url(base_url or config.base_url)
            persist = True
        if not effective_token:
            raise _invalid("尚未配置 Token")

        provider = IyuuProvider(
            effective_token,
            base_url=resolved_base,
            min_interval_seconds=0.0,
            transport=self._iyuu_transport,
        )
        site_count, error_code = await provider.probe()
        now = utc_now()
        status = "OK" if error_code is None else "FAILED"
        if persist:
            with self._session_factory() as session:
                begin_immediate_write(session)
                record = self._record_for_update(session)
                if record is not None:
                    record.connection_status = status
                    record.last_test_at = now
                    record.last_error_code = error_code
                    record.updated_at = now
                    session.commit()
        return {
            "status": status,
            "tested_at": now,
            "site_count": site_count,
            "error_code": error_code,
            "base_url": resolved_base,
        }

    # ---------------------------------------------------------------- 刷新

    async def refresh_slice(self, *, batch_size: int | None = None) -> dict[str, Any]:
        """推进一片全量刷新；扫完一轮自动回到队首开始新一轮。"""

        config = self.runtime_config()
        if not self._index.enabled:
            raise _invalid("索引未启用或未配置 Token")
        size = max(1, min(int(batch_size or config.refresh_batch_size), 2000))
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            record = self._record_for_update(session)
            if record is None:
                raise _invalid("索引配置尚未初始化")
            cursor = record.refresh_cursor
            total = int(record.refresh_total or 0)
            if cursor is None:
                total = self._count_sources(session)
                record.refresh_total = total
                record.refresh_processed = 0
                record.refresh_round_started_at = now
            rows = self._source_slice(session, cursor=cursor, size=size)
            wrapped = False
            if not rows and cursor is not None:
                # 上一轮已扫到队尾：下一片从头开始，并标记轮次完成
                wrapped = True
                cursor = None
                total = self._count_sources(session)
                record.refresh_total = total
                record.refresh_processed = 0
                record.refresh_round_started_at = now
                rows = self._source_slice(session, cursor=None, size=size)
            hashes = [str(row.torrent_hash or "").strip().lower() for row in rows]
            hashes = [item for item in hashes if item]
            next_cursor: str | None = rows[-1].source_key if rows else None
            record.refresh_cursor = next_cursor
            record.refresh_processed = int(record.refresh_processed or 0) + len(rows)
            record.refresh_last_at = now
            record.updated_at = now
            session.commit()
            processed = int(record.refresh_processed)
            total = int(record.refresh_total)

        result: dict[str, Any] = await self._index.refresh(hashes, target_sites=None)
        result.update(
            {
                "cursor": next_cursor,
                "processed": processed,
                "total": total,
                "wrapped": wrapped,
                "batch_size": size,
                "refreshed_at": now,
            }
        )
        with self._session_factory() as session:
            begin_immediate_write(session)
            record = self._record_for_update(session)
            if record is not None:
                record.refresh_last_result = _slim_result(result)
                session.commit()
        return result

    # ---------------------------------------------------------------- 内部

    def _record(self, session: Session) -> CrossSeedIndexSetting | None:
        return session.get(CrossSeedIndexSetting, "default")

    def _record_for_update(self, session: Session) -> CrossSeedIndexSetting | None:
        return session.get(CrossSeedIndexSetting, "default")

    def _create_from_env(self, session: Session) -> CrossSeedIndexSetting:
        config = self._env_defaults or IndexRuntimeConfig(
            enabled=False, token=None, base_url=_DEFAULT_BASE_URL, batch_size=200, sid_map={}
        )
        now = utc_now()
        record = CrossSeedIndexSetting(
            id="default",
            enabled=bool(config.enabled),
            base_url=config.base_url or _DEFAULT_BASE_URL,
            batch_size=max(1, min(int(config.batch_size or 200), 200)),
            sid_map=dict(config.sid_map or {}),
            auto_refresh_enabled=bool(config.auto_refresh_enabled),
            refresh_interval_minutes=max(5, min(int(config.refresh_interval_minutes or 30), 1440)),
            refresh_batch_size=max(1, min(int(config.refresh_batch_size or 200), 2000)),
            refresh_last_result={},
            connection_status="UNTESTED",
            version=1,
            created_at=now,
            updated_at=now,
        )
        if config.token:
            record.token_secret_id = self._secrets.put_in_session(
                session, kind=_TOKEN_KIND, value=config.token.encode("utf-8")
            )
        session.add(record)
        session.flush()
        return record

    def _read_token(self, session: Session, record: CrossSeedIndexSetting) -> str | None:
        if not record.token_secret_id:
            return None
        try:
            raw = self._secrets.get_in_session(
                session, record.token_secret_id, expected_kind=_TOKEN_KIND
            )
        except (SecretNotFound, ValueError):
            return None
        value = raw.decode("utf-8", errors="ignore").strip()
        return value or None

    def _count_sources(self, session: Session) -> int:
        return int(
            session.scalar(
                select(func.count())
                .select_from(CrossSeedSource)
                .where(
                    CrossSeedSource.status != "IGNORED",
                    CrossSeedSource.torrent_hash.is_not(None),
                    CrossSeedSource.torrent_hash != "",
                )
            )
            or 0
        )

    def _source_slice(
        self,
        session: Session,
        *,
        cursor: str | None,
        size: int,
    ) -> list[CrossSeedSource]:
        query = (
            select(CrossSeedSource)
            .where(
                CrossSeedSource.status != "IGNORED",
                CrossSeedSource.torrent_hash.is_not(None),
                CrossSeedSource.torrent_hash != "",
            )
            .order_by(CrossSeedSource.source_key)
            .limit(size)
        )
        if cursor:
            query = query.where(CrossSeedSource.source_key > cursor)
        return list(session.scalars(query).all())


def _view(record: CrossSeedIndexSetting) -> dict[str, Any]:
    return {
        "enabled": bool(record.enabled),
        "token_configured": bool(record.token_secret_id),
        "base_url": record.base_url,
        "batch_size": int(record.batch_size),
        "sid_map": dict(record.sid_map or {}),
        "auto_refresh_enabled": bool(record.auto_refresh_enabled),
        "refresh_interval_minutes": int(record.refresh_interval_minutes),
        "refresh_batch_size": int(record.refresh_batch_size),
        "refresh_cursor": record.refresh_cursor,
        "refresh_processed": int(record.refresh_processed or 0),
        "refresh_total": int(record.refresh_total or 0),
        "refresh_round_started_at": record.refresh_round_started_at,
        "refresh_last_at": record.refresh_last_at,
        "refresh_last_result": dict(record.refresh_last_result or {}),
        "connection_status": record.connection_status,
        "last_test_at": record.last_test_at,
        "last_error_code": record.last_error_code,
        "version": int(record.version),
        "created_at": record.created_at,
        "updated_at": record.updated_at,
    }


def _slim_result(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "requested": int(result.get("requested") or 0),
        "hits": int(result.get("hits") or 0),
        "processed": int(result.get("processed") or 0),
        "total": int(result.get("total") or 0),
        "wrapped": bool(result.get("wrapped")),
        "providers": {key: dict(value) for key, value in (result.get("providers") or {}).items()},
    }


def _normalize_token(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    if len(text) < _MIN_TOKEN_LENGTH or len(text) > _MAX_TOKEN_LENGTH:
        raise _invalid("Token 长度必须在 8-512 之间")
    if any(ch.isspace() for ch in text):
        raise _invalid("Token 不能包含空白字符")
    return text


def _normalize_base_url(value: str) -> str:
    text = (value or "").strip().rstrip("/")
    if not text:
        return _DEFAULT_BASE_URL
    if not text.startswith("https://"):
        raise _invalid("索引地址必须是 HTTPS")
    return text


def _normalize_sid_map(raw: Mapping[Any, Any]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for key, value in raw.items():
        sid = str(key).strip()
        site_key = str(value).strip().lower()
        if not sid or not site_key:
            continue
        if not sid.isdigit():
            raise _invalid("sid 必须是数字站点 id")
        normalized[sid] = site_key
    return normalized


def _sid_map(record: CrossSeedIndexSetting) -> dict[str, str]:
    raw = record.sid_map or {}
    return {str(key): str(value) for key, value in raw.items()}


def refresh_due(config: IndexRuntimeConfig, *, last_at: datetime | None, now: datetime) -> bool:
    """自动刷新的节流判断：间隔从上一片结束时刻算起。"""

    if not config.enabled or not config.auto_refresh_enabled:
        return False
    if last_at is None:
        return True
    return now - last_at >= timedelta(minutes=max(5, int(config.refresh_interval_minutes)))

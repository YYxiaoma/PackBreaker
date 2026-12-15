"""跨站辅种：索引配置（Token 管理 + 分批全量刷新）。

覆盖配置单例的播种、Token 轮换与清除、探测（草稿/已保存）、批量参数校验，
以及 cursor 驱动的分片刷新与「扫到队尾自动开新一轮」。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from sqlalchemy import select

from backend.app.application.cross_seeding_index import (
    HashIndexService,
    IyuuProvider,
    ProviderLookup,
)
from backend.app.application.cross_seeding_index_settings import (
    CrossSeedIndexSettingService,
    CrossSeedIndexSettingUpdate,
    IndexRuntimeConfig,
)
from backend.app.application.errors import ApplicationError
from backend.app.application.secrets import SecretStore
from backend.app.domain.cross_seeding_index import PiecesHashIndexError
from backend.app.infrastructure.persistence.base import Base
from backend.app.infrastructure.persistence.database import (
    create_session_factory,
    create_sqlite_engine,
)
from backend.app.infrastructure.persistence.models import (
    CrossSeedSource,
    SecretRecord,
)
from backend.app.infrastructure.security import SecretCipher

_SOURCES = [
    ("src-1", "aa" * 20),
    ("src-2", "bb" * 20),
    ("src-3", "cc" * 20),
]


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


class _RecordingProvider:
    key = "recording"
    batch_size = 200

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def lookup(self, hashes: Any) -> ProviderLookup:
        self.calls.append(list(hashes))
        return ProviderLookup(hits=())


def _service(
    tmp_path: Path,
    *,
    env_defaults: IndexRuntimeConfig | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> tuple[CrossSeedIndexSettingService, HashIndexService]:
    engine = create_sqlite_engine(tmp_path / "index-setting.db")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    index = HashIndexService(factory, [])
    service = CrossSeedIndexSettingService(
        factory,
        SecretStore(factory, SecretCipher(b"0" * 32)),
        provider_factory=lambda config: (
            [IyuuProvider(config.token, min_interval_seconds=0)] if config.token else []
        ),
        index_service=index,
        env_defaults=env_defaults,
        iyuu_transport=transport,
    )
    return service, index


def _sites_transport(status: int = 200) -> httpx2.MockTransport:
    body = {"code": 0, "data": {"count": 2, "sites": [{"id": 1, "site": "mteam"}]}}

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/reseed/sites"
        if status != 200:
            return httpx2.Response(status, json={"code": status, "msg": "token invalid"})
        return httpx2.Response(200, json=body)

    return httpx2.MockTransport(handler)


def _seed_sources(factory: Any) -> None:
    with factory() as session:
        for key, torrent_hash in _SOURCES:
            session.add(
                CrossSeedSource(
                    source_key=key,
                    downloader_id="downloader-1",
                    downloader_name="QB",
                    torrent_hash=torrent_hash,
                    name=key,
                    size_bytes=1024,
                    save_path=f"/data/{key}",
                    strategies=[],
                    seeded_sites=[],
                    status="SCANNED",
                    member_count=1,
                    fingerprint={},
                )
            )
        session.commit()


def test_ensure_default_seeds_from_env_without_leaking_token(tmp_path: Path) -> None:
    service, index = _service(
        tmp_path,
        env_defaults=IndexRuntimeConfig(
            enabled=True,
            token="IYUU-ENV-TOKEN",
            base_url="https://2025.iyuu.cn",
            batch_size=200,
            sid_map={"1": "mteam"},
        ),
    )

    view = service.ensure_default()
    assert view["enabled"] is True
    assert view["token_configured"] is True
    assert view["sid_map"] == {"1": "mteam"}
    # 视图里绝不能出现明文
    assert "IYUU-ENV-TOKEN" not in json.dumps(view, default=str)

    # 播种后 provider 立刻生效
    assert index.enabled is True
    assert index.provider_keys == ("iyuu",)


def test_ensure_default_is_idempotent(tmp_path: Path) -> None:
    service, _index = _service(
        tmp_path,
        env_defaults=IndexRuntimeConfig(
            enabled=True,
            token="IYUU-ENV-TOKEN",
            base_url="https://x.test",
            batch_size=50,
            sid_map={},
        ),
    )
    first = service.ensure_default()
    second = service.ensure_default()
    assert first["version"] == second["version"]
    assert second["batch_size"] == 50


def test_update_rotates_token_and_resets_connection_status(tmp_path: Path) -> None:
    service, _index = _service(tmp_path)
    initial = service.ensure_default()
    assert initial["token_configured"] is False

    saved = service.update(
        CrossSeedIndexSettingUpdate(
            enabled=True,
            token_action="SET",
            token="  IYUU-NEW-TOKEN  ",
            base_url="https://2025.iyuu.cn/",
            batch_size=100,
            sid_map={" 12 ": " MTeam "},
            auto_refresh_enabled=True,
            refresh_interval_minutes=60,
            refresh_batch_size=50,
        )
    )
    assert saved["token_configured"] is True
    assert saved["enabled"] is True
    assert saved["batch_size"] == 100
    assert saved["sid_map"] == {"12": "mteam"}
    assert saved["connection_status"] == "UNTESTED"
    assert saved["version"] == initial["version"] + 1

    cleared = service.update(
        CrossSeedIndexSettingUpdate(
            enabled=False, token_action="CLEAR", base_url="https://2025.iyuu.cn"
        )
    )
    assert cleared["token_configured"] is False

    with service._session_factory() as session:  # noqa: SLF001 - 断言密文已被清理
        assert session.scalars(select(SecretRecord)).all() == []


def test_update_rejects_invalid_parameters(tmp_path: Path) -> None:
    service, _index = _service(tmp_path)
    service.ensure_default()
    with pytest.raises(ApplicationError) as exc:
        service.update(
            CrossSeedIndexSettingUpdate(
                token_action="SET", token="tok", base_url="https://2025.iyuu.cn"
            )
        )
    assert exc.value.code == "CROSS_SEED_INDEX_SETTING_INVALID"

    with pytest.raises(ApplicationError):
        service.update(
            CrossSeedIndexSettingUpdate(
                token_action="SET", token="a-long-enough-token", base_url="http://insecure.test"
            )
        )
    with pytest.raises(ApplicationError):
        service.update(
            CrossSeedIndexSettingUpdate(
                token_action="SET",
                token="a-long-enough-token",
                base_url="https://2025.iyuu.cn",
                batch_size=500,
            )
        )
    with pytest.raises(ApplicationError):
        service.update(
            CrossSeedIndexSettingUpdate(
                token_action="SET",
                token="a-long-enough-token",
                base_url="https://2025.iyuu.cn",
                sid_map={"not-a-sid": "mteam"},
            )
        )


def test_update_rejects_stale_version(tmp_path: Path) -> None:
    service, _index = _service(tmp_path)
    view = service.ensure_default()
    with pytest.raises(ApplicationError) as exc:
        service.update(
            CrossSeedIndexSettingUpdate(
                enabled=True,
                token_action="SET",
                token="a-long-enough-token",
                base_url="https://2025.iyuu.cn",
            ),
            expected_version=view["version"] + 5,
        )
    assert exc.value.code == "CROSS_SEED_INDEX_SETTING_CONFLICT"


def test_probe_with_draft_token_does_not_persist(tmp_path: Path) -> None:
    service, _index = _service(tmp_path, transport=_sites_transport())
    service.ensure_default()

    result = _run(service.probe(token="draft-token-value", base_url="https://2025.iyuu.cn"))

    assert result["status"] == "OK"
    assert result["site_count"] == 1
    assert result["error_code"] is None
    assert service.get()["connection_status"] == "UNTESTED"


def test_probe_saved_token_records_failure_code(tmp_path: Path) -> None:
    service, _index = _service(tmp_path, transport=_sites_transport(status=401))
    service.update(
        CrossSeedIndexSettingUpdate(
            enabled=True,
            token_action="SET",
            token="a-long-enough-token",
            base_url="https://2025.iyuu.cn",
        )
    )

    result = _run(service.probe())
    assert result["status"] == "FAILED"
    assert result["error_code"] == PiecesHashIndexError.TOKEN_INVALID.value

    view = service.get()
    assert view["connection_status"] == "FAILED"
    assert view["last_error_code"] == PiecesHashIndexError.TOKEN_INVALID.value


def test_probe_without_token_is_rejected(tmp_path: Path) -> None:
    service, _index = _service(tmp_path)
    service.ensure_default()
    with pytest.raises(ApplicationError):
        _run(service.probe())


def test_refresh_slice_advances_cursor_then_starts_new_round(tmp_path: Path) -> None:
    service, index = _service(
        tmp_path,
        env_defaults=IndexRuntimeConfig(
            enabled=True,
            token="a-long-enough-token",
            base_url="https://2025.iyuu.cn",
            batch_size=200,
            sid_map={},
        ),
    )
    service.ensure_default()
    _seed_sources(service._session_factory)

    recorder = _RecordingProvider()
    index.set_providers([recorder])

    first = _run(service.refresh_slice(batch_size=2))
    assert first["processed"] == 2
    assert first["total"] == 3
    assert first["wrapped"] is False
    assert recorder.calls == [["aa" * 20, "bb" * 20]]

    second = _run(service.refresh_slice(batch_size=2))
    assert second["processed"] == 3
    assert recorder.calls[-1] == ["cc" * 20]

    third = _run(service.refresh_slice(batch_size=2))
    assert third["wrapped"] is True
    assert third["processed"] == 2
    assert third["total"] == 3


def test_refresh_slice_requires_enabled_index(tmp_path: Path) -> None:
    service, _index = _service(tmp_path)
    service.ensure_default()
    with pytest.raises(ApplicationError):
        _run(service.refresh_slice(batch_size=10))


def test_refresh_slice_persists_progress_across_instances(tmp_path: Path) -> None:
    service, index = _service(
        tmp_path,
        env_defaults=IndexRuntimeConfig(
            enabled=True,
            token="a-long-enough-token",
            base_url="https://2025.iyuu.cn",
            batch_size=200,
            sid_map={},
        ),
    )
    service.ensure_default()
    _seed_sources(service._session_factory)
    index.set_providers([_RecordingProvider()])
    _run(service.refresh_slice(batch_size=2))

    # 新实例（等价于进程重启）必须从 cursor 续跑
    restarted, index2 = _service(
        tmp_path,
        env_defaults=IndexRuntimeConfig(
            enabled=True,
            token="a-long-enough-token",
            base_url="https://2025.iyuu.cn",
            batch_size=200,
            sid_map={},
        ),
    )
    view = restarted.get()
    assert view["refresh_cursor"] == "src-2"
    assert view["refresh_processed"] == 2

    recorder = _RecordingProvider()
    index2.set_providers([recorder])
    result = _run(restarted.refresh_slice(batch_size=2))
    assert recorder.calls == [["cc" * 20]]
    assert result["processed"] == 3

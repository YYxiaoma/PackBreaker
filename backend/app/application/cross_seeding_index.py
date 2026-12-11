"""跨站辅种：pieces-hash 索引（IYUU 批量接口）。

关键词搜索在「1000+ 源 × 单站几十秒」的量级下不可行，索引层把查询合并成
批量请求。IYUU 的对外查询键是**源种子的 info hash**：内部按内容指纹匹配到
其它站点的种子，返回「站点 sid + 站内种子 id」。因此这里存的是 ``source_hash``
（源 infohash），不是种子里的 pieces hash。

它只解决召回，不解决信任：命中后仍要取种做 Piece/文件校验，校验不符要把
命中标成 ``INVALID``。

隐私边界：出站只发 info hash 与凭证，不发种子名、路径或文件列表；凭证只从
配置/``SecretStore`` 取，且不进日志。请求固定 HTTPS 主机、不跟随重定向，
避免 Token 被带到别的主机。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

import httpx2
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.domain.cross_seeding import normalize_hash, normalize_site_key
from backend.app.domain.cross_seeding_index import (
    HashHit,
    HashHitState,
    PiecesHashIndexError,
)
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    CrossSeedHashHit,
    CrossSeedHashQuery,
    CrossSeedIndexProvider,
    CrossSeedSource,
    Site,
    new_uuid,
    utc_now,
)

logger = logging.getLogger("packbreaker.cross_seeding_index")

_IYUU_DEFAULT_BASE = "https://2025.iyuu.cn"
# IYUU 的站点标识与本地站点键并不总是一致（pter/m-team 是实测值）。
# 只映射本地确实存在且启用的站点；映射不到的仍按原样保留，由 allowed_sites 过滤。
_IYUU_SITE_ALIASES: dict[str, str] = {
    "pter": "pterclub",
    "m-team": "mteam",
}

_IYUU_MAX_BATCH = 200
_SITE_API_MAX_BATCH = 100
_IYUU_DEFAULT_TIMEOUT = 30.0
# 与现行 IYUUPlus 客户端保持一致的版本号，服务端会校验
_IYUU_CLIENT_VERSION = "8.3.24"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_HIT_TTL = timedelta(days=7)
# 负缓存只保留 1 天：站点新发种子的可能性比「永远没有」更高
_MISS_TTL = timedelta(hours=24)
_INVALID_TTL = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class ProviderLookup:
    """一批查询的结果；``error_code`` 非空表示这一批整体失败。"""

    hits: tuple[HashHit, ...]
    error_code: str | None = None
    http_status: int | None = None
    retry_after_seconds: int | None = None


class HashIndexProvider(Protocol):
    """索引供给方契约；实现方只管「一批 infohash 换一批命中」。"""

    key: str
    batch_size: int

    async def lookup(self, hashes: Sequence[str]) -> ProviderLookup: ...


def _chunks(items: Sequence[str], size: int) -> list[list[str]]:
    step = max(1, int(size))
    return [list(items[index : index + step]) for index in range(0, len(items), step)]


def _retry_after_seconds(response: httpx2.Response) -> int | None:
    value = (response.headers.get("retry-after") or "").strip()
    try:
        delay = int(float(value))
    except (TypeError, ValueError):
        delay = 0
    if delay > 0:
        return min(delay, 86_400)
    reset = (response.headers.get("x-ratelimit-reset") or "").strip()
    try:
        target = int(float(reset))
    except (TypeError, ValueError):
        return None
    if target > 1_000_000_000:
        remaining = target - int(time.time())
        return min(max(remaining, 1), 86_400)
    return min(max(target, 1), 86_400) if target > 0 else None


class IyuuProvider:
    """IYUU 聚合索引：一次最多 200 个 infohash。

    查询前必须先拿 ``sid_sha1``（先用 sid 列表调 reportExisting，7 天有效），
    否则服务端会回「站点哈希值 require」。``sid`` 是数字站点 id，需要经
    ``/reseed/sites`` 的站点列表或显式 ``sid_map`` 映射成本地站点 key；
    映射不到的命中直接丢弃，宁可不命中也不把种子安到错误站点上。
    """

    key = "iyuu"

    def __init__(
        self,
        token: str,
        *,
        base_url: str = _IYUU_DEFAULT_BASE,
        batch_size: int = _IYUU_MAX_BATCH,
        sid_sha1: str | None = None,
        sid_map: dict[str, str] | None = None,
        site_aliases: Mapping[str, str] | None = None,
        allowed_sites: Sequence[str] | None = None,
        timeout_seconds: float = _IYUU_DEFAULT_TIMEOUT,
        min_interval_seconds: float = 3.0,
        version: str = _IYUU_CLIENT_VERSION,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        token = (token or "").strip()
        if not token:
            raise ValueError("IYUU token 不能为空")
        self._token = token
        self._base_url = base_url.rstrip("/")
        self.batch_size = max(1, min(int(batch_size), _IYUU_MAX_BATCH))
        self._sid_sha1 = sid_sha1
        self._sid_map = {
            str(key).strip(): normalize_site_key(value) for key, value in (sid_map or {}).items()
        }
        self._site_aliases = {
            normalize_site_key(key): normalize_site_key(value)
            for key, value in (site_aliases or _IYUU_SITE_ALIASES).items()
            if normalize_site_key(key) and normalize_site_key(value)
        }
        self._allowed_sites = (
            {normalize_site_key(item) for item in allowed_sites if str(item).strip()}
            if allowed_sites
            else None
        )
        self._timeout_seconds = timeout_seconds
        self._min_interval = max(0.0, float(min_interval_seconds))
        self._version = version
        self._transport = transport
        self._sid_names: dict[str, str] = {}
        self._last_request_at = 0.0

    def _client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_seconds,
            # 固定主机 + 不跟随重定向：避免 Token 被带到第三方主机
            follow_redirects=False,
            transport=self._transport,
        )

    async def _throttle(self) -> None:
        """IYUU 对连续请求很敏感，两次请求之间强制留出间隔。"""

        if self._min_interval > 0:
            wait = self._min_interval - (time.monotonic() - self._last_request_at)
            if wait > 0:
                await asyncio.sleep(wait)
        self._last_request_at = time.monotonic()

    def _site_key_for(self, sid: Any) -> str | None:
        raw = str(sid).strip()
        if not raw:
            return None
        resolved = self._sid_map.get(raw) or self._sid_names.get(raw)
        if not resolved:
            # 兼容 sid 直接就是站点 key 的供给方（例如站点侧开放接口）
            resolved = normalize_site_key(raw)
        if not resolved:
            return None
        resolved = self._site_aliases.get(resolved, resolved)
        if self._allowed_sites is not None and resolved not in self._allowed_sites:
            return None
        return resolved

    async def list_sites(self) -> dict[str, str]:
        """返回 ``{sid: 站点 key}``；失败返回空 dict。"""

        if self._sid_names:
            return dict(self._sid_names)
        names, _error = await self._request_sites()
        if names:
            self._sid_names = names
        return dict(names)

    async def probe(self) -> tuple[int, str | None]:
        """验证 Token 与地址：返回 ``(站点数, 错误码)``。"""

        names, error_code = await self._request_sites()
        if error_code is None:
            self._sid_names = names
            return len(names), None
        return 0, error_code

    async def _request_sites(self) -> tuple[dict[str, str], str | None]:
        await self._throttle()
        try:
            async with self._client() as client:
                response = await client.get(
                    "/reseed/sites",
                    headers={"Token": self._token, "Accept": "application/json"},
                )
        except httpx2.HTTPError as exc:
            logger.warning("IYUU 站点列表获取失败 error_type=%s", type(exc).__name__)
            return {}, PiecesHashIndexError.UNAVAILABLE.value
        if response.status_code in (401, 403):
            return {}, PiecesHashIndexError.TOKEN_INVALID.value
        if response.status_code == 429:
            return {}, PiecesHashIndexError.RATE_LIMITED.value
        if response.status_code >= 300:
            return {}, PiecesHashIndexError.UNAVAILABLE.value
        try:
            body = response.json()
        except ValueError:
            return {}, PiecesHashIndexError.UNAVAILABLE.value
        code = body.get("code") if isinstance(body, dict) else None
        if code not in (0, 200, "0", "200"):
            message = str(body.get("msg") or "") if isinstance(body, dict) else ""
            if "token" in message.lower():
                return {}, PiecesHashIndexError.TOKEN_INVALID.value
            return {}, PiecesHashIndexError.UNAVAILABLE.value
        data = body.get("data") if isinstance(body, dict) else None
        sites = data.get("sites") if isinstance(data, dict) else None
        if not isinstance(sites, list):
            return {}, PiecesHashIndexError.UNAVAILABLE.value
        names: dict[str, str] = {}
        for item in sites:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            site_key = normalize_site_key(item.get("site"))
            if sid and site_key:
                names[sid] = site_key
        if not names:
            return {}, PiecesHashIndexError.UNAVAILABLE.value
        return names, None

    async def report_sites(self, sids: Sequence[int]) -> tuple[str | None, str | None]:
        """用 sid 列表换 ``sid_sha1``；返回 ``(值, 错误码)``。"""

        values = sorted({int(item) for item in sids if int(item) > 0})
        if not values:
            return None, PiecesHashIndexError.SID_UNRESOLVED.value
        await self._throttle()
        try:
            async with self._client() as client:
                response = await client.post(
                    "/reseed/sites/reportExisting",
                    headers={"Token": self._token, "Accept": "application/json"},
                    json={"sid_list": values},
                )
        except httpx2.HTTPError as exc:
            logger.warning("IYUU sid_sha1 获取失败 error_type=%s", type(exc).__name__)
            return None, PiecesHashIndexError.UNAVAILABLE.value
        if response.status_code in (401, 403):
            return None, PiecesHashIndexError.TOKEN_INVALID.value
        if response.status_code == 429:
            return None, PiecesHashIndexError.RATE_LIMITED.value
        if response.status_code >= 300:
            return None, PiecesHashIndexError.UNAVAILABLE.value
        try:
            payload = response.json()
        except ValueError:
            return None, PiecesHashIndexError.UNAVAILABLE.value
        code = payload.get("code") if isinstance(payload, dict) else None
        if code not in (0, 200, "0", "200"):
            message = str(payload.get("msg") or "") if isinstance(payload, dict) else ""
            if "token" in message.lower():
                return None, PiecesHashIndexError.TOKEN_INVALID.value
            return None, PiecesHashIndexError.UNAVAILABLE.value
        data = payload.get("data") if isinstance(payload, dict) else None
        value = data.get("sid_sha1") if isinstance(data, dict) else None
        if isinstance(value, str) and value:
            self._sid_sha1 = value
            return value, None
        return None, PiecesHashIndexError.UNAVAILABLE.value

    async def ensure_ready(self) -> tuple[str | None, str | None]:
        """确保有 ``sid_sha1``；返回 ``(值, 错误码)``。"""

        if self._sid_sha1:
            return self._sid_sha1, None
        if self._sid_map:
            sids = [int(key) for key in self._sid_map if str(key).isdigit()]
        else:
            names = await self.list_sites()
            if not names:
                return None, PiecesHashIndexError.UNAVAILABLE.value
            sids = [
                int(sid)
                for sid, site_key in names.items()
                if sid.isdigit()
                and (self._allowed_sites is None or site_key in self._allowed_sites)
            ]
        if not sids:
            return None, PiecesHashIndexError.SID_UNRESOLVED.value
        return await self.report_sites(sids)

    async def lookup(self, hashes: Sequence[str]) -> ProviderLookup:
        sid_sha1, ready_error = await self.ensure_ready()
        if not sid_sha1:
            return ProviderLookup(hits=(), error_code=ready_error)

        normalized = [item for item in (normalize_hash(value) for value in hashes) if item]
        batch = sorted(set(normalized))[: self.batch_size]
        if not batch:
            return ProviderLookup(hits=())
        form: dict[str, str] = {
            "hash": json.dumps(batch, separators=(",", ":")),
            "sid_sha1": sid_sha1,
            "timestamp": str(int(time.time())),
            "version": self._version,
        }
        await self._throttle()
        try:
            async with self._client() as client:
                response = await client.post(
                    "/reseed/index/index",
                    headers={"Token": self._token, "Accept": "application/json"},
                    data=form,
                )
        except httpx2.HTTPError as exc:
            # 只暴露异常类型，异常消息里可能带 URL 参数
            logger.warning("IYUU 索引请求失败 error_type=%s", type(exc).__name__)
            return ProviderLookup(hits=(), error_code=PiecesHashIndexError.UNAVAILABLE.value)

        if response.status_code in (401, 403):
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.TOKEN_INVALID.value,
                http_status=response.status_code,
            )
        if response.status_code == 429:
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.RATE_LIMITED.value,
                http_status=429,
                retry_after_seconds=_retry_after_seconds(response),
            )
        if response.status_code >= 300:
            # 3xx 也算失败：不跟随重定向是有意为之，拿不到正文就不能当成功
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.UNAVAILABLE.value,
                http_status=response.status_code,
            )
        if len(response.content) > _MAX_RESPONSE_BYTES:
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.UNAVAILABLE.value,
                http_status=response.status_code,
            )
        try:
            body = response.json()
        except ValueError:
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.UNAVAILABLE.value,
                http_status=response.status_code,
            )
        code = body.get("code") if isinstance(body, dict) else None
        if code not in (0, 200, "0", "200"):
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.UNAVAILABLE.value,
                http_status=response.status_code,
            )
        return ProviderLookup(hits=self._parse(body), http_status=response.status_code)

    def _parse(self, body: Any) -> tuple[HashHit, ...]:
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, list):
            entries: Any = data
        elif isinstance(data, dict):
            # 兼容以 hash 为 key 的旧格式
            entries = [
                {**value, "hash": key} for key, value in data.items() if isinstance(value, dict)
            ]
        else:
            return ()
        hits: list[HashHit] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            source_hash = normalize_hash(entry.get("hash"))
            if not source_hash:
                continue
            torrents = entry.get("torrent")
            if not isinstance(torrents, list):
                continue
            for item in torrents:
                if not isinstance(item, dict):
                    continue
                site_key = self._site_key_for(item.get("sid"))
                torrent_id = str(item.get("torrent_id") or "").strip()
                if not site_key or not torrent_id:
                    continue
                info_hash = normalize_hash(item.get("info_hash")) or None
                hits.append(
                    HashHit(
                        source_hash=source_hash,
                        site_key=site_key,
                        remote_torrent_id=torrent_id,
                        info_hash=info_hash,
                        provider_key=self.key,
                    )
                )
        return tuple(hits)


class SiteApiProvider:
    """站点侧开放接口：一个站点一个 provider。

    已实测两种真实契约，必须按 ``api_style`` 显式选择，不做隐式猜测：

    - ``NEXUSPHP``（NexusPHP 1.8.5+，HDTime 实测通过）：
      ``POST {api_path}?passkey=<32位passkey>``，body ``{"pieces_hash": [hash, ...]}``，
      响应 ``{"ret": 0, "data": {"<hash>": <torrent_id>}}``。Cookie 负责网页会话，
      passkey 负责 API 鉴权；未命中不出现在 data 里。
    - ``YEMAPT``（YemaPT 官方 OpenAPI）：
      ``POST {api_path}``，Header ``Authorization: <API AuthKey>``（不加 Bearer），
      body ``{"piecesHashList": [hash, ...]}``，
      响应 ``{"success": true, "data": {"<hash>": <torrent_id>}}``。

    两者都以「hash → 站内种子 id」为结果；命中只是线索，仍要过 Piece/文件门禁。
    """

    def __init__(
        self,
        *,
        site_key: str,
        base_url: str,
        api_path: str,
        credential: str,
        credential_kind: str = "API_KEY",
        api_style: str = "NEXUSPHP",
        passkey: str | None = None,
        provider_key: str | None = None,
        hash_map: Mapping[str, str] | None = None,
        batch_size: int = _SITE_API_MAX_BATCH,
        timeout_seconds: float = _IYUU_DEFAULT_TIMEOUT,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        key = normalize_site_key(provider_key or site_key)
        if not key:
            raise ValueError("site_key 不能为空")
        if not (api_path or "").strip():
            raise ValueError("api_path 不能为空")
        if not (credential or "").strip():
            raise ValueError("站点凭据不能为空")
        style = (api_style or "").strip().upper()
        if style not in ("NEXUSPHP", "YEMAPT"):
            raise ValueError("api_style 只能是 NEXUSPHP 或 YEMAPT")
        self._style = style
        self._passkey = (passkey or "").strip()
        if style == "NEXUSPHP" and not self._passkey:
            raise ValueError("NexusPHP 索引需要 passkey")
        self.key = key
        self._site_key = key
        # 索引层统一用 info hash 作为 source_hash，但站点开放接口查 pieces hash。
        # 这里做双向映射：info hash -> pieces hash（出站），pieces hash -> info hash（回写）。
        self._hash_map = {
            normalize_hash(k): normalize_hash(v)
            for k, v in (hash_map or {}).items()
            if normalize_hash(k) and normalize_hash(v)
        }
        self._reverse_hash = {value: key for key, value in self._hash_map.items()}
        self._base_url = (base_url or "").rstrip("/")
        self._api_path = "/" + api_path.strip().lstrip("/")
        self._credential = credential.strip()
        self._credential_kind = credential_kind.upper()
        self.batch_size = max(1, min(int(batch_size), _SITE_API_MAX_BATCH))
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def _client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout_seconds,
            follow_redirects=False,
            transport=self._transport,
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._style == "YEMAPT":
            # YemaPT 明确要求 API AuthKey，且不能加 Bearer 前缀
            headers["Authorization"] = self._credential
        elif self._credential_kind == "COOKIE":
            headers["Cookie"] = self._credential
        else:
            headers["Authorization"] = self._credential
        return headers

    def _request(self, batch: Sequence[str]) -> dict[str, Any]:
        if self._style == "NEXUSPHP":
            return {"params": {"passkey": self._passkey}, "json": {"pieces_hash": list(batch)}}
        return {"json": {"piecesHashList": list(batch)}}

    async def lookup(self, hashes: Sequence[str]) -> ProviderLookup:
        info_hashes = sorted({item for item in (normalize_hash(v) for v in hashes) if item})[
            : self.batch_size
        ]
        if not info_hashes:
            return ProviderLookup(hits=())
        to_query = self._hash_map or {item: item for item in info_hashes}
        batch = sorted({to_query[item] for item in info_hashes if item in to_query})
        if not batch:
            return ProviderLookup(hits=())
        try:
            async with self._client() as client:
                response = await client.post(
                    self._api_path, headers=self._headers(), **self._request(batch)
                )
        except httpx2.HTTPError as exc:
            logger.warning(
                "站点索引请求失败 site=%s error_type=%s", self._site_key, type(exc).__name__
            )
            return ProviderLookup(hits=(), error_code=PiecesHashIndexError.UNAVAILABLE.value)
        if response.status_code in (401, 403):
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.TOKEN_INVALID.value,
                http_status=response.status_code,
            )
        if response.status_code == 429:
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.RATE_LIMITED.value,
                http_status=429,
                retry_after_seconds=_retry_after_seconds(response),
            )
        if response.status_code >= 300 or len(response.content) > _MAX_RESPONSE_BYTES:
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.UNAVAILABLE.value,
                http_status=response.status_code,
            )
        try:
            body = response.json()
        except ValueError:
            return ProviderLookup(
                hits=(),
                error_code=PiecesHashIndexError.UNAVAILABLE.value,
                http_status=response.status_code,
            )
        return ProviderLookup(hits=self._parse(body), http_status=response.status_code)

    async def probe(self) -> tuple[int, str | None]:
        """用一个必然不存在的 hash 探活；业务返回失败也当鉴权/接口异常。"""

        outcome = await self.lookup(["0" * 40])
        if outcome.error_code:
            return 0, outcome.error_code
        return 1, None

    def _parse(self, body: Any) -> tuple[HashHit, ...]:
        if not isinstance(body, dict):
            return ()
        if self._style == "NEXUSPHP":
            ok = body.get("ret") in (0, "0")
        else:
            ok = body.get("success") is True or body.get("success") in (1, "true")
        if not ok:
            return ()
        data = body.get("data")
        entries: list[tuple[str, Any]] = []
        if isinstance(data, dict):
            entries = list(data.items())
        elif isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    entries.append((str(entry.get("hash") or ""), entry.get("torrents")))
        hits: list[HashHit] = []
        for raw_hash, value in entries:
            query_hash = normalize_hash(raw_hash)
            if not query_hash:
                continue
            source_hash = self._reverse_hash.get(query_hash)
            if self._hash_map:
                if not source_hash:
                    # 站点返回了没有提交过的 hash：绝不能误挂到别的源上
                    continue
            else:
                source_hash = query_hash
            candidates: list[tuple[str, str | None]] = []
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                candidates.append((str(value), None))
            elif isinstance(value, dict):
                torrent_id = str(value.get("torrent_id") or value.get("id") or "").strip()
                if torrent_id:
                    candidates.append((torrent_id, normalize_hash(value.get("info_hash")) or None))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, (str, int)) and not isinstance(item, bool):
                        candidates.append((str(item), None))
                    elif isinstance(item, dict):
                        torrent_id = str(item.get("torrent_id") or item.get("id") or "").strip()
                        if torrent_id:
                            candidates.append(
                                (torrent_id, normalize_hash(item.get("info_hash")) or None)
                            )
            for torrent_id, info_hash in candidates:
                hits.append(
                    HashHit(
                        source_hash=source_hash,
                        site_key=self._site_key,
                        remote_torrent_id=torrent_id,
                        info_hash=info_hash,
                        provider_key=self.key,
                    )
                )
        return tuple(hits)


class _SecretReader(Protocol):
    def get(self, secret_id: str) -> bytes: ...


def load_site_api_providers(
    session_factory: sessionmaker[Session],
    secrets: _SecretReader,
) -> list[SiteApiProvider]:
    """按 ``cross_seed_index_provider`` 的 SITE_API 行装配站点侧 provider。

    行里的 ``site_key`` 是站点 id（与召回层的站点键同一套规范化），
    ``settings.api_path`` 是站点开放接口路径。缺凭据/缺路径的行直接跳过，
    不做任何隐式猜测。
    """

    providers: list[SiteApiProvider] = []
    with session_factory() as session:
        rows = list(
            session.scalars(
                select(CrossSeedIndexProvider).where(
                    CrossSeedIndexProvider.kind == "SITE_API",
                    CrossSeedIndexProvider.enabled.is_(True),
                )
            ).all()
        )
        if not rows:
            return providers
        # 源种子扫描时已算出 pieces hash；站点开放接口只认它，必须带进去。
        hash_map: dict[str, str] = {}
        for row_source in session.scalars(
            select(CrossSeedSource).where(CrossSeedSource.status != "IGNORED")
        ).all():
            info_hash = normalize_hash(row_source.torrent_hash)
            raw_fingerprint = row_source.fingerprint
            try:
                fingerprint = (
                    json.loads(raw_fingerprint)
                    if isinstance(raw_fingerprint, str)
                    else dict(raw_fingerprint or {})
                )
            except (TypeError, ValueError):
                fingerprint = {}
            pieces_hash = normalize_hash(fingerprint.get("pieces_hash"))
            if info_hash and pieces_hash:
                hash_map[info_hash] = pieces_hash
        for row in rows:
            site_key = normalize_site_key(row.site_key)
            settings = row.settings or {}
            api_path = str(settings.get("api_path") or "").strip()
            api_style = str(settings.get("api_style") or "NEXUSPHP").strip().upper()
            if not site_key or not api_path:
                continue
            site = session.get(Site, site_key)
            if site is None or not site.enabled:
                continue
            # NEXUSPHP：网页凭据（Cookie）与 API passkey 分开存；
            # YEMAPT：直接用行的 secret_id 作为 API AuthKey。
            credential_id = (
                site.secret_id if api_style == "NEXUSPHP" else (row.secret_id or site.secret_id)
            )
            if not credential_id:
                continue
            try:
                credential = secrets.get(credential_id).decode("utf-8", errors="ignore").strip()
                passkey = ""
                if api_style == "NEXUSPHP":
                    if not row.secret_id:
                        continue
                    passkey = secrets.get(row.secret_id).decode("utf-8", errors="ignore").strip()
            except Exception:  # noqa: BLE001 - 单站点凭据读不出就跳过，不影响其它站点
                logger.warning("站点索引凭据不可用 site=%s", site_key)
                continue
            if not credential:
                continue
            try:
                providers.append(
                    SiteApiProvider(
                        site_key=site_key,
                        base_url=site.base_url,
                        api_path=api_path,
                        credential=credential,
                        credential_kind=site.credential_kind,
                        api_style=api_style,
                        passkey=passkey or None,
                        # 对外命中必须写成站点键（hdtime），否则召回层按 site_id 匹配不到
                        provider_key=site.type.lower(),
                        hash_map=hash_map,
                        batch_size=int(settings.get("batch_size") or _SITE_API_MAX_BATCH),
                    )
                )
            except ValueError:
                logger.warning("站点索引配置无效 site=%s", site_key)
                continue
    return providers


class HashIndexService:
    """把 provider 的批量查询结果落库，并提供按源 infohash 的快速查询。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        providers: Sequence[HashIndexProvider] = (),
        *,
        hit_ttl: timedelta = _HIT_TTL,
        miss_ttl: timedelta = _MISS_TTL,
    ) -> None:
        self._session_factory = session_factory
        self._providers = list(providers)
        self._hit_ttl = hit_ttl
        self._miss_ttl = miss_ttl

    @property
    def enabled(self) -> bool:
        return bool(self._providers)

    def set_providers(self, providers: Sequence[HashIndexProvider]) -> None:
        """配置变更后热替换 provider；已落库的命中缓存不受影响。"""

        self._providers = list(providers)

    @property
    def provider_keys(self) -> tuple[str, ...]:
        return tuple(provider.key for provider in self._providers)

    async def refresh(
        self,
        hashes: Sequence[str],
        *,
        target_sites: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """批量刷新索引；单个 provider 失败不影响其它 provider。"""

        unique = sorted({item for item in (normalize_hash(value) for value in hashes) if item})
        result: dict[str, Any] = {"requested": len(unique), "hits": 0, "providers": {}}
        if not unique or not self._providers:
            return result
        sites = {normalize_site_key(item) for item in (target_sites or []) if str(item).strip()}
        for provider in self._providers:
            provider_hits = 0
            error_code: str | None = None
            finished_batches = 0
            for batch in _chunks(unique, provider.batch_size):
                started = utc_now()
                try:
                    outcome = await provider.lookup(batch)
                except Exception as exc:  # noqa: BLE001 - 单 provider 故障不能拖停下游
                    logger.warning(
                        "索引 provider 调用异常 provider=%s error_type=%s",
                        provider.key,
                        type(exc).__name__,
                    )
                    outcome = ProviderLookup(
                        hits=(), error_code=PiecesHashIndexError.UNAVAILABLE.value
                    )
                kept = [
                    hit
                    for hit in outcome.hits
                    if not sites or normalize_site_key(hit.site_key) in sites
                ]
                provider_hits += len(kept)
                finished_batches += 1
                self._persist_batch(
                    provider_key=provider.key,
                    batch=batch,
                    hits=kept,
                    error_code=outcome.error_code,
                    started_at=started,
                )
                if outcome.error_code:
                    error_code = outcome.error_code
                    # provider 级故障（鉴权、限流、网络）不再继续打剩余批次
                    break
            result["providers"][provider.key] = {
                "batches": finished_batches,
                "hits": provider_hits,
                "error_code": error_code,
            }
            result["hits"] += provider_hits
        return result

    def _persist_batch(
        self,
        *,
        provider_key: str,
        batch: Sequence[str],
        hits: Sequence[HashHit],
        error_code: str | None,
        started_at: datetime,
    ) -> None:
        now = utc_now()
        by_hash: dict[str, list[HashHit]] = {}
        for hit in hits:
            by_hash.setdefault(hit.source_hash, []).append(hit)
        with self._session_factory() as session:
            begin_immediate_write(session)
            provider_row = self._ensure_provider(session, provider_key)
            provider_id = provider_row.id
            provider_row.requests_today += 1
            if error_code:
                provider_row.last_error_code = error_code
                provider_row.status = (
                    "COOLDOWN" if error_code == PiecesHashIndexError.RATE_LIMITED.value else "ERROR"
                )
            else:
                provider_row.last_error_code = None
                provider_row.last_success_at = now
                provider_row.status = "ENABLED"
            provider_row.updated_at = now
            hit_count = 0
            if error_code is None:
                for source_hash in batch:
                    matched = by_hash.get(source_hash, [])
                    if not matched:
                        self._upsert_hit(
                            session,
                            provider_id=provider_id,
                            provider_key=provider_key,
                            source_hash=source_hash,
                            site_key="",
                            remote_torrent_id="",
                            info_hash=None,
                            state=HashHitState.MISS,
                            now=now,
                            ttl=self._miss_ttl,
                        )
                        continue
                    for hit in matched:
                        self._upsert_hit(
                            session,
                            provider_id=provider_id,
                            provider_key=provider_key,
                            source_hash=source_hash,
                            site_key=normalize_site_key(hit.site_key),
                            remote_torrent_id=hit.remote_torrent_id,
                            info_hash=hit.info_hash,
                            state=HashHitState.VALID,
                            now=now,
                            ttl=self._hit_ttl,
                        )
                        hit_count += 1
            session.add(
                CrossSeedHashQuery(
                    provider_id=provider_id,
                    provider_key=provider_key,
                    hash_count=len(batch),
                    hit_count=hit_count,
                    duration_ms=max(0, int((utc_now() - started_at).total_seconds() * 1000)),
                    http_status=None,
                    error_code=error_code,
                    started_at=started_at,
                    finished_at=now,
                    created_at=now,
                )
            )
            session.commit()

    def _ensure_provider(self, session: Session, provider_key: str) -> CrossSeedIndexProvider:
        """取或建 provider 行。

        命中缓存以 provider 行作为外键，所以即使 provider 是由环境变量装配的，
        第一次落库时也要有一行归属；``kind`` 是这里的业务身份。
        """

        kind = "IYUU" if provider_key == "iyuu" else "SITE_API"
        row = session.scalar(
            select(CrossSeedIndexProvider).where(
                CrossSeedIndexProvider.kind == kind,
                (
                    CrossSeedIndexProvider.site_key.is_(None)
                    if kind == "IYUU"
                    else CrossSeedIndexProvider.site_key == provider_key
                ),
            )
        )
        if row is not None:
            return row
        now = utc_now()
        row = CrossSeedIndexProvider(
            id=new_uuid(),
            kind=kind,
            site_key=None if kind == "IYUU" else provider_key,
            display_name="IYUU 聚合索引" if kind == "IYUU" else provider_key,
            enabled=True,
            settings={},
            status="ENABLED",
            requests_today=0,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        session.flush()
        return row

    def _upsert_hit(
        self,
        session: Session,
        *,
        provider_id: str,
        provider_key: str,
        source_hash: str,
        site_key: str,
        remote_torrent_id: str,
        info_hash: str | None,
        state: HashHitState,
        now: datetime,
        ttl: timedelta,
    ) -> None:
        existing = session.scalar(
            select(CrossSeedHashHit).where(
                CrossSeedHashHit.source_hash == source_hash,
                CrossSeedHashHit.provider_id == provider_id,
                CrossSeedHashHit.site_key == site_key,
                CrossSeedHashHit.remote_torrent_id == remote_torrent_id,
            )
        )
        expires_at = now + ttl
        if existing is None:
            session.add(
                CrossSeedHashHit(
                    source_hash=source_hash,
                    provider_id=provider_id,
                    provider_key=provider_key,
                    site_key=site_key,
                    remote_torrent_id=remote_torrent_id,
                    info_hash=info_hash,
                    state=state.value,
                    discovered_at=now,
                    expires_at=expires_at,
                    updated_at=now,
                )
            )
            return
        existing.state = state.value
        existing.remote_torrent_id = remote_torrent_id
        existing.info_hash = info_hash
        existing.discovered_at = now
        existing.expires_at = expires_at
        existing.updated_at = now

    def lookup(
        self,
        hashes: Sequence[str],
        *,
        sites: Sequence[str] | None = None,
    ) -> list[HashHit]:
        """返回仍然有效的 ``VALID`` 命中，按源 infohash 与站点过滤。"""

        unique = [item for item in (normalize_hash(value) for value in hashes) if item]
        if not unique:
            return []
        now = utc_now()
        query = select(CrossSeedHashHit).where(
            CrossSeedHashHit.source_hash.in_(unique),
            CrossSeedHashHit.state == HashHitState.VALID.value,
            CrossSeedHashHit.expires_at > now,
        )
        wanted = {normalize_site_key(item) for item in (sites or []) if str(item).strip()}
        if wanted:
            query = query.where(CrossSeedHashHit.site_key.in_(wanted))
        with self._session_factory() as session:
            rows = list(session.scalars(query).all())
        return [
            HashHit(
                source_hash=row.source_hash,
                site_key=row.site_key,
                remote_torrent_id=str(row.remote_torrent_id or ""),
                info_hash=row.info_hash,
                provider_key=row.provider_key,
            )
            for row in rows
            if row.remote_torrent_id
        ]

    def mark(
        self,
        source_hash: str,
        site_key: str,
        state: HashHitState,
        *,
        ttl: timedelta = _INVALID_TTL,
    ) -> int:
        """把一条命中标记为无效/已删除，避免在 TTL 内重复取种。"""

        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            rows = list(
                session.scalars(
                    select(CrossSeedHashHit).where(
                        CrossSeedHashHit.source_hash == normalize_hash(source_hash),
                        CrossSeedHashHit.site_key == normalize_site_key(site_key),
                    )
                ).all()
            )
            for row in rows:
                row.state = state.value
                row.expires_at = now + ttl
                row.updated_at = now
            session.commit()
            return len(rows)

    def status(self) -> dict[str, Any]:
        with self._session_factory() as session:
            valid = session.scalar(
                select(func.count()).where(
                    CrossSeedHashHit.state == HashHitState.VALID.value,
                    CrossSeedHashHit.expires_at > utc_now(),
                )
            )
        return {
            "enabled": self.enabled,
            "providers": list(self.provider_keys),
            "valid_hits": int(valid or 0),
        }

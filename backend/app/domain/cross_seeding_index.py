"""跨站辅种：pieces-hash 索引领域模型。

索引层只回答「这个 pieces hash 在哪个站点对应哪个种子 id」，它提供的是
线索而不是证据：命中后仍要取种做 Piece/文件校验，校验不符要回写无效。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class PiecesHashProviderKind(StrEnum):
    """索引供给方类型。"""

    IYUU = "IYUU"
    SITE_API = "SITE_API"


class IndexProviderStatus(StrEnum):
    ENABLED = "ENABLED"
    DISABLED = "DISABLED"
    COOLDOWN = "COOLDOWN"
    ERROR = "ERROR"


class HashHitState(StrEnum):
    """一条「hash → 站点种子」映射的可信状态。

    ``MISS`` 是负缓存：确认没有命中，避免短时间内反复查询同一个 hash。
    """

    VALID = "VALID"
    MISS = "MISS"
    INVALID = "INVALID"
    SITE_DELETED = "SITE_DELETED"


class PiecesHashIndexError(StrEnum):
    """索引层稳定错误码，写进 provider 状态与运行记录。"""

    UNAVAILABLE = "CROSS_SEED_INDEX_UNAVAILABLE"
    TOKEN_INVALID = "CROSS_SEED_INDEX_TOKEN_INVALID"
    RATE_LIMITED = "CROSS_SEED_INDEX_RATE_LIMITED"
    QUOTA_EXCEEDED = "CROSS_SEED_INDEX_QUOTA_EXCEEDED"
    SID_UNRESOLVED = "CROSS_SEED_INDEX_SID_UNRESOLVED"


@dataclass(frozen=True, slots=True)
class HashHit:
    """一条索引命中：某个源种子在某个站点对应一个种子 id。

    ``source_hash`` 是**源种子的 info hash**（不是 pieces hash）：IYUU 的批量
    接口以 info hash 为查询键，内部再按内容指纹匹配到其它站点的种子。
    """

    source_hash: str
    site_key: str
    remote_torrent_id: str
    info_hash: str | None
    provider_key: str


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    """一次 provider 调用的结果摘要，用于健康展示与冷却决策。"""

    provider_key: str
    ok: bool
    error_code: str | None = None
    detail: str | None = None
    retry_after_seconds: int | None = None

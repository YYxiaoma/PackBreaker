"""跨站辅种 · 源种子过滤器（纯领域规则）。

一条计划任务不再绑定某个种子，而是绑定「下载器集合 + 过滤条件」。过滤器
必须只有一份语义：扫描器用它决定「哪些种子值得导出 .torrent」，试算接口用它
回答「这条规则会命中多少」，批次派发用它决定「哪些源进入本轮」。所以这里
只放纯函数，不碰数据库、下载器与站点。

两级过滤：

- **L0**（导出前）：标签、分类、目录、体积、站点、名称关键词、固定 hash ——
  全部来自下载器列表字段，用来把导出预算从「全库」压到「命中集」；
- **L1**（导出后）：目前只有体积复核（下载器报的大小可能与种子元信息不同）。

过滤器作用在**成员**上，而不是「同内容组的代表」上：同一份内容可能在多台
下载器里各有一份，其中只有一台打了目标标签，代表项恰好是另一台的话就会
误判。分组与选代表因此必须在匹配之后做（见 ``cross_seeding_sources``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

# 关键词匹配用 casefold，避免大小写差异导致「样本 included」类误判。
_MAX_TERMS = 64
_MAX_TERM_LENGTH = 255


class FilterReason(StrEnum):
    """一个成员没通过过滤器时的首个原因。

    ``OK`` 表示通过。原因值直接存进 ``cross_seed_batch_item.skip_reason``，
    前端按它分组展示「为什么这些种子没被辅种」。
    """

    OK = "OK"
    NOT_TAG = "not_tag"
    NOT_CATEGORY = "not_category"
    NOT_PATH = "not_path"
    NOT_SITE = "not_site"
    NOT_NAME = "not_name"
    NOT_SIZE = "not_size"
    NOT_HASH = "not_hash"


@dataclass(frozen=True, slots=True)
class FilterVerdict:
    matched: bool
    reason: FilterReason = FilterReason.OK
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.matched


_MATCHED = FilterVerdict(True)


def _normalize_terms(values: Any, field_name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        raise ValueError(f"{field_name} 必须是字符串数组")
    terms: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if not text:
            continue
        if len(text) > _MAX_TERM_LENGTH:
            raise ValueError(f"{field_name} 单项长度不能超过 {_MAX_TERM_LENGTH}")
        if text not in terms:
            terms.append(text)
    if len(terms) > _MAX_TERMS:
        raise ValueError(f"{field_name} 最多 {_MAX_TERMS} 项")
    return tuple(terms)


def _normalize_path(value: str) -> str:
    """目录比较只做分隔符与尾部斜杠归一，不改大小写。

    下载器多跑在 Linux 上，`/downloads/Movie` 与 `/downloads/movie` 是两个
    目录；这里替用户「猜」大小写会把不该辅的种子放进来。
    """

    text = str(value or "").strip().replace("\\", "/")
    while "//" in text:
        text = text.replace("//", "/")
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def _path_matches(path: str, prefix: str) -> bool:
    """前缀匹配必须落在路径分隔符边界上。

    `/downloads/movie` 不能命中 `/downloads/movieX`，否则一个目录规则会把
    同前缀的兄弟目录一起带进来。
    """

    if not prefix:
        return False
    return path == prefix or path.startswith(f"{prefix}/")


@dataclass(frozen=True, slots=True)
class TagRule:
    """标签规则：ANY 任一命中 / ALL 全部命中 / NONE 全部不命中。"""

    mode: Literal["ANY", "ALL", "NONE"] = "ANY"
    values: tuple[str, ...] = ()

    def match(self, tags: tuple[str, ...]) -> FilterVerdict:
        if not self.values:
            return _MATCHED
        actual = {str(item).strip().casefold() for item in tags if str(item).strip()}
        wanted = {item.casefold() for item in self.values}
        if self.mode == "NONE":
            if actual & wanted:
                return FilterVerdict(False, FilterReason.NOT_TAG, "命中排除标签")
            return _MATCHED
        if self.mode == "ALL":
            if not wanted.issubset(actual):
                return FilterVerdict(False, FilterReason.NOT_TAG, "缺少必需标签")
            return _MATCHED
        if actual & wanted:
            return _MATCHED
        return FilterVerdict(False, FilterReason.NOT_TAG, "未命中任一标签")


@dataclass(frozen=True, slots=True)
class SetRule:
    """枚举规则：INCLUDE 白名单 / EXCLUDE 黑名单（空值表示不限）。"""

    mode: Literal["INCLUDE", "EXCLUDE"] = "INCLUDE"
    values: tuple[str, ...] = ()

    def match(self, value: str | None, reason: FilterReason) -> FilterVerdict:
        if not self.values:
            return _MATCHED
        actual = str(value or "").strip().casefold()
        wanted = {item.casefold() for item in self.values}
        if self.mode == "EXCLUDE":
            if actual in wanted:
                return FilterVerdict(False, reason, "命中排除项")
            return _MATCHED
        if actual in wanted:
            return _MATCHED
        return FilterVerdict(False, reason, "不在白名单内")


@dataclass(frozen=True, slots=True)
class PathRule:
    """目录规则：include 任一前缀命中（空表示不限），exclude 命中即排除。

    exclude 优先于 include —— 「整个下载目录都要辅，但这个子目录不辅」是
    最常见的写法。
    """

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def match(self, save_path: str | None) -> FilterVerdict:
        if not self.include and not self.exclude:
            return _MATCHED
        path = _normalize_path(str(save_path or ""))
        if not path:
            return FilterVerdict(False, FilterReason.NOT_PATH, "种子缺少保存路径")
        for prefix in self.exclude:
            if _path_matches(path, _normalize_path(prefix)):
                return FilterVerdict(False, FilterReason.NOT_PATH, "命中排除目录")
        if not self.include:
            return _MATCHED
        for prefix in self.include:
            if _path_matches(path, _normalize_path(prefix)):
                return _MATCHED
        return FilterVerdict(False, FilterReason.NOT_PATH, "不在指定目录内")


@dataclass(frozen=True, slots=True)
class NameRule:
    """名称关键词：include 任一出现即通过，exclude 出现即排除。"""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def match(self, name: str | None) -> FilterVerdict:
        if not self.include and not self.exclude:
            return _MATCHED
        text = str(name or "").casefold()
        for term in self.exclude:
            if term.casefold() in text:
                return FilterVerdict(False, FilterReason.NOT_NAME, "名称命中排除词")
        if not self.include:
            return _MATCHED
        for term in self.include:
            if term.casefold() in text:
                return _MATCHED
        return FilterVerdict(False, FilterReason.NOT_NAME, "名称未命中关键词")


@dataclass(frozen=True, slots=True)
class SourceFilter:
    """一条任务的「哪些种子需要辅种」规则。

    所有字段为空 = 不限，即该下载器里所有已完成做种的种子都参与。多个字段
    之间是 AND：全部通过才算命中。
    """

    tags: TagRule = field(default_factory=TagRule)
    categories: SetRule = field(default_factory=SetRule)
    sites: SetRule = field(default_factory=SetRule)
    paths: PathRule = field(default_factory=PathRule)
    names: NameRule = field(default_factory=NameRule)
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    hashes: tuple[str, ...] = ()

    # ------------------------------------------------------------------
    # 解析与序列化
    # ------------------------------------------------------------------

    @classmethod
    def from_payload(cls, payload: Any) -> SourceFilter:
        """把请求体里的 JSON 收敛成不可变对象；非法配置抛 ``ValueError``。

        兼容两种写法：``{"tags": {"mode": "ANY", "values": [...]}}`` 与
        简写 ``{"tags": ["a", "b"]}``（等价于 ANY / INCLUDE）。
        """

        if payload in (None, "", {}):
            return cls()
        if not isinstance(payload, dict):
            raise ValueError("source_filters 必须是对象")

        size = payload.get("sizes") or {}
        if not isinstance(size, dict):
            raise ValueError("sizes 必须是对象")

        min_size = _optional_int(size.get("min_bytes"), "sizes.min_bytes")
        max_size = _optional_int(size.get("max_bytes"), "sizes.max_bytes")
        if min_size is not None and max_size is not None and min_size > max_size:
            raise ValueError("sizes.min_bytes 不能大于 sizes.max_bytes")

        return cls(
            tags=_tag_rule(payload.get("tags")),
            categories=_set_rule(payload.get("categories"), "categories"),
            sites=_set_rule(payload.get("sites"), "sites"),
            paths=_path_rule(payload.get("paths")),
            names=_name_rule(payload.get("names")),
            min_size_bytes=min_size,
            max_size_bytes=max_size,
            hashes=tuple(
                item.lower() for item in _normalize_terms(payload.get("hashes"), "hashes")
            ),
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "tags": {"mode": self.tags.mode, "values": list(self.tags.values)},
            "categories": {"mode": self.categories.mode, "values": list(self.categories.values)},
            "sites": {"mode": self.sites.mode, "values": list(self.sites.values)},
            "paths": {"include": list(self.paths.include), "exclude": list(self.paths.exclude)},
            "names": {"include": list(self.names.include), "exclude": list(self.names.exclude)},
            "sizes": {"min_bytes": self.min_size_bytes, "max_bytes": self.max_size_bytes},
            "hashes": list(self.hashes),
        }

    @property
    def is_empty(self) -> bool:
        return not any(
            (
                self.tags.values,
                self.categories.values,
                self.sites.values,
                self.paths.include,
                self.paths.exclude,
                self.names.include,
                self.names.exclude,
                self.min_size_bytes is not None,
                self.max_size_bytes is not None,
                self.hashes,
            )
        )

    def describe(self) -> list[str]:
        """给列表页用的中文摘要，避免前端自己拼规则。"""

        parts: list[str] = []
        if self.tags.values:
            label = {"ANY": "任一", "ALL": "全部", "NONE": "排除"}[self.tags.mode]
            parts.append(f"标签{label}：{'/'.join(self.tags.values)}")
        if self.categories.values:
            label = "分类" if self.categories.mode == "INCLUDE" else "排除分类"
            parts.append(f"{label}：{'/'.join(self.categories.values)}")
        if self.sites.values:
            label = "仅站点" if self.sites.mode == "INCLUDE" else "排除站点"
            parts.append(f"{label}：{'/'.join(self.sites.values)}")
        if self.paths.include:
            parts.append(f"目录：{'/'.join(self.paths.include)}")
        if self.paths.exclude:
            parts.append(f"排除目录：{'/'.join(self.paths.exclude)}")
        if self.names.include:
            parts.append(f"名称含：{'/'.join(self.names.include)}")
        if self.names.exclude:
            parts.append(f"名称排除：{'/'.join(self.names.exclude)}")
        if self.min_size_bytes is not None or self.max_size_bytes is not None:
            low = _format_size(self.min_size_bytes) if self.min_size_bytes else "0"
            high = _format_size(self.max_size_bytes) if self.max_size_bytes else "不限"
            parts.append(f"体积：{low}–{high}")
        if self.hashes:
            parts.append(f"固定种子 {len(self.hashes)} 个")
        return parts or ["全部做种"]

    # ------------------------------------------------------------------
    # 匹配
    # ------------------------------------------------------------------

    def match(
        self,
        *,
        tags: tuple[str, ...] = (),
        category: str | None = None,
        save_path: str | None = None,
        name: str | None = None,
        size_bytes: int | None = None,
        site_key: str | None = None,
        torrent_hash: str | None = None,
    ) -> FilterVerdict:
        """按「AND」顺序逐项判定，返回第一个失败原因。"""

        if self.hashes and str(torrent_hash or "").strip().lower() not in self.hashes:
            return FilterVerdict(False, FilterReason.NOT_HASH, "不在固定种子白名单内")
        verdict = self.tags.match(tuple(tags))
        if not verdict.ok:
            return verdict
        verdict = self.categories.match(category, FilterReason.NOT_CATEGORY)
        if not verdict.ok:
            return verdict
        verdict = self.sites.match(site_key, FilterReason.NOT_SITE)
        if not verdict.ok:
            return verdict
        verdict = self.paths.match(save_path)
        if not verdict.ok:
            return verdict
        verdict = self.names.match(name)
        if not verdict.ok:
            return verdict
        if size_bytes is not None:
            size = max(0, int(size_bytes))
            if self.min_size_bytes is not None and size < self.min_size_bytes:
                return FilterVerdict(False, FilterReason.NOT_SIZE, "体积小于下限")
            if self.max_size_bytes is not None and size > self.max_size_bytes:
                return FilterVerdict(False, FilterReason.NOT_SIZE, "体积大于上限")
        return _MATCHED


def _optional_int(value: Any, field_name: str) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须是整数") from exc
    if number < 0:
        raise ValueError(f"{field_name} 不能为负数")
    return number


def _tag_rule(raw: Any) -> TagRule:
    if raw is None:
        return TagRule()
    if isinstance(raw, (list, tuple, set, str)):
        return TagRule(mode="ANY", values=_normalize_terms(raw, "tags"))
    if not isinstance(raw, dict):
        raise ValueError("tags 必须是对象或字符串数组")
    mode = str(raw.get("mode") or "ANY").strip().upper()
    if mode not in {"ANY", "ALL", "NONE"}:
        raise ValueError("tags.mode 只能是 ANY / ALL / NONE")
    return TagRule(mode=mode, values=_normalize_terms(raw.get("values"), "tags.values"))  # type: ignore[arg-type]


def _set_rule(raw: Any, field_name: str) -> SetRule:
    if raw is None:
        return SetRule()
    if isinstance(raw, (list, tuple, set, str)):
        return SetRule(mode="INCLUDE", values=_normalize_terms(raw, field_name))
    if not isinstance(raw, dict):
        raise ValueError(f"{field_name} 必须是对象或字符串数组")
    mode = str(raw.get("mode") or "INCLUDE").strip().upper()
    if mode not in {"INCLUDE", "EXCLUDE"}:
        raise ValueError(f"{field_name}.mode 只能是 INCLUDE / EXCLUDE")
    return SetRule(mode=mode, values=_normalize_terms(raw.get("values"), f"{field_name}.values"))  # type: ignore[arg-type]


def _path_rule(raw: Any) -> PathRule:
    if raw is None:
        return PathRule()
    if isinstance(raw, (list, tuple, set, str)):
        return PathRule(include=_normalize_terms(raw, "paths"))
    if not isinstance(raw, dict):
        raise ValueError("paths 必须是对象")
    return PathRule(
        include=_normalize_terms(raw.get("include"), "paths.include"),
        exclude=_normalize_terms(raw.get("exclude"), "paths.exclude"),
    )


def _name_rule(raw: Any) -> NameRule:
    if raw is None:
        return NameRule()
    if isinstance(raw, (list, tuple, set, str)):
        return NameRule(include=_normalize_terms(raw, "names"))
    if not isinstance(raw, dict):
        raise ValueError("names 必须是对象")
    return NameRule(
        include=_normalize_terms(raw.get("include"), "names.include"),
        exclude=_normalize_terms(raw.get("exclude"), "names.exclude"),
    )


def _format_size(value: int) -> str:
    size = float(max(0, int(value)))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TiB"

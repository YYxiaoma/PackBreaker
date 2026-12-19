"""发种预检纯逻辑：禁转/限转/分集标记解析与目标站重复（Dupe）比对。

- 禁转声明解析自来源种子详情页 `#kdescr` 文本；识别不到声明块时返回 WARN（fail-closed 人工确认）。
- Dupe 比对：标题归一化 + 体积容差（默认 1 GiB，可配）；同标题同体积 → BLOCK，
  同片同规格不同制作组 / 同标题不同体积 / 高相似 → WARN。
- 本模块不做网络请求，便于单测；网络抓取在 `publish_nexusphp.py` 与 `publish.py` 编排。
"""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any

DEFAULT_SIZE_TOLERANCE_BYTES = 1024 * 1024 * 1024  # 1 GiB
SIMILARITY_WARN_THRESHOLD = 0.86

_FORBIDDEN_KEYWORDS = (
    "禁止转载",
    "禁止转帖",
    "严禁转载",
    "谢绝转载",
    "不允许转载",
    "禁止任何形式转载",
    "禁止二次转载",
    "禁止再次转载",
    "请勿转载",
    "禁止分流",
    "禁转",
)
_LIMITED_KEYWORDS = ("限转", "限时转载", "限时转帖", "限时开放转载", "限时禁转")
_SPLIT_KEYWORDS = ("分集",)
_DECLARATION_HINTS = (
    "转载",
    "禁转",
    "限转",
    "官方",
    "首发",
    "压制",
    "制作",
    "字幕",
    "原盘",
    "录制",
    "自购",
    "自抓",
    "发布",
)
_LIMITED_DATE_RE = re.compile(
    r"(?:限转|限时转载|限时转帖|限时开放转载|限时禁转)[^。\n]{0,48}?"
    r"((?:19|20)\d{2})\s*[-./年]\s*(\d{1,2})\s*[-./月]\s*(\d{1,2})"
)
_GROUP_SUFFIX_RE = re.compile(
    r"(?:[-@][A-Za-z0-9][A-Za-z0-9._-]{1,30}|\[[^\[\]]{2,30}\]|【[^【】]{2,30}】)\s*$"
)
_NON_WORD_RE = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class PrecheckOutcome:
    kind: str
    status: str  # PASS / WARN / BLOCK
    code: str
    message: str
    evidence: dict[str, Any]


class _KdescrParser(HTMLParser):
    """提取 `#kdescr` 内部文本（div/td 两种模板都覆盖），忽略脚本与样式。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._depth = 0
        self._capture_depth = 0
        self._skip_depth = 0
        self._parts: list[str] = []
        self.found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): (value or "") for key, value in attrs}
        self._depth += 1
        if self._capture_depth:
            if tag.lower() in {"script", "style"}:
                self._skip_depth += 1
            if tag.lower() in {"br", "p", "div", "tr", "li"}:
                self._parts.append("\n")
            return
        if tag.lower() in {"script", "style", "meta", "link"}:
            return
        if attributes.get("id", "").strip().lower() == "kdescr":
            self._capture_depth = self._depth
            self.found = True
            self._parts = []

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del tag, attrs

    def handle_endtag(self, tag: str) -> None:
        if self._capture_depth:
            if tag.lower() in {"script", "style"} and self._skip_depth:
                self._skip_depth -= 1
            if self._depth == self._capture_depth:
                self._capture_depth = 0
            else:
                if tag.lower() in {"br", "p", "div", "tr", "li"}:
                    self._parts.append("\n")
        self._depth = max(0, self._depth - 1)

    def handle_data(self, data: str) -> None:
        if self._capture_depth and not self._skip_depth:
            self._parts.append(data)

    @property
    def text(self) -> str:
        return "".join(self._parts)


def extract_kdescr_text(page_html: str) -> str:
    """从详情页 HTML 提取 #kdescr 文本；找不到元素返回空串。"""
    if not page_html:
        return ""
    parser = _KdescrParser()
    try:
        parser.feed(page_html)
        parser.close()
    except Exception:  # noqa: BLE001 - 畸形页面按未解析处理，交由 fail-closed
        return ""
    if not parser.found:
        return ""
    text = html_lib.unescape(parser.text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned.strip()


def _excerpt(text: str, needle: str, radius: int = 80) -> str:
    index = text.find(needle)
    if index < 0:
        return ""
    start = max(0, index - radius)
    end = min(len(text), index + len(needle) + radius)
    return " ".join(text[start:end].split())[:240]


def _has_forbidden(text: str) -> tuple[bool, str]:
    for keyword in _FORBIDDEN_KEYWORDS:
        if keyword == "禁转":
            for match in re.finditer(r"禁转", text):
                prefix = text[max(0, match.start() - 1) : match.start()]
                if prefix != "非":
                    return True, keyword
        elif keyword in text:
            return True, keyword
    return False, ""


def evaluate_transfer_text(declaration_text: str, *, today: date | None = None) -> PrecheckOutcome:
    """按来源种子声明文本给出 NO_TRANSFER 预检结论。"""
    text = (declaration_text or "").strip()
    current_day = today or date.today()
    if not text:
        return PrecheckOutcome(
            kind="NO_TRANSFER",
            status="WARN",
            code="TRANSFER_RULE_UNVERIFIED",
            message="未能读取来源种子声明文本，禁转/限转状态未知，请人工确认",
            evidence={"flags": []},
        )
    forbidden, keyword = _has_forbidden(text)
    if forbidden:
        return PrecheckOutcome(
            kind="NO_TRANSFER",
            status="BLOCK",
            code="NO_TRANSFER_FORBIDDEN",
            message=f"来源声明含禁转标记（{keyword}），已拦截禁止转载",
            evidence={
                "flags": ["forbidden"],
                "keyword": keyword,
                "excerpt": _excerpt(text, keyword),
            },
        )

    split_hit = next((word for word in _SPLIT_KEYWORDS if word in text), "")
    if split_hit and any(hint in text for hint in _DECLARATION_HINTS):
        return PrecheckOutcome(
            kind="NO_TRANSFER",
            status="BLOCK",
            code="NO_TRANSFER_SPLIT",
            message="来源声明含分集标记，已按禁转处理",
            evidence={
                "flags": ["split"],
                "keyword": split_hit,
                "excerpt": _excerpt(text, split_hit),
            },
        )

    limited_hit = next((word for word in _LIMITED_KEYWORDS if word in text), "")
    if limited_hit:
        date_match = _LIMITED_DATE_RE.search(text)
        if date_match:
            try:
                expiry = date(
                    int(date_match.group(1)),
                    int(date_match.group(2)),
                    int(date_match.group(3)),
                )
            except ValueError:
                expiry = None
            if expiry is not None:
                if expiry >= current_day:
                    return PrecheckOutcome(
                        kind="NO_TRANSFER",
                        status="BLOCK",
                        code="NO_TRANSFER_LIMITED_ACTIVE",
                        message=f"来源限转声明尚未到期（有效期至 {expiry.isoformat()}），已拦截",
                        evidence={
                            "flags": ["limited"],
                            "keyword": limited_hit,
                            "expires_on": expiry.isoformat(),
                            "excerpt": _excerpt(text, limited_hit),
                        },
                    )
                return PrecheckOutcome(
                    kind="NO_TRANSFER",
                    status="PASS",
                    code="NO_TRANSFER_LIMITED_EXPIRED",
                    message=f"来源限转声明已过期（有效期至 {expiry.isoformat()}）",
                    evidence={
                        "flags": ["limited"],
                        "keyword": limited_hit,
                        "expires_on": expiry.isoformat(),
                        "excerpt": _excerpt(text, limited_hit),
                    },
                )
        return PrecheckOutcome(
            kind="NO_TRANSFER",
            status="WARN",
            code="NO_TRANSFER_LIMITED",
            message="来源含限转声明，无法确认转载期限，请人工确认",
            evidence={
                "flags": ["limited"],
                "keyword": limited_hit,
                "excerpt": _excerpt(text, limited_hit),
            },
        )

    return PrecheckOutcome(
        kind="NO_TRANSFER",
        status="PASS",
        code="NO_TRANSFER_PASS",
        message="来源声明未发现禁转/限转/分集标记",
        evidence={"flags": []},
    )


def normalize_title(title: str) -> str:
    text = (title or "").strip().lower()
    text = _NON_WORD_RE.sub(" ", text)
    return " ".join(text.split())


def strip_release_group(title: str) -> str:
    text = (title or "").strip()
    text = re.sub(r"\.(?:mkv|mp4|ts|m2ts|avi|mov|wmv|flv)$", "", text, flags=re.IGNORECASE)
    text = _GROUP_SUFFIX_RE.sub("", text).strip()
    return text


def title_tokens(title: str) -> list[str]:
    return normalize_title(strip_release_group(title)).split()


def parse_size_tolerance(settings: Mapping[str, Any] | None) -> int:
    prechecks = (settings or {}).get("prechecks") if isinstance(settings, Mapping) else None
    raw = prechecks.get("dupe_size_tolerance_mb") if isinstance(prechecks, Mapping) else None
    try:
        mb = float(raw) if raw is not None else 1024.0
    except (TypeError, ValueError):
        mb = 1024.0
    if mb < 0:
        mb = 1024.0
    return int(mb * 1024 * 1024)


def _size_close(target_size: int, candidate_size: int, tolerance: int) -> bool:
    if target_size <= 0 or candidate_size <= 0:
        return False
    return abs(target_size - candidate_size) <= tolerance


def evaluate_dupe(
    *,
    title: str,
    target_size: int,
    candidates: Sequence[Mapping[str, Any]],
    tolerance_bytes: int = DEFAULT_SIZE_TOLERANCE_BYTES,
    base_url: str = "",
    search_url: str = "",
    site_filters_applied: bool = False,
    external_id_search: bool = False,
) -> PrecheckOutcome:
    """比对目标站搜索候选，输出 DUPE 预检结论。

    - 默认按标题归一化 + 体积容差判定（未接入站点级规范的站点沿用旧口径）；
    - 站点规范查重按豆瓣/IMDb ID 检索命中时（external_id_search）同条目下体积
      落在容差内的候选即判定重复；仅带站点筛选（site_filters_applied）时要求
      标题也匹配，避免只凭单一维度误判。
    """
    full_norm = normalize_title(title)
    base_tokens = title_tokens(title)
    base_norm = " ".join(base_tokens)
    matches: list[dict[str, Any]] = []
    blocked: dict[str, Any] | None = None
    warned: dict[str, Any] | None = None
    for raw in candidates:
        cand_title = str(raw.get("title") or "")
        if not cand_title:
            continue
        cand_size = int(raw.get("size_bytes") or 0)
        cand_id = str(raw.get("torrent_id") or raw.get("id") or "")
        cand_url = str(raw.get("url") or "")
        if not cand_url and base_url and cand_id:
            cand_url = base_url.rstrip("/") + f"/details.php?id={cand_id}"
        cand_full = normalize_title(cand_title)
        cand_base = " ".join(title_tokens(cand_title))
        size_close = _size_close(target_size, cand_size, tolerance_bytes)
        diff = abs(target_size - cand_size) if target_size > 0 and cand_size > 0 else None
        match: dict[str, Any] | None = None
        if (
            external_id_search
            and size_close
            or (
                site_filters_applied
                and size_close
                and cand_base
                and base_norm
                and (
                    cand_base == base_norm
                    or SequenceMatcher(None, base_norm, cand_base).ratio()
                    >= SIMILARITY_WARN_THRESHOLD
                )
            )
            or cand_full
            and cand_full == full_norm
            and size_close
        ):
            match = {"type": "SAME_CONTENT", "priority": 3}
        elif cand_base and cand_base == base_norm and size_close and cand_full != full_norm:
            match = {"type": "SAME_RELEASE_OTHER_GROUP", "priority": 2}
        elif cand_full and cand_full == full_norm:
            match = {"type": "SAME_TITLE_DIFF_SIZE", "priority": 2}
        else:
            if base_norm and cand_base:
                ratio = SequenceMatcher(None, base_norm, cand_base).ratio()
                if ratio >= SIMILARITY_WARN_THRESHOLD and size_close:
                    match = {"type": "POSSIBLE_MATCH", "priority": 1, "similarity": round(ratio, 3)}
        if match is None:
            continue
        entry = {
            "torrent_id": cand_id,
            "title": cand_title,
            "size_bytes": cand_size,
            "size_diff_bytes": diff,
            "url": cand_url,
            **match,
        }
        matches.append(entry)
        if match["priority"] >= 3:
            if blocked is None or match["priority"] > blocked["priority"]:
                blocked = entry
        elif match["priority"] >= 2:
            if warned is None or match["priority"] > warned["priority"]:
                warned = entry
        elif warned is None:
            warned = entry

    evidence: dict[str, Any] = {
        "search_url": search_url,
        "candidate_count": len(candidates),
        "tolerance_bytes": tolerance_bytes,
        "target_size_bytes": target_size,
        "matches": matches[:5],
    }
    if blocked is not None:
        suffix = f"（{blocked['url']}）" if blocked.get("url") else ""
        return PrecheckOutcome(
            kind="DUPE",
            status="BLOCK",
            code="DUPE_SAME_CONTENT",
            message=f"目标站已存在相同内容：{blocked['title']}{suffix}",
            evidence=evidence,
        )
    if warned is not None:
        label = {
            "SAME_RELEASE_OTHER_GROUP": "同片同规格不同制作组",
            "SAME_TITLE_DIFF_SIZE": "同标题但体积差异较大",
            "POSSIBLE_MATCH": "高度相似候选",
        }.get(str(warned.get("type")), "相似候选")
        suffix = f"（{warned['url']}）" if warned.get("url") else ""
        return PrecheckOutcome(
            kind="DUPE",
            status="WARN",
            code=f"DUPE_{warned.get('type', 'POSSIBLE_MATCH')}",
            message=f"目标站存在{label}：{warned['title']}{suffix}",
            evidence=evidence,
        )
    return PrecheckOutcome(
        kind="DUPE",
        status="PASS",
        code="DUPE_PASS",
        message=f"目标站未发现重复（检索候选 {len(candidates)} 条）",
        evidence=evidence,
    )


def check_keyword_hits(text: str) -> list[str]:
    """调试/测试辅助：返回文本命中的声明关键词。"""
    hits: list[str] = []
    for keyword in (*_FORBIDDEN_KEYWORDS, *_LIMITED_KEYWORDS, *_SPLIT_KEYWORDS):
        if keyword in (text or "") and keyword not in hits:
            hits.append(keyword)
    return hits


__all__ = [
    "DEFAULT_SIZE_TOLERANCE_BYTES",
    "PrecheckOutcome",
    "check_keyword_hits",
    "evaluate_dupe",
    "evaluate_transfer_text",
    "extract_kdescr_text",
    "normalize_title",
    "parse_size_tolerance",
    "strip_release_group",
    "title_tokens",
]

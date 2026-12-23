"""发种元数据获取：多节点 PTGen 链 + 豆瓣搜索补链。

设计参考 PTNexus 的多节点方案（按其行为用 Python 重写，不复制源码）：
- 内置节点清单（财神 / 豆影 / PT-Nexus 公共节点 / TJU / HomeQian / IYUU），
  可配置启停与优先级；需要 Token 的节点在「发种配置」中填写；
- 按优先级依次请求，失败、返回空格式或被本地配额拦截时自动切换到下一个节点；
- 第三方额度节点本地限流（豆影：10 次/分钟、200 次/天，按北京时间自然日重置）；
- 支持自定义节点（URL 模板占位符：{url} {url_raw} {douban_id} {imdb_id} {tmdb_id} {token}）；
- 支持并发节点连通性检测，返回脱敏后的请求地址、状态码、耗时与响应预览。
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import httpx2

MASKED_SECRET = "********"

_CST = timezone(timedelta(hours=8))
_DOUBAN_RE = re.compile(r"(?:movie\.)?douban\.com/subject/(\d+)", re.IGNORECASE)
_IMDB_RE = re.compile(r"\b(tt\d{6,10})\b", re.IGNORECASE)
_TMDB_RE = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)", re.IGNORECASE)
_IMG_BBCODE_RE = re.compile(r"\[img(?:=[^\]]*)?\](.*?)\[/img\]", re.IGNORECASE | re.DOTALL)
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_DIGITS_RE = re.compile(r"\d{5,}")
_TITLE_TOKEN_STOP = re.compile(
    r"^(?:19|20)\d{2}$|^\d{3,4}[pi]$|^(?:4k|uhd|bluray|blu-ray|bdrip|web-dl|webrip|hdrip|remux|"
    r"hdr|hdr10|dv|dovi|x264|x265|h264|h265|hevc|avc|aac|dts|truehd|atmos|10bit|8bit|"
    r"proper|repack|internal|complete|season|s\d{1,2}(?:e\d{1,3})?|e\d{1,3}|ep\d{1,4})$",
    re.IGNORECASE,
)
_USER_AGENT = "PackBreaker-Publish/1.0 (PTGen metadata fetch)"


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PtGenNodeDefinition:
    id: str
    name: str
    description: str
    need_token: bool = False
    default_enabled: bool = False
    default_methods: tuple[str, ...] = ("GET",)
    douban_only: bool = False
    quota_per_minute: int = 0
    quota_per_day: int = 0
    token_key: str = ""
    builder: Callable[[str, Mapping[str, str], Mapping[str, str]], tuple[str, str]] | None = None


@dataclass(frozen=True, slots=True)
class CustomNodeSpec:
    id: str
    name: str
    url_template: str
    token: str = ""
    enabled: bool = True
    method: str = "GET"


@dataclass(frozen=True, slots=True)
class ResolvedNode:
    id: str
    name: str
    description: str
    need_token: bool
    enabled: bool
    methods: tuple[str, ...]
    douban_only: bool
    quota_per_minute: int
    quota_per_day: int
    builtin: PtGenNodeDefinition | None = None
    custom: CustomNodeSpec | None = None


@dataclass(frozen=True, slots=True)
class PtGenCandidate:
    node_id: str
    node_name: str
    url: str
    methods: tuple[str, ...] = ("GET",)
    quota_per_minute: int = 0
    quota_per_day: int = 0


@dataclass(frozen=True, slots=True)
class ParsedFormat:
    poster_url: str
    intro: str
    imdb: str
    douban: str
    tmdb: str


@dataclass(frozen=True, slots=True)
class PtGenOutcome:
    format: str = ""
    imdb: str = ""
    douban: str = ""
    tmdb: str = ""
    http_status: int = 0
    method: str = ""
    elapsed_ms: int = 0
    preview: str = ""
    error: str = ""


@dataclass(frozen=True, slots=True)
class PtGenQueryResult:
    ok: bool
    format: str = ""
    intro: str = ""
    poster_url: str = ""
    links: dict[str, str] = field(default_factory=dict)
    node_id: str = ""
    node_name: str = ""
    error: str = ""
    attempts: tuple[dict[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class MetadataFetchResult:
    status: str
    message: str = ""
    intro: str = ""
    poster_url: str = ""
    links: dict[str, str] = field(default_factory=dict)
    node_id: str = ""
    node_name: str = ""


@dataclass(frozen=True, slots=True)
class DoubanSearchResult:
    link: str = ""
    title: str = ""
    year: str = ""
    poster_url: str = ""


# ---------------------------------------------------------------------------
# 链接与格式解析
# ---------------------------------------------------------------------------


def extract_douban_id(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    match = _DOUBAN_RE.search(text)
    if match:
        return match.group(1)
    if text.isdigit():
        return text
    found = _DIGITS_RE.search(text)
    return found.group(0) if found else ""


def normalize_link(kind: str, value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if kind == "douban":
        douban_id = extract_douban_id(text)
        return f"https://movie.douban.com/subject/{douban_id}/" if douban_id else ""
    if kind == "imdb":
        match = _IMDB_RE.search(text)
        return f"https://www.imdb.com/title/{match.group(1).lower()}/" if match else ""
    if kind == "tmdb":
        match = _TMDB_RE.search(text)
        if match:
            return f"https://www.themoviedb.org/{match.group(1).lower()}/{match.group(2)}"
        if text.isdigit():
            return f"https://www.themoviedb.org/movie/{text}"
        return ""
    return ""


def extract_links_from_text(text: str) -> dict[str, str]:
    raw = text or ""
    links: dict[str, str] = {}
    imdb = normalize_link("imdb", raw)
    if imdb:
        links["imdb"] = imdb
    douban = normalize_link("douban", raw)
    if douban:
        links["douban"] = douban
    tmdb = normalize_link("tmdb", raw)
    if tmdb:
        links["tmdb"] = tmdb
    return links


def parse_format_content(
    format_text: str, imdb: str = "", douban: str = "", tmdb: str = ""
) -> ParsedFormat:
    text = format_text or ""
    poster_url = ""
    match = _IMG_BBCODE_RE.search(text)
    if match:
        poster_url = (match.group(1) or "").strip()
    intro = _IMG_BBCODE_RE.sub("", text).strip()
    intro = _MULTI_NEWLINE_RE.sub("\n\n", intro)
    extracted = extract_links_from_text(intro)
    return ParsedFormat(
        poster_url=poster_url,
        intro=intro,
        imdb=normalize_link("imdb", imdb) or extracted.get("imdb", ""),
        douban=normalize_link("douban", douban) or extracted.get("douban", ""),
        tmdb=normalize_link("tmdb", tmdb) or extracted.get("tmdb", ""),
    )


def _pick_first_string(payload: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _numeric_to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def parse_ptgen_body(body: str) -> tuple[str, str, str, str]:
    """解析 PTGen 响应正文，返回 (format, imdb, douban, tmdb)；无法识别时抛 ValueError。"""
    text = (body or "").strip()
    if not text:
        raise ValueError("empty response")
    lower = text.lower()
    if "<!doctype html" in lower and "pt-gen - generate pt descriptions" in lower:
        raise ValueError("landing html response")

    parsed: Any = None
    if text[:1] in "{[":
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None

    if isinstance(parsed, dict):
        if parsed.get("success") is False:
            message = _pick_first_string(parsed, "message", "error", "msg") or "api failed"
            raise ValueError(f"api failed: {message}")
        ret = _numeric_to_int(parsed.get("ret"))
        if ret is not None and ret not in (0, 200):
            message = _pick_first_string(parsed, "message", "msg", "error")
            raise ValueError(f"api ret={ret} msg={message}")
        raw_data = parsed.get("data")
        data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else {}
        format_text = _pick_first_string(parsed, "format", "content") or _pick_first_string(
            data, "format", "content"
        )
        if not format_text and ("[img]" in text or "◎" in text or "❁" in text):
            format_text = text
        if not format_text:
            raise ValueError("no format found")
        imdb = normalize_link(
            "imdb",
            _pick_first_string(parsed, "imdb_link", "imdb")
            or _pick_first_string(data, "imdb_link", "imdb"),
        )
        douban = normalize_link(
            "douban",
            _pick_first_string(parsed, "douban_link", "douban")
            or _pick_first_string(data, "douban_link", "douban"),
        )
        tmdb = normalize_link(
            "tmdb",
            _pick_first_string(parsed, "tmdb_link", "tmdb")
            or _pick_first_string(data, "tmdb_link", "tmdb"),
        )
        return format_text, imdb, douban, tmdb

    if "[img]" in text or "◎" in text or "❁" in text:
        return text, "", "", ""
    raise ValueError("invalid response content")


def mask_token(token: str) -> str:
    trimmed = (token or "").strip()
    if not trimmed:
        return "***"
    if len(trimmed) <= 6:
        return "***"
    return trimmed[:3] + "***" + trimmed[-3:]


_SENSITIVE_QUERY_KEYS = ("token", "key", "secret", "password", "passkey", "apikey", "api_key")


def sanitize_url(url: str) -> str:
    trimmed = (url or "").strip()
    if not trimmed:
        return ""
    try:
        parsed = urlsplit(trimmed)
    except ValueError:
        return trimmed[:260]
    host = (parsed.hostname or "").lower()
    path = parsed.path
    if host == "cspt.top":
        parts = path.strip("/").split("/")
        if len(parts) >= 4 and parts[:3] == ["api", "ptgen", "query"]:
            parts[3] = mask_token(parts[3])
            path = "/" + "/".join(parts)
    pairs = []
    for key, value in (
        pair.split("=", 1) if "=" in pair else (pair, "") for pair in parsed.query.split("&")
    ):
        if any(sensitive in key.lower() for sensitive in _SENSITIVE_QUERY_KEYS):
            pairs.append(f"{key}=***")
        else:
            pairs.append(f"{key}={value}" if value else key)
    query = "&".join(pairs)
    return urlunsplit((parsed.scheme, parsed.netloc, path, query, ""))[:400]


# ---------------------------------------------------------------------------
# 内置节点定义
# ---------------------------------------------------------------------------


def _build_cspt(
    resource: str, links: Mapping[str, str], tokens: Mapping[str, str]
) -> tuple[str, str]:
    del links
    token = (tokens.get("cspt_ptgen_token") or "").strip()
    if not token:
        return "", "未配置财神 PTGen API Token"
    if not resource:
        return "", "缺少有效的资源链接"
    return (
        f"https://cspt.top/api/ptgen/query/{quote(token, safe='')}?url={quote(resource, safe='')}",
        "",
    )


def _build_doubaninfo(
    resource: str, links: Mapping[str, str], tokens: Mapping[str, str]
) -> tuple[str, str]:
    del links
    key = (tokens.get("doubaninfo_appkey") or "").strip()
    if not key:
        return "", "未配置豆影 API Key"
    if not resource:
        return "", "缺少有效的资源链接"
    query = urlencode({"key": key, "url": resource, "format": "", "douban": "1"})
    return f"https://doubaninfo.com/api/v1_douban.php?{query}", ""


def _build_ptnexus_workers(
    resource: str, links: Mapping[str, str], tokens: Mapping[str, str]
) -> tuple[str, str]:
    del links, tokens
    if not resource:
        return "", "缺少有效的资源链接"
    return f"https://pt-nexus-ptgen.1395251710.workers.dev/api?url={quote(resource, safe='')}", ""


def _build_tju(
    resource: str, links: Mapping[str, str], tokens: Mapping[str, str]
) -> tuple[str, str]:
    del resource, tokens
    douban_id = extract_douban_id(links.get("douban"))
    if not douban_id:
        return "", "该节点仅支持豆瓣 ID，缺少豆瓣 ID"
    return f"https://ptgen.tju.pt/infogen?site=douban&sid={quote(douban_id)}", ""


def _build_homeqian(
    resource: str, links: Mapping[str, str], tokens: Mapping[str, str]
) -> tuple[str, str]:
    del links, tokens
    if not resource:
        return "", "缺少有效的资源链接"
    return f"https://ptgen.homeqian.top/?url={quote(resource, safe='')}", ""


def _build_iyuu(
    resource: str, links: Mapping[str, str], tokens: Mapping[str, str]
) -> tuple[str, str]:
    del links, tokens
    if not resource:
        return "", "缺少有效的资源链接"
    return f"https://api.iyuu.cn/App.Movie.Ptgen?url={quote(resource, safe='')}", ""


BUILTIN_NODES: tuple[PtGenNodeDefinition, ...] = (
    PtGenNodeDefinition(
        id="cspt",
        name="财神 PTGen",
        description=(
            "cspt.top 官方接口；需在发种配置中填写 API Token"
            "（每日额度随等级提升，用尽后自动切换下一节点）"
        ),
        need_token=True,
        default_enabled=True,
        token_key="cspt_ptgen_token",
        builder=_build_cspt,
    ),
    PtGenNodeDefinition(
        id="doubaninfo",
        name="豆影 PTGen",
        description=(
            "doubaninfo.com 官方接口；需填写 API Key（免费 200 次/天）；"
            "本地限频 10 次/分钟、200 次/天"
        ),
        need_token=True,
        default_enabled=False,
        token_key="doubaninfo_appkey",
        quota_per_minute=10,
        quota_per_day=200,
        builder=_build_doubaninfo,
    ),
    PtGenNodeDefinition(
        id="ptnexus_workers",
        name="PT-Nexus 公共节点（Workers）",
        description=(
            "参考项目公开的 Cloudflare Workers 部署；免 Token，开箱可用，"
            "稳定性取决于公共节点；不支持自定义则关闭此项并改用财神/自建节点"
        ),
        default_enabled=True,
        default_methods=("POST", "GET"),
        builder=_build_ptnexus_workers,
    ),
    PtGenNodeDefinition(
        id="tju",
        name="TJU PTGen",
        description="天津大学公益节点，仅支持豆瓣 ID",
        default_enabled=False,
        douban_only=True,
        builder=_build_tju,
    ),
    PtGenNodeDefinition(
        id="homeqian",
        name="HomeQian PTGen",
        description="第三方公益节点，免 Token，接口可能间歇性返回内部错误",
        default_enabled=False,
        builder=_build_homeqian,
    ),
    PtGenNodeDefinition(
        id="iyuu",
        name="IYUU PTGen",
        description="第三方公益节点，免 Token，常见「未查询到数据」",
        default_enabled=False,
        builder=_build_iyuu,
    ),
)

_BUILTIN_BY_ID: dict[str, PtGenNodeDefinition] = {node.id: node for node in BUILTIN_NODES}


def default_node_settings() -> list[dict[str, object]]:
    return [{"id": node.id, "enabled": node.default_enabled} for node in BUILTIN_NODES]


def default_metadata_settings() -> dict[str, Any]:
    return {
        "timeout_seconds": 10,
        "max_retries": 1,
        "tokens": {"cspt_ptgen_token": "", "doubaninfo_appkey": ""},
        "nodes": default_node_settings(),
        "custom_nodes": [],
        "ptgen_url": "",
    }


def node_catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": node.id,
            "name": node.name,
            "description": node.description,
            "need_token": node.need_token,
            "token_key": node.token_key,
            "default_enabled": node.default_enabled,
            "douban_only": node.douban_only,
            "quota_per_minute": node.quota_per_minute,
            "quota_per_day": node.quota_per_day,
        }
        for node in BUILTIN_NODES
    ]


# ---------------------------------------------------------------------------
# 节点解析与候选构建
# ---------------------------------------------------------------------------


def _parse_custom_nodes(raw_custom: Any) -> list[CustomNodeSpec]:
    specs: list[CustomNodeSpec] = []
    if not isinstance(raw_custom, list):
        return specs
    seen: set[str] = set()
    for entry in raw_custom:
        if not isinstance(entry, Mapping):
            continue
        node_id = str(entry.get("id") or "").strip()
        template = str(entry.get("url_template") or "").strip()
        if not node_id or not template or node_id in seen or node_id in _BUILTIN_BY_ID:
            continue
        seen.add(node_id)
        method = str(entry.get("method") or "GET").upper()
        if method not in ("GET", "POST"):
            method = "GET"
        specs.append(
            CustomNodeSpec(
                id=node_id,
                name=str(entry.get("name") or node_id).strip()[:80] or node_id,
                url_template=template[:1024],
                token=str(entry.get("token") or "").strip(),
                enabled=bool(entry.get("enabled", True)),
                method=method,
            )
        )
    return specs


def resolve_nodes(metadata_cfg: Mapping[str, Any] | None) -> list[ResolvedNode]:
    cfg: Mapping[str, Any] = metadata_cfg if isinstance(metadata_cfg, Mapping) else {}
    custom_specs = _parse_custom_nodes(cfg.get("custom_nodes"))
    custom_by_id = {spec.id: spec for spec in custom_specs}

    order: list[tuple[str, bool]] = []
    seen: set[str] = set()
    raw_nodes = cfg.get("nodes")
    if isinstance(raw_nodes, list):
        for entry in raw_nodes:
            if not isinstance(entry, Mapping):
                continue
            node_id = str(entry.get("id") or "").strip()
            if not node_id or node_id in seen:
                continue
            if node_id not in _BUILTIN_BY_ID and node_id not in custom_by_id:
                continue
            seen.add(node_id)
            order.append((node_id, bool(entry.get("enabled"))))
    for builtin in BUILTIN_NODES:
        if builtin.id not in seen:
            seen.add(builtin.id)
            order.append((builtin.id, builtin.default_enabled))
    for spec in custom_specs:
        if spec.id not in seen:
            seen.add(spec.id)
            order.append((spec.id, spec.enabled))

    legacy_url = str(cfg.get("ptgen_url") or "").strip()
    if (
        legacy_url
        and "legacy" not in seen
        and "legacy" not in _BUILTIN_BY_ID
        and "legacy" not in custom_by_id
    ):
        template = (
            legacy_url
            if "{" in legacy_url
            else f"{legacy_url}{'&' if '?' in legacy_url else '?'}url={{url}}"
        )
        custom_by_id["legacy"] = CustomNodeSpec(
            id="legacy",
            name="自定义 PTGen（旧版配置）",
            url_template=template,
            enabled=True,
            method="GET",
        )
        order.append(("legacy", True))

    resolved: list[ResolvedNode] = []
    for node_id, enabled in order:
        builtin_def = _BUILTIN_BY_ID.get(node_id)
        if builtin_def is not None:
            resolved.append(
                ResolvedNode(
                    id=builtin_def.id,
                    name=builtin_def.name,
                    description=builtin_def.description,
                    need_token=builtin_def.need_token,
                    enabled=enabled,
                    methods=builtin_def.default_methods,
                    douban_only=builtin_def.douban_only,
                    quota_per_minute=builtin_def.quota_per_minute,
                    quota_per_day=builtin_def.quota_per_day,
                    builtin=builtin_def,
                )
            )
            continue
        custom_spec = custom_by_id.get(node_id)
        if custom_spec is None:
            continue
        resolved.append(
            ResolvedNode(
                id=custom_spec.id,
                name=custom_spec.name,
                description="自定义 PTGen 节点",
                need_token="{token}" in custom_spec.url_template,
                enabled=enabled,
                methods=(custom_spec.method,),
                douban_only=False,
                quota_per_minute=0,
                quota_per_day=0,
                custom=custom_spec,
            )
        )
    return resolved


def _build_custom_url(
    spec: CustomNodeSpec,
    resource: str,
    links: Mapping[str, str],
    tokens: Mapping[str, str],
) -> tuple[str, str]:
    template = spec.url_template.strip()
    if not template:
        return "", "未配置自定义节点地址模板"
    placeholders = ("{url}", "{url_raw}", "{douban_id}", "{imdb_id}", "{tmdb_id}", "{token}")
    if not any(token in template for token in placeholders):
        separator = "&" if "?" in template else "?"
        template = f"{template}{separator}url={{url}}"
    if "{token}" in template and not spec.token:
        return "", "缺少节点 Token"
    mapped_tmdb = normalize_link("tmdb", links.get("tmdb"))
    tmdb_match = _TMDB_RE.search(mapped_tmdb)
    replacements = {
        "{url}": quote(resource, safe=""),
        "{url_raw}": resource,
        "{douban_id}": extract_douban_id(links.get("douban")),
        "{imdb_id}": normalize_link("imdb", links.get("imdb")).rsplit("/", 2)[-2]
        if normalize_link("imdb", links.get("imdb"))
        else "",
        "{tmdb_id}": tmdb_match.group(2) if tmdb_match else "",
        "{token}": quote(spec.token, safe="") or str(tokens.get("token", "")),
    }
    url = template
    for placeholder, value in replacements.items():
        url = url.replace(placeholder, value)
    if "{url}" in url:
        return "", "资源链接缺失"
    return url, ""


def build_node_url(
    node: ResolvedNode,
    resource: str,
    links: Mapping[str, str],
    tokens: Mapping[str, str],
) -> tuple[str, str]:
    if node.builtin is not None:
        builder = node.builtin.builder
        if builder is None:
            return "", "节点未配置请求地址"
        return builder(resource, links, tokens)
    if node.custom is not None:
        return _build_custom_url(node.custom, resource, links, tokens)
    return "", "节点未配置请求地址"


def build_candidates(
    links: Mapping[str, str], metadata_cfg: Mapping[str, Any] | None
) -> list[PtGenCandidate]:
    cfg: Mapping[str, Any] = metadata_cfg if isinstance(metadata_cfg, Mapping) else {}
    normalized = {
        "douban": normalize_link("douban", links.get("douban")),
        "imdb": normalize_link("imdb", links.get("imdb")),
        "tmdb": normalize_link("tmdb", links.get("tmdb")),
    }
    resource = normalized["douban"] or normalized["imdb"] or normalized["tmdb"]
    if not resource:
        return []
    raw_tokens = cfg.get("tokens")
    tokens: dict[str, str] = {}
    if isinstance(raw_tokens, Mapping):
        tokens = {str(key): str(value or "") for key, value in raw_tokens.items()}
    candidates: list[PtGenCandidate] = []
    seen_urls: set[str] = set()
    for node in resolve_nodes(cfg):
        if not node.enabled:
            continue
        url, _reason = build_node_url(node, resource, normalized, tokens)
        url = url.strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        candidates.append(
            PtGenCandidate(
                node_id=node.id,
                node_name=node.name,
                url=url,
                methods=node.methods,
                quota_per_minute=node.quota_per_minute,
                quota_per_day=node.quota_per_day,
            )
        )
    return candidates


def ptgen_summary(metadata_cfg: Mapping[str, Any] | None) -> dict[str, Any]:
    """汇总节点是否可用（不发起网络请求）。"""
    probe_links = {
        "douban": "https://movie.douban.com/subject/1/",
        "imdb": "https://www.imdb.com/title/tt0111161/",
        "tmdb": "https://www.themoviedb.org/movie/1",
    }
    cfg: Mapping[str, Any] = metadata_cfg if isinstance(metadata_cfg, Mapping) else {}
    raw_tokens = cfg.get("tokens")
    tokens: dict[str, str] = {}
    if isinstance(raw_tokens, Mapping):
        tokens = {str(key): str(value or "") for key, value in raw_tokens.items()}
    enabled_nodes: list[dict[str, Any]] = []
    for node in resolve_nodes(cfg):
        if not node.enabled:
            continue
        url, reason = build_node_url(node, probe_links["douban"], probe_links, tokens)
        enabled_nodes.append(
            {
                "id": node.id,
                "name": node.name,
                "ready": bool(url),
                "reason": "" if url else reason,
            }
        )
    return {
        "configured": any(item["ready"] for item in enabled_nodes),
        "enabled_nodes": enabled_nodes,
    }


# ---------------------------------------------------------------------------
# 本地配额（第三方额度节点）
# ---------------------------------------------------------------------------


@dataclass
class _QuotaState:
    recent: list[float] = field(default_factory=list)
    day: str = ""
    day_count: int = 0


class PtGenQuota:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, _QuotaState] = {}

    def take(
        self,
        node_id: str,
        per_minute: int,
        per_day: int,
        *,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        if per_minute <= 0 and per_day <= 0:
            return True, ""
        current = now or datetime.now(UTC)
        timestamp = current.timestamp()
        day_key = current.astimezone(_CST).strftime("%Y-%m-%d")
        with self._lock:
            state = self._states.setdefault(node_id, _QuotaState())
            if state.day != day_key:
                state.day = day_key
                state.day_count = 0
                state.recent = []
            cutoff = timestamp - 60.0
            state.recent = [stamp for stamp in state.recent if stamp > cutoff]
            if per_minute > 0 and len(state.recent) >= per_minute:
                return False, f"每分钟最多 {per_minute} 次"
            if per_day > 0 and state.day_count >= per_day:
                return False, f"每天最多 {per_day} 次"
            state.recent.append(timestamp)
            state.day_count += 1
            return True, ""

    def reset(self) -> None:
        with self._lock:
            self._states.clear()

    def usage(self, node_id: str, *, now: datetime | None = None) -> tuple[int, int]:
        current = now or datetime.now(UTC)
        timestamp = current.timestamp()
        day_key = current.astimezone(_CST).strftime("%Y-%m-%d")
        with self._lock:
            state = self._states.get(node_id)
            if state is None:
                return 0, 0
            used = sum(1 for stamp in state.recent if stamp > timestamp - 60.0)
            day_used = state.day_count if state.day == day_key else 0
            return used, day_used


QUOTA = PtGenQuota()


# ---------------------------------------------------------------------------
# 请求与查询
# ---------------------------------------------------------------------------


def _preview(text: str, limit: int = 200) -> str:
    compact = " ".join((text or "").split())
    return compact[:limit]


async def _request_once(client: httpx2.AsyncClient, method: str, url: str) -> tuple[int, str, str]:
    try:
        if method == "POST":
            response = await client.post(url)
        else:
            response = await client.get(url)
        return response.status_code, response.text, ""
    except Exception as exc:  # noqa: BLE001 - 网络异常统一转为失败文案
        return 0, "", f"{type(exc).__name__}: {exc}"


async def _fetch_outcome(
    candidate: PtGenCandidate,
    *,
    timeout: float,
    max_retries: int,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> PtGenOutcome:
    started = time.monotonic()
    errors: list[str] = []
    status = 0
    method_used = ""
    preview = ""
    async with httpx2.AsyncClient(
        timeout=timeout,
        transport=transport,
        follow_redirects=True,
        headers={"User-Agent": _USER_AGENT},
    ) as client:
        for method in candidate.methods:
            attempts = max(1, max_retries + 1)
            for attempt in range(attempts):
                status, body, request_error = await _request_once(client, method, candidate.url)
                method_used = method
                if request_error:
                    preview = _preview(body)
                    errors.append(f"{method} 请求失败: {request_error}")
                    if status == 0:
                        break
                    continue
                if status >= 500 and attempt + 1 < attempts:
                    continue
                if status >= 400:
                    preview = _preview(body)
                    errors.append(f"{method} HTTP {status}")
                    break
                try:
                    fmt, imdb, douban, tmdb = parse_ptgen_body(body)
                except ValueError as exc:
                    preview = _preview(body)
                    errors.append(f"{method} 响应无效: {exc}")
                    break
                elapsed = int((time.monotonic() - started) * 1000)
                return PtGenOutcome(
                    format=fmt,
                    imdb=imdb,
                    douban=douban,
                    tmdb=tmdb,
                    http_status=status,
                    method=method_used,
                    elapsed_ms=elapsed,
                )
            if status == 0:
                # 网络层错误（DNS/超时/连接被拒），换请求方法不会改善
                break
    elapsed = int((time.monotonic() - started) * 1000)
    return PtGenOutcome(
        http_status=status,
        method=method_used,
        elapsed_ms=elapsed,
        preview=preview,
        error=" | ".join(errors) or "no request method available",
    )


def _metadata_timeout(cfg: Mapping[str, Any]) -> tuple[float, int]:
    try:
        timeout = float(cfg.get("timeout_seconds", 10) or 10)
    except (TypeError, ValueError):
        timeout = 10.0
    timeout = max(3.0, min(timeout, 120.0))
    try:
        retries = int(cfg.get("max_retries", 1) or 0)
    except (TypeError, ValueError):
        retries = 1
    retries = max(0, min(retries, 5))
    return timeout, retries


async def query_ptgen(
    links: Mapping[str, str],
    metadata_cfg: Mapping[str, Any] | None,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> PtGenQueryResult:
    cfg: Mapping[str, Any] = metadata_cfg if isinstance(metadata_cfg, Mapping) else {}
    candidates = build_candidates(links, cfg)
    if not candidates:
        return PtGenQueryResult(
            ok=False,
            error="未启用可用的 PTGen 节点（请启用节点并确认 Token / 链接已填写）",
        )
    timeout, max_retries = _metadata_timeout(cfg)
    attempts: list[dict[str, str]] = []
    last_error = ""
    base_links = {
        "imdb": normalize_link("imdb", links.get("imdb")),
        "douban": normalize_link("douban", links.get("douban")),
        "tmdb": normalize_link("tmdb", links.get("tmdb")),
    }
    for candidate in candidates:
        if candidate.quota_per_minute > 0 or candidate.quota_per_day > 0:
            allowed, reason = QUOTA.take(
                candidate.node_id,
                candidate.quota_per_minute,
                candidate.quota_per_day,
                now=now,
            )
            if not allowed:
                attempts.append(
                    {
                        "node_id": candidate.node_id,
                        "node_name": candidate.node_name,
                        "status": "skipped",
                        "error": f"本地限频：{reason}",
                    }
                )
                last_error = f"{candidate.node_name} 已被本地频次限制跳过（{reason}）"
                continue
        outcome = await _fetch_outcome(
            candidate,
            timeout=timeout,
            max_retries=max_retries,
            transport=transport,
        )
        if outcome.error:
            attempts.append(
                {
                    "node_id": candidate.node_id,
                    "node_name": candidate.node_name,
                    "status": "failed",
                    "error": outcome.error,
                }
            )
            last_error = outcome.error
            continue
        fmt = outcome.format.strip()
        if not fmt:
            attempts.append(
                {
                    "node_id": candidate.node_id,
                    "node_name": candidate.node_name,
                    "status": "failed",
                    "error": "返回空格式",
                }
            )
            last_error = "返回空格式"
            continue
        parsed = parse_format_content(fmt, outcome.imdb, outcome.douban, outcome.tmdb)
        if not parsed.intro:
            attempts.append(
                {
                    "node_id": candidate.node_id,
                    "node_name": candidate.node_name,
                    "status": "failed",
                    "error": "返回内容缺少简介正文",
                }
            )
            last_error = "返回内容缺少简介正文"
            continue
        merged_links = {
            "imdb": parsed.imdb or base_links["imdb"],
            "douban": parsed.douban or base_links["douban"],
            "tmdb": parsed.tmdb or base_links["tmdb"],
        }
        attempts.append(
            {
                "node_id": candidate.node_id,
                "node_name": candidate.node_name,
                "status": "success",
                "error": "",
            }
        )
        return PtGenQueryResult(
            ok=True,
            format=fmt,
            intro=parsed.intro,
            poster_url=parsed.poster_url,
            links=merged_links,
            node_id=candidate.node_id,
            node_name=candidate.node_name,
            attempts=tuple(attempts),
        )
    return PtGenQueryResult(
        ok=False,
        error=last_error or "全部 PTGen 节点均未返回有效内容",
        attempts=tuple(attempts),
    )


# ---------------------------------------------------------------------------
# 豆瓣搜索补链（无外链时按片名匹配）
# ---------------------------------------------------------------------------


def clean_search_title(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"\.(?:mkv|mp4|ts|m2ts|avi|mov|wmv|flv|webm)$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"[\[【(（][^\]】)）]*[\]】)）]", " ", text)
    kept: list[str] = []
    for token in text.split():
        if _TITLE_TOKEN_STOP.match(token):
            break
        kept.append(token)
    return " ".join(kept).strip()[:80]


def extract_year(raw: str) -> str:
    matches = _YEAR_RE.findall(raw or "")
    return matches[-1] if matches else ""


def _title_matches(query: str, candidate: str) -> bool:
    left = re.sub(r"[^\w\u4e00-\u9fff]+", "", (query or "").lower())
    right = re.sub(r"[^\w\u4e00-\u9fff]+", "", (candidate or "").lower())
    if not left or not right:
        return False
    if left == right:
        return True
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    return len(shorter) >= 2 and shorter in longer


def _douban_search_queries(title: str) -> list[str]:
    queries: list[str] = []
    main_query = clean_search_title(title)
    if len(main_query) >= 2:
        queries.append(main_query)
    # 中文片名常放在方括号中（如 [欢迎来龙餐馆] English.Title.2026...），
    # clean_search_title 会去掉方括号，这里把括号内的片名作为候选查询。
    for bracket in re.findall(r"[\[【(（]([^\]】)）]+)[\]】)）]", title or ""):
        alt = " ".join(re.sub(r"[._]+", " ", bracket).split()).strip()[:80]
        if len(alt) >= 2 and alt not in queries:
            queries.append(alt)
    return queries


def _douban_result_from_hit(
    *, subject_id: str, title: str, year: str, poster_url: str
) -> DoubanSearchResult:
    if not subject_id:
        return DoubanSearchResult()
    return DoubanSearchResult(
        link=f"https://movie.douban.com/subject/{subject_id}/",
        title=title,
        year=year,
        poster_url=poster_url,
    )


def _select_douban_hit(
    hits: list[dict[str, str]],
    query: str,
    expected_year: str,
    *,
    allow_year_only: bool,
) -> DoubanSearchResult:
    if not hits:
        return DoubanSearchResult()
    if re.fullmatch(r"tt\d{6,10}", query.strip(), re.IGNORECASE):
        first = hits[0]
        return _douban_result_from_hit(
            subject_id=first.get("id", ""),
            title=first.get("title", ""),
            year=first.get("year", ""),
            poster_url=first.get("poster_url", ""),
        )
    best: tuple[int, int, dict[str, str]] | None = None
    for index, entry in enumerate(hits):
        entry_title = entry.get("title", "")
        entry_sub = entry.get("sub_title", "")
        entry_year = entry.get("year", "")
        title_hit = _title_matches(query, entry_title)
        sub_hit = _title_matches(query, entry_sub)
        if not title_hit and not sub_hit:
            if allow_year_only and expected_year and entry_year == expected_year:
                score = 70
            else:
                continue
        else:
            score = 100 if title_hit else 60
            if expected_year and entry_year == expected_year:
                score += 30
        if best is None or score > best[0]:
            best = (score, index, entry)
    if best is None:
        return DoubanSearchResult()
    entry = best[2]
    return _douban_result_from_hit(
        subject_id=entry.get("id", ""),
        title=entry.get("title", ""),
        year=entry.get("year", ""),
        poster_url=entry.get("poster_url", ""),
    )


async def _search_douban_suggest(
    query: str,
    *,
    timeout: float,
    transport: httpx2.AsyncBaseTransport | None,
) -> list[dict[str, str]]:
    try:
        async with httpx2.AsyncClient(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            response = await client.get(
                "https://movie.douban.com/j/subject_suggest", params={"q": query}
            )
        if response.status_code != 200:
            return []
        payload: Any = response.json()
    except Exception:  # noqa: BLE001 - 搜索失败时静默降级
        return []
    if not isinstance(payload, list):
        return []
    hits: list[dict[str, str]] = []
    for entry in payload:
        if not isinstance(entry, Mapping):
            continue
        raw_id = str(entry.get("id") or "").strip()
        if not raw_id:
            continue
        hits.append(
            {
                "id": raw_id,
                "title": str(entry.get("title") or ""),
                "sub_title": str(entry.get("sub_title") or ""),
                "year": str(entry.get("year") or ""),
                "poster_url": str(entry.get("img") or ""),
            }
        )
    return hits


def _parse_douban_search_html(payload: str) -> list[dict[str, str]]:
    marker = re.search(r"window\.__DATA__\s*=\s*", payload or "")
    if marker is None:
        return []
    try:
        data, _end = json.JSONDecoder().raw_decode(payload[marker.end() :])
    except (ValueError, TypeError):
        return []
    if not isinstance(data, Mapping):
        return []
    items = data.get("items")
    if not isinstance(items, list):
        return []
    hits: list[dict[str, str]] = []
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        raw_id = str(entry.get("id") or "").strip()
        if not raw_id:
            continue
        raw_title = str(entry.get("title") or "").replace("\u200e", "").strip()
        year = ""
        year_match = re.search(r"[（(]((?:19|20)\d{2})[）)]\s*$", raw_title)
        if year_match:
            year = year_match.group(1)
            raw_title = raw_title[: year_match.start()].strip()
        if not raw_title:
            url = str(entry.get("url") or "")
            id_match = re.search(r"subject/(\d+)", url)
            raw_title = id_match.group(1) if id_match else ""
        hits.append(
            {
                "id": raw_id,
                "title": raw_title,
                "sub_title": str(entry.get("abstract_2") or ""),
                "year": year,
                "poster_url": str(entry.get("cover_url") or ""),
            }
        )
    return hits


async def _search_douban_html(
    query: str,
    *,
    timeout: float,
    transport: httpx2.AsyncBaseTransport | None,
) -> list[dict[str, str]]:
    try:
        async with httpx2.AsyncClient(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            response = await client.get(
                "https://search.douban.com/movie/subject_search",
                params={"search_text": query},
            )
        if response.status_code != 200:
            return []
        return _parse_douban_search_html(response.text)
    except Exception:  # noqa: BLE001 - 搜索失败时静默降级
        return []


async def search_douban_result(
    title: str,
    *,
    year: str | None = None,
    timeout: float = 6.0,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> DoubanSearchResult:
    queries = _douban_search_queries(title)
    if not queries:
        return DoubanSearchResult()
    expected_year = (year or "").strip()
    for query in queries[:3]:
        hits = await _search_douban_suggest(query, timeout=timeout, transport=transport)
        selected = _select_douban_hit(hits, query, expected_year, allow_year_only=False)
        if selected.link:
            return selected
    # subject_suggest 对纯英文片名经常返回空，改用豆瓣电影搜索页兜底；
    # 此时搜索词已由豆瓣检索排序，允许同年份的结果命中。
    for query in queries[:3]:
        hits = await _search_douban_html(query, timeout=timeout, transport=transport)
        selected = _select_douban_hit(hits, query, expected_year, allow_year_only=True)
        if selected.link:
            return selected
    return DoubanSearchResult()


async def search_douban_link(
    title: str,
    *,
    year: str | None = None,
    timeout: float = 6.0,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> str:
    result = await search_douban_result(title, year=year, timeout=timeout, transport=transport)
    return result.link


# ---------------------------------------------------------------------------
# 对上层暴露的高层接口
# ---------------------------------------------------------------------------


async def fetch_metadata(
    title: str,
    *,
    links: Mapping[str, str] | None = None,
    metadata_cfg: Mapping[str, Any] | None = None,
    source_text: str = "",
    year: str = "",
    alternative_titles: Sequence[str] = (),
    transport: httpx2.AsyncBaseTransport | None = None,
    now: datetime | None = None,
) -> MetadataFetchResult:
    cfg: Mapping[str, Any] = metadata_cfg if isinstance(metadata_cfg, Mapping) else {}
    raw_links = links or {}
    base = {
        "imdb": normalize_link("imdb", raw_links.get("imdb")),
        "douban": normalize_link("douban", raw_links.get("douban")),
        "tmdb": normalize_link("tmdb", raw_links.get("tmdb")),
    }
    extra_titles = [item for item in alternative_titles if isinstance(item, str) and item.strip()]
    extracted = extract_links_from_text("\n".join([source_text or "", title or "", *extra_titles]))
    for kind, value in extracted.items():
        if not base.get(kind):
            base[kind] = value

    summary = ptgen_summary(cfg)
    if not summary["configured"]:
        return MetadataFetchResult(
            status="FAILED",
            message=(
                "未启用可用的 PTGen 节点（请在「发种配置 → 简介与元数据」启用节点或填写 Token）"
            ),
            links=base,
        )

    timeout, _retries = _metadata_timeout(cfg)
    search_timeout = min(timeout, 8.0)
    search_year = (year or "").strip() or extract_year(source_text or title)
    fallback_poster = ""
    if not base["douban"]:
        if base["imdb"]:
            imdb_id = base["imdb"].rsplit("/", 2)[-2]
            by_imdb = await search_douban_result(
                imdb_id,
                timeout=search_timeout,
                transport=transport,
            )
            if by_imdb.link:
                base["douban"] = by_imdb.link
                fallback_poster = fallback_poster or by_imdb.poster_url
        if not base["douban"]:
            search_titles = [title, *extra_titles]
            for search_title in search_titles:
                if not search_title.strip():
                    continue
                found = await search_douban_result(
                    search_title,
                    year=search_year,
                    timeout=search_timeout,
                    transport=transport,
                )
                if found.link:
                    base["douban"] = found.link
                    fallback_poster = fallback_poster or found.poster_url
                    break
    if not any(base.values()):
        return MetadataFetchResult(
            status="NO_LINKS",
            message="未识别到豆瓣/IMDb/TMDb 链接，按片名也未匹配到条目；可手填外链后重新获取",
            links=base,
        )
    result = await query_ptgen(base, cfg, transport=transport, now=now)
    if not result.ok:
        return MetadataFetchResult(
            status="FAILED",
            message=result.error,
            poster_url=fallback_poster,
            links=base,
        )
    merged_links = {**base, **{k: v for k, v in result.links.items() if v}}
    return MetadataFetchResult(
        status="OK",
        message=f"来自 {result.node_name}",
        intro=result.intro,
        poster_url=result.poster_url or fallback_poster,
        links=merged_links,
        node_id=result.node_id,
        node_name=result.node_name,
    )


def compose_description(intro: str, statement: str) -> str:
    intro_text = (intro or "").strip()
    note = (statement or "").strip()
    if not intro_text:
        return note
    if not note or note in intro_text:
        return intro_text
    return f"{intro_text}\n\n{note}"


async def check_ptgen_nodes(
    douban_id_input: str,
    metadata_cfg: Mapping[str, Any] | None,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    cfg: Mapping[str, Any] = metadata_cfg if isinstance(metadata_cfg, Mapping) else {}
    douban_id = extract_douban_id(douban_id_input)
    resource = f"https://movie.douban.com/subject/{douban_id}/" if douban_id else ""
    raw_tokens = cfg.get("tokens")
    tokens: dict[str, str] = {}
    if isinstance(raw_tokens, Mapping):
        tokens = {str(key): str(value or "") for key, value in raw_tokens.items()}
    timeout, _retries = _metadata_timeout(cfg)
    nodes = resolve_nodes(cfg)

    async def run_node(node: ResolvedNode) -> dict[str, Any]:
        base: dict[str, Any] = {
            "id": node.id,
            "name": node.name,
            "description": node.description,
            "need_token": node.need_token,
            "enabled": node.enabled,
            "status": "skipped",
            "url": "",
            "http_status": 0,
            "method": "",
            "elapsed_ms": 0,
            "error": "",
            "response_preview": "",
            "format_length": 0,
            "poster_url": "",
            "intro_preview": "",
            "imdb": "",
            "douban": "",
            "tmdb": "",
        }
        if not resource:
            base["error"] = "缺少有效的豆瓣 ID"
            return base
        url, reason = build_node_url(node, resource, {"douban": resource}, tokens)
        url = url.strip()
        if not url:
            base["error"] = reason or "节点当前不可用"
            return base
        base["url"] = sanitize_url(url)
        candidate = PtGenCandidate(
            node_id=node.id,
            node_name=node.name,
            url=url,
            methods=node.methods,
        )
        outcome = await _fetch_outcome(
            candidate,
            timeout=timeout,
            max_retries=0,
            transport=transport,
        )
        base["http_status"] = outcome.http_status
        base["method"] = outcome.method
        base["elapsed_ms"] = outcome.elapsed_ms
        if outcome.error:
            base["status"] = "failed"
            base["error"] = outcome.error[:300]
            base["response_preview"] = outcome.preview[:200]
            return base
        parsed = parse_format_content(outcome.format, outcome.imdb, outcome.douban, outcome.tmdb)
        base["status"] = "success"
        base["format_length"] = len(outcome.format)
        base["poster_url"] = parsed.poster_url
        base["intro_preview"] = _preview(parsed.intro, 160)
        base["imdb"] = parsed.imdb
        base["douban"] = parsed.douban
        base["tmdb"] = parsed.tmdb
        return base

    results = await asyncio.gather(*(run_node(node) for node in nodes))
    success_count = sum(1 for item in results if item["status"] == "success")
    return {
        "douban_id": douban_id,
        "results": list(results),
        "success_count": success_count,
        "total_count": len(results),
    }


# ---------------------------------------------------------------------------
# 配置脱敏与校验
# ---------------------------------------------------------------------------


def mask_metadata_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    cloned: dict[str, Any] = copy.deepcopy(dict(settings))
    meta = cloned.get("metadata")
    if isinstance(meta, dict):
        tokens = meta.get("tokens")
        if isinstance(tokens, dict):
            for key, value in list(tokens.items()):
                if isinstance(value, str) and value.strip():
                    tokens[key] = MASKED_SECRET
        custom = meta.get("custom_nodes")
        if isinstance(custom, list):
            for item in custom:
                if isinstance(item, dict):
                    token = item.get("token")
                    if isinstance(token, str) and token.strip():
                        item["token"] = MASKED_SECRET
    return cloned


def unmask_metadata_settings(
    incoming: Mapping[str, Any], current: Mapping[str, Any]
) -> dict[str, Any]:
    merged: dict[str, Any] = copy.deepcopy(dict(incoming))
    meta = merged.get("metadata")
    if not isinstance(meta, dict):
        return merged
    raw_current_meta = current.get("metadata")
    current_meta: Mapping[str, Any] = (
        raw_current_meta if isinstance(raw_current_meta, Mapping) else {}
    )
    raw_current_tokens = current_meta.get("tokens")
    current_tokens: Mapping[str, Any] = (
        raw_current_tokens if isinstance(raw_current_tokens, Mapping) else {}
    )
    tokens = meta.get("tokens")
    if isinstance(tokens, dict):
        for key, value in list(tokens.items()):
            if value == MASKED_SECRET:
                tokens[key] = str(current_tokens.get(key) or "")
    custom = meta.get("custom_nodes")
    if isinstance(custom, list):
        current_custom_raw = current_meta.get("custom_nodes")
        current_custom: dict[str, Mapping[str, Any]] = {}
        if isinstance(current_custom_raw, list):
            for item in current_custom_raw:
                if isinstance(item, Mapping):
                    current_custom[str(item.get("id") or "")] = item
        for item in custom:
            if not isinstance(item, dict):
                continue
            if item.get("token") == MASKED_SECRET:
                existing = current_custom.get(str(item.get("id") or ""))
                item["token"] = str(existing.get("token") or "") if existing else ""
    return merged


_CUSTOM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")


def validate_metadata_config(meta: Any) -> None:
    if not isinstance(meta, Mapping):
        raise ValueError("metadata 配置必须是对象")
    timeout = meta.get("timeout_seconds", 10)
    if (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or not 3 <= timeout <= 120
    ):
        raise ValueError("PTGen 请求超时须在 3–120 秒之间")
    retries = meta.get("max_retries", 1)
    if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= 5:
        raise ValueError("PTGen 重试次数须在 0–5 之间")
    tokens = meta.get("tokens", {})
    if not isinstance(tokens, Mapping):
        raise ValueError("metadata.tokens 必须是对象")
    for key, value in tokens.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValueError("metadata.tokens 的键值必须为字符串")
    nodes = meta.get("nodes", [])
    if not isinstance(nodes, list):
        raise ValueError("metadata.nodes 必须是数组")
    for entry in nodes:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("id"), str):
            raise ValueError("metadata.nodes 的每项必须包含字符串 id")
        if not isinstance(entry.get("enabled", False), bool):
            raise ValueError("metadata.nodes 的 enabled 必须是布尔值")
    custom = meta.get("custom_nodes", [])
    if not isinstance(custom, list):
        raise ValueError("metadata.custom_nodes 必须是数组")
    if len(custom) > 10:
        raise ValueError("自定义 PTGen 节点最多 10 个")
    seen_ids: set[str] = set()
    for entry in custom:
        if not isinstance(entry, Mapping):
            raise ValueError("自定义节点必须是对象")
        node_id = str(entry.get("id") or "").strip()
        if not _CUSTOM_ID_RE.match(node_id):
            raise ValueError("自定义节点 id 仅支持小写字母、数字、- 和 _，长度 2–32")
        if node_id in _BUILTIN_BY_ID or node_id in seen_ids:
            raise ValueError(f"自定义节点 id 重复或与内置节点冲突：{node_id}")
        seen_ids.add(node_id)
        template = str(entry.get("url_template") or "").strip()
        if not template:
            raise ValueError("自定义节点必须填写 URL 模板")
        if not template.startswith(("http://", "https://")):
            raise ValueError("自定义节点 URL 模板必须以 http:// 或 https:// 开头")
        method = str(entry.get("method") or "GET").upper()
        if method not in ("GET", "POST"):
            raise ValueError("自定义节点 method 仅支持 GET 或 POST")
        if not isinstance(entry.get("enabled", True), bool):
            raise ValueError("自定义节点 enabled 必须是布尔值")
        if not isinstance(entry.get("token", ""), str):
            raise ValueError("自定义节点 token 必须是字符串")


__all__ = [
    "BUILTIN_NODES",
    "MASKED_SECRET",
    "MetadataFetchResult",
    "PtGenCandidate",
    "PtGenNodeDefinition",
    "PtGenQueryResult",
    "QUOTA",
    "build_candidates",
    "clean_search_title",
    "compose_description",
    "default_metadata_settings",
    "default_node_settings",
    "extract_douban_id",
    "extract_links_from_text",
    "extract_year",
    "fetch_metadata",
    "mask_metadata_settings",
    "node_catalog",
    "normalize_link",
    "parse_format_content",
    "parse_ptgen_body",
    "ptgen_summary",
    "query_ptgen",
    "resolve_nodes",
    "sanitize_url",
    "search_douban_link",
    "check_ptgen_nodes",
    "unmask_metadata_settings",
    "validate_metadata_config",
]

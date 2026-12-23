"""站点发布规范（内置只读目录，移植自 PTNexus go 分支 configs）。

- 目录：站点代码沿用现有 SiteKind 枚举，名称/域名来自 SITE_PROFILE_REGISTRY。
- 规范：`publish_site_configs.json` 内置 PTNexus 全部站点 YAML 配置（表单字段、
  标准化映射、来源解析器、查重参数、标签/匿名/静态字段规则与信息源隔离标记），
  随代码发布，不进入用户配置。
- 平台：通用 NexusPHP 表单与带站点钩子的特化流程可直接发种；缺少内置发布
  规范的站点在目录中保留但 `adapter_ready=False`（暂不支持发种）。
- 验证：7 个专用站点已完成联调并标记 `live_verified=True`（LIVE_VERIFIED）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

from backend.app.domain.site_config import SITE_PROFILE_REGISTRY, SiteKind

_DATA_PATH = Path(__file__).with_name("publish_site_configs.json")

# 站点类型 -> PTNexus 站点配置代码（同一站点不同历史代码的映射在此收敛）。
_CONFIG_CODE_BY_KIND: dict[str, str] = {
    "13CITY": "13city",
    "1PTBA": "1ptba",
    "52PT": "52pt",
    "AGSVPT": "agsv",
    "ALINGPT": "aling",
    "AUDIENCES": "audiences",
    "BAOZI": "baozi",
    "BTSCHOOL": "btschool",
    "CARPT": "carpt",
    "CBG": "cbg",
    "CHDBITS": "chdbits",
    "COLAPT": "colapt",
    "CRABPT": "crabpt",
    "CSPT": "cspt",
    "DRAGONHD": "dragonhd",
    "DUBHE": "dubhe",
    "FREEFARM": "pt0ffcc",
    "HAIDAN": "haidan",
    "HDAREA": "hdarea",
    "HDBAO": "hdbao",
    "HDCLONE": "hdclone",
    "HDDOLBY": "hddolby",
    "HDFANS": "hdfans",
    "HDHOME": "hdhome",
    "HDKYLIN": "hdkyl",
    "HDSKY": "hdsky",
    "HDTIME": "hdtime",
    "HDVIDEO": "hdvideo",
    "HHCLUB": "hhanclub",
    "HXPT": "hxpt",
    "ILOLICON": "ilolicon",
    "KEEPFRDS": "keepfrds",
    "KUFEI": "kufei",
    "KUNLUN": "yhpp",
    "LAJIDUI": "lajidui",
    "LEMONHD": "lemonhd",
    "LEMONHDNET": "lemon",
    "LINGYIN_CLUB": "soulvoice",
    "LONGPT": "longpt",
    "LUCKPT": "luckpt",
    "MARCH": "march",
    "MTEAM": "mteam",
    "MUXUEGE": "muxuege",
    "MYPT": "mypt",
    "NOVAHD": "novahd",
    "OSHEN": "oshen",
    "OURBITS": "ourbits",
    "PANDAPT": "pandapt",
    "PTCAFE": "ptcafe",
    "PTCHINA": "ptchina",
    "PTERCLUB": "pterclub",
    "PTFANS": "ptfans",
    "PTGTK": "gtkpw",
    "PTHOME": "pthome",
    "PTLGS": "ptlgs",
    "PTLOVER": "ptlover",
    "PTSBAO": "ptsbao",
    "PTSKIT": "ptskit",
    "PTZONE": "ptzone",
    "QINGWAPT": "qingwapt",
    "RAINGFH": "raingfh",
    "ROUSI_PRO": "rousi",
    "SEWERPT": "sewerpt",
    "SPRING_SUNDAY": "ssd",
    "SUNNY": "sunny",
    "TANGPT": "tangpt",
    "TCCF": "torrentccf",
    "TJUPT": "tjupt",
    "TMPT": "tmpt",
    "TTG": "ttg",
    "UBITS": "ubits",
    "UPXIN": "upxin",
    "WINTERSAKURA": "wintersakura",
    "XDYPT": "xdypt",
    "XINGYUNGE": "xingyunge",
    "YEMAPT": "yemapt",
    "YINGHUA": "yinghua",
    "ZHUQUE": "zhuque",
    "ZMPT": "zmpt",
}

# 需要专用适配器（非标准 NexusPHP 表单或专用交互流程）的平台。
_NON_NEXUSPHP_PLATFORMS: dict[str, str] = {
    "MTEAM": "mteam_api",
    "ROUSI_PRO": "peergo",
    "HXPT": "hxpt_api",
    "COLAPT": "colapt_api",
    "YEMAPT": "yemapt_api",
    "ZHUQUE": "zhuque_api",
    "TJUPT": "tjupt_custom",
}

_CUSTOM_PLATFORMS = frozenset(
    {
        "mteam_api",
        "peergo",
        "hxpt_api",
        "colapt_api",
        "yemapt_api",
        "zhuque_api",
        "tjupt_custom",
    }
)

# 已标记为 LIVE_VERIFIED 的 7 个专用适配器站点。
_LIVE_VERIFIED_CODES: frozenset[str] = frozenset(
    {
        "MTEAM",
        "ROUSI_PRO",
        "HXPT",
        "COLAPT",
        "YEMAPT",
        "ZHUQUE",
        "TJUPT",
    }
)

# 站点内置 `info_source_tag`（独立 infohash 隔离）；其余站点保持与源站同 infohash。
_INFO_SOURCE_TAGS: dict[str, str] = {
    "ROUSI_PRO": "ROUSI",
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _text_map(raw: Any) -> dict[str, str]:
    """把 YAML 映射转为非空字符串字典（对应 Go 的 mapStringMap）。"""
    if not isinstance(raw, dict):
        return {}
    result: dict[str, str] = {}
    for key, raw_value in raw.items():
        text = _text(raw_value)
        if text:
            result[str(key)] = text
    return result


def _nested_text_map(raw: Any) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict):
        return {}
    return {str(key): _text_map(value) for key, value in raw.items()}


def _text_slice(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple)):
        return tuple(text for item in raw if (text := _text(item)))
    text = _text(raw)
    return (text,) if text else ()


@dataclass(frozen=True, slots=True)
class SiteDupeCheckConfig:
    enabled: bool = False
    search_path: str = ""
    upload_path: str = ""
    search_area_param: str = ""
    search_area_value: str = ""
    search_areas: dict[str, str] = field(default_factory=dict)
    param_templates: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SiteAnonymousConfig:
    field: str = ""
    enabled_value: str = ""
    disabled_value: str = ""
    omit_when_disabled: bool = False


@dataclass(frozen=True, slots=True)
class SitePublishConfig:
    code: str
    site_name: str
    form_fields: dict[str, str]
    mappings: dict[str, dict[str, str]]
    source_parsers: dict[str, Any]
    upload_file_field: str
    anonymous: SiteAnonymousConfig
    tag_requires: dict[str, tuple[str, ...]]
    static_fields: dict[str, str]
    checkbox_tags: dict[str, str]
    checkbox_tag_value: str
    type_by_tag: dict[str, str]
    animation_type: dict[str, str]
    dupe_check: SiteDupeCheckConfig
    info_source_tag: str
    raw: dict[str, Any]


def _parse_anonymous(raw: Any, form_fields: dict[str, str]) -> SiteAnonymousConfig:
    if isinstance(raw, dict):
        return SiteAnonymousConfig(
            field=_text(raw.get("field")),
            enabled_value=_text(raw.get("enabled_value")),
            disabled_value=_text(raw.get("disabled_value")),
            omit_when_disabled=bool(raw.get("omit_when_disabled", False)),
        )
    # xdypt 的 YAML 用 form_fields.anonymous 声明字段名，按 NexusPHP 默认值提交 yes / 省略。
    field_name = _text(form_fields.get("anonymous"))
    if field_name:
        return SiteAnonymousConfig(
            field=field_name, enabled_value="yes", disabled_value="", omit_when_disabled=True
        )
    return SiteAnonymousConfig()


def _parse_dupe_check(raw: Any) -> SiteDupeCheckConfig:
    if not isinstance(raw, dict) or not bool(raw.get("enabled", False)):
        return SiteDupeCheckConfig()
    templates = _text_map(raw.get("param_templates"))
    if not templates:
        return SiteDupeCheckConfig()
    return SiteDupeCheckConfig(
        enabled=True,
        search_path=_text(raw.get("search_path")),
        upload_path=_text(raw.get("upload_path")),
        search_area_param=_text(raw.get("search_area_param")),
        search_area_value=_text(raw.get("search_area_value")),
        search_areas=_text_map(raw.get("search_areas")),
        param_templates=templates,
    )


@lru_cache(maxsize=1)
def _raw_payload() -> dict[str, Any]:
    data = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


@cache
def site_config_for_code(code: str | None) -> SitePublishConfig | None:
    if not code:
        return None
    sites = _raw_payload().get("sites")
    if not isinstance(sites, dict):
        return None
    raw = sites.get(code)
    if not isinstance(raw, dict):
        return None
    form_fields = _text_map(raw.get("form_fields"))
    mappings = _nested_text_map(raw.get("mappings"))
    tag_requires_raw = raw.get("tag_requires")
    tag_requires: dict[str, tuple[str, ...]] = {}
    if isinstance(tag_requires_raw, dict):
        for key, value in tag_requires_raw.items():
            tags = _text_slice(value)
            if tags:
                tag_requires[str(key)] = tags
    source_parsers = raw.get("source_parsers")
    return SitePublishConfig(
        code=code,
        site_name=_text(raw.get("site_name")),
        form_fields=form_fields,
        mappings=mappings,
        source_parsers=source_parsers if isinstance(source_parsers, dict) else {},
        upload_file_field=_text(raw.get("upload_file_field")),
        anonymous=_parse_anonymous(raw.get("anonymous"), form_fields),
        tag_requires=tag_requires,
        static_fields=_text_map(raw.get("static_fields")),
        checkbox_tags=_text_map(raw.get("checkbox_tags")),
        checkbox_tag_value=_text(raw.get("checkbox_tag_value")),
        type_by_tag=_text_map(raw.get("type_by_tag")),
        animation_type=_text_map(raw.get("animation_type")),
        dupe_check=_parse_dupe_check(raw.get("dupe_check")),
        info_source_tag=_text(raw.get("info_source_tag")),
        raw=raw,
    )


@lru_cache(maxsize=1)
def builtin_config_codes() -> frozenset[str]:
    sites = _raw_payload().get("sites")
    return frozenset(sites.keys()) if isinstance(sites, dict) else frozenset()


@lru_cache(maxsize=1)
def fallback_publish_runtime() -> tuple[bool, int, bool, dict[str, dict[str, tuple[str, ...]]]]:
    """返回 (启用降级, 最大深度, 无默认兜底时用 default, 降级链)。"""
    payload = _raw_payload()
    raw_cfg = payload.get("fallback_config")
    cfg: dict[str, Any] = raw_cfg if isinstance(raw_cfg, dict) else {}
    enabled = bool(cfg.get("enabled", True))
    try:
        max_depth = int(cfg.get("max_fallback_depth", 5))
    except (TypeError, ValueError):
        max_depth = 5
    if max_depth <= 0:
        max_depth = 5
    use_default = bool(cfg.get("use_default_on_failure", True))
    raw_chains = payload.get("fallback_chains")
    chains: dict[str, dict[str, tuple[str, ...]]] = {}
    if isinstance(raw_chains, dict):
        for param_type, per_param in raw_chains.items():
            if not isinstance(per_param, dict):
                continue
            parsed: dict[str, tuple[str, ...]] = {}
            for key, chain in per_param.items():
                items = _text_slice(chain)
                if items:
                    parsed[str(key)] = items
            if parsed:
                chains[str(param_type)] = parsed
    return enabled, max_depth, use_default, chains


@dataclass(frozen=True, slots=True)
class PublishSiteSpec:
    code: str
    display_name: str
    base_url: str
    platform: str
    adapter_ready: bool
    live_verified: bool
    info_source_tag: str | None
    config_code: str | None = None
    description_format: str = "bbcode"
    screenshot_min: int = 3
    screenshot_max: int = 6
    title_max_length: int = 120
    announce_path: str = "/announce.php"

    @property
    def announce_url(self) -> str:
        return f"{self.base_url.rstrip('/')}{self.announce_path}"

    @property
    def config(self) -> SitePublishConfig | None:
        return site_config_for_code(self.config_code)


def spec_for_kind(kind: SiteKind) -> PublishSiteSpec:
    profile = SITE_PROFILE_REGISTRY.get(kind)
    if profile is None:
        raise KeyError(kind)
    platform = _NON_NEXUSPHP_PLATFORMS.get(kind.value, "nexusphp")
    config_code = _CONFIG_CODE_BY_KIND.get(kind.value)
    config = site_config_for_code(config_code)
    info_tag = (
        _INFO_SOURCE_TAGS.get(kind.value) or (config.info_source_tag if config else "") or None
    )
    platform_ready = platform in _CUSTOM_PLATFORMS or platform == "nexusphp"
    return PublishSiteSpec(
        code=kind.value,
        display_name=profile.display_name,
        base_url=profile.base_url,
        platform=platform,
        adapter_ready=platform_ready and config is not None,
        live_verified=kind.value in _LIVE_VERIFIED_CODES,
        info_source_tag=info_tag,
        config_code=config_code,
        description_format="bbcode",
    )


def spec_for_code(code: str) -> PublishSiteSpec | None:
    try:
        kind = SiteKind(code)
    except ValueError:
        return None
    try:
        return spec_for_kind(kind)
    except KeyError:
        return None


def list_catalog() -> tuple[PublishSiteSpec, ...]:
    return tuple(spec_for_kind(kind) for kind in SiteKind if kind in SITE_PROFILE_REGISTRY)


__all__ = [
    "PublishSiteSpec",
    "SiteAnonymousConfig",
    "SiteDupeCheckConfig",
    "SitePublishConfig",
    "builtin_config_codes",
    "fallback_publish_runtime",
    "list_catalog",
    "site_config_for_code",
    "spec_for_code",
    "spec_for_kind",
]

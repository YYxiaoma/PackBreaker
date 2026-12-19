from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast
from urllib.parse import urljoin, urlsplit

import httpx2

from backend.app.domain.media_matching import ExternalMediaId
from backend.app.domain.site_adapter import (
    SiteAdapter,
    SiteConnectionResult,
    SiteSeedingList,
    SiteUserProfile,
    TorrentDetails,
    TorrentPayload,
)
from backend.app.domain.site_config import (
    SiteCredentialKind,
    SiteKind,
    normalize_site_base_url,
    required_site_credential_kind,
    trusted_site_base_url,
)
from backend.app.domain.site_search import (
    CandidateMeta,
    SearchMediaType,
    SearchPage,
    SearchQuery,
    SiteSearchCapabilities,
    normalize_candidate_meta,
)
from backend.app.infrastructure.adapters.candidate_specialized import (
    CandidateNexusPhpAdapter,
    CSPTAdapter,
    HaidanAdapter,
    HDAreaAdapter,
    HDCityAdapter,
    RetroFlixAdapter,
)
from backend.app.infrastructure.adapters.nexusphp import (
    HDTimeAdapter,
    HHClubAdapter,
    NexusPhpProfile,
)
from backend.app.infrastructure.adapters.rousi_pro import RousiProCandidateAdapter
from backend.app.infrastructure.adapters.site_errors import SiteAdapterError as SiteAdapterError
from backend.app.infrastructure.adapters.site_retry_after import retry_after_seconds

_MTEAM_SITE_ID = "mteam"
_MTEAM_DEFAULT_BASE_URL = "https://kp.m-team.cc"
_MTEAM_TORRENT_LIMIT_BYTES = 20 * 1024 * 1024
_MTEAM_MIN_REQUEST_INTERVAL_SECONDS = 90.0
_MTEAM_MAX_DOWNLOAD_REDIRECTS = 3
_MTEAM_ROLE_NAMES = {
    "1": "User",
    "2": "Power User",
    "3": "Elite User",
    "4": "Crazy User",
    "5": "Insane User",
    "6": "Veteran User",
    "7": "Extreme User",
    "8": "Ultimate User",
    "9": "mTorrent Master",
    "10": "VIP",
}

_MTEAM_DOWNLOAD_REDIRECT_HOST_SUFFIXES = ("m-team.cc", "halomt.com", "groueta.cc")
_IMDB_ID_RE = re.compile(r"tt\d{5,10}", re.IGNORECASE)
_DOUBAN_ID_RE = re.compile(r"\d{3,12}")

# NexusPHP profiles that share the reviewed web adapter wiring.
_CANDIDATE_NEXUS_KINDS = frozenset(
    {
        SiteKind.HDHOME,
        SiteKind.KEEPFRDS,
        SiteKind.UBITS,
        SiteKind.HDFANS,
        SiteKind.BTSCHOOL,
        SiteKind.PTTIME,
        SiteKind.LINGYIN_CLUB,
        SiteKind.PTERCLUB,
        SiteKind.AUDIENCES,
        SiteKind.SPRING_SUNDAY,
        SiteKind.HDDOLBY,
        SiteKind.U2,
        SiteKind.TANGPT,
        SiteKind.CARPT,
        SiteKind.N13CITY,
        SiteKind.N1PTBA,
        SiteKind.N52MOVIE,
        SiteKind.N52PT,
        SiteKind.AGSVPT,
        SiteKind.ALINGPT,
        SiteKind.BAOZI,
        SiteKind.BEITAI,
        SiteKind.BYRBT,
        SiteKind.CBG,
        SiteKind.CDY,
        SiteKind.CHDBITS,
        SiteKind.CNSCG,
        SiteKind.CYANBUG,
        SiteKind.DABAOJIAN,
        SiteKind.DAJIAO,
        SiteKind.DHTCLUB,
        SiteKind.DISCFAN,
        SiteKind.DRAGONHD,
        SiteKind.DSTUDIO,
        SiteKind.DUBHE,
        SiteKind.ECUSTPT,
        SiteKind.FHPT,
        SiteKind.FILEPT,
        SiteKind.FREEFARM,
        SiteKind.GAINBOUND,
        SiteKind.HARES,
        SiteKind.HD4FANS,
        SiteKind.HDAI,
        SiteKind.HDATMOS,
        SiteKind.HDDISK,
        SiteKind.HDKYLIN,
        SiteKind.HDPT,
        SiteKind.HDSKY,
        SiteKind.HDSTREET,
        SiteKind.HDUPT,
        SiteKind.HDVIDEO,
        SiteKind.HDZONE,
        SiteKind.HITPT,
        SiteKind.HSPT,
        SiteKind.HUDBT,
        SiteKind.ICC2022,
        SiteKind.ITZMX,
        SiteKind.JOYHD,
        SiteKind.KUFEI,
        SiteKind.KUNLUN,
        SiteKind.LAJIDUI,
        SiteKind.LEMONHD,
        SiteKind.LEMONHDNET,
        SiteKind.LEMONHDORG,
        SiteKind.MARCH,
        SiteKind.MOECAT,
        SiteKind.MUXUEGE,
        SiteKind.MYPT,
        SiteKind.NANYANGPT,
        SiteKind.NOVAHD,
        SiteKind.NPUPT,
        SiteKind.NWSUAF6,
        SiteKind.OURBITS,
        SiteKind.PT99,
        SiteKind.PTCHINA,
        SiteKind.PTDREAM,
        SiteKind.PTGTK,
        SiteKind.PTHOME,
        SiteKind.PTLGS,
        SiteKind.PTMSG,
        SiteKind.PTSBAO,
        SiteKind.PTVICOMO,
        SiteKind.PTZONE,
        SiteKind.QINGYINGPT,
        SiteKind.RAILGUNPT,
        SiteKind.RAINGFH,
        SiteKind.RS,
        SiteKind.SBPT,
        SiteKind.SEWERPT,
        SiteKind.SHARKPT,
        SiteKind.SJTU,
        SiteKind.STSPT,
        SiteKind.TCCF,
        SiteKind.TEY,
        SiteKind.TJUPT,
        SiteKind.TLFBITS,
        SiteKind.TMPT,
        SiteKind.TOKYOPT,
        SiteKind.TOSKY,
        SiteKind.ULTRAHD,
        SiteKind.WHUPT,
        SiteKind.WINTERSAKURA,
        SiteKind.XDYPT,
        SiteKind.XINGWAN,
        SiteKind.XINGYUNGE,
        SiteKind.YINGK,
        SiteKind.YINGUSKG,
        SiteKind.ZRPT,
        SiteKind.COLAPT,
        SiteKind.CRABPT,
        SiteKind.HDBAO,
        SiteKind.HDCLONE,
        SiteKind.HXPT,
        SiteKind.ILOLICON,
        SiteKind.LONGPT,
        SiteKind.LUCKPT,
        SiteKind.OSHEN,
        SiteKind.PANDAPT,
        SiteKind.PTCAFE,
        SiteKind.PTFANS,
        SiteKind.PTLOVER,
        SiteKind.PTSKIT,
        SiteKind.QINGWAPT,
        SiteKind.SUNNY,
        SiteKind.TTG,
        SiteKind.UPXIN,
        SiteKind.YEMAPT,
        SiteKind.YINGHUA,
        SiteKind.ZHUQUE,
        SiteKind.ZMPT,
    }
)

# Peak-hour slow detail pages should not raise the search or connection timeout.
# Only these PENDING sites use this vetted details budget; other methods keep the
# persisted timeout and no site activation or download permission is changed.
_CANDIDATE_DETAIL_TIMEOUT_SECONDS: dict[SiteKind, float] = {
    SiteKind.PTERCLUB: 90.0,
    SiteKind.HDDOLBY: 90.0,
}

# Positions are counted from the rightmost torrent-table cell. These sites
# have layouts that differ from the NexusPHP baseline (extra or fewer columns).
# Never apply their offsets to other profiles.
_CANDIDATE_NEXUS_COLUMNS: dict[SiteKind, tuple[int, int, int, int]] = {
    # date, size, seeders, leechers
    SiteKind.HDHOME: (7, 6, 5, 4),
    SiteKind.UBITS: (7, 6, 5, 4),
    SiteKind.PTTIME: (8, 7, 6, 5),
    # Real U2 eight-column results: size is fourth from right, followed by
    # seeders / leechers / downloaded. The default size offset silently
    # discarded all 19 actual sizes in a 2026-10-09 read-only probe.
    SiteKind.U2: (5, 4, 3, 2),
    # 2026-10-10 live Audiences ten-column search: all 16 torrent rows put
    # date at -7 and size at -6. The generic -6/-5 mapping lost both fields.
    # Seeders/leechers remain at -4/-3; do not affect other NexusPHP sites.
    SiteKind.AUDIENCES: (7, 6, 4, 3),
    # 2026-10-11 live HDDolby ten-cell search: 9/9 sizes occupy -6 and
    # dates occupy -7; seeders / leechers remain -4 / -3. Keep site-scoped.
    SiteKind.HDDOLBY: (7, 6, 4, 3),
}


class SiteAdapterFactory:
    def __init__(self, *, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    def create(
        self,
        *,
        kind: SiteKind,
        base_url: str,
        credential_kind: SiteCredentialKind,
        credential: str,
        download_cookie: str | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str | None = None,
        browser_emulation_enabled: bool = False,
        proxy_url: str | None = None,
    ) -> SiteAdapter:
        if credential_kind is not required_site_credential_kind(kind):
            raise ValueError("站点类型与凭证类型不匹配")
        if download_cookie is not None and kind is not SiteKind.ROUSI_PRO:
            raise ValueError("该站点不支持独立下载 Cookie")
        if kind is SiteKind.MTEAM:
            return MTeamAdapter(
                credential,
                base_url=base_url,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.HDTIME:
            return HDTimeAdapter(
                credential,
                base_url=base_url,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.HHCLUB:
            return HHClubAdapter(
                credential,
                base_url=base_url,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.ROUSI_PRO:
            return RousiProCandidateAdapter(
                credential,
                base_url=normalize_site_base_url(kind, base_url),
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                proxy_url=proxy_url,
                download_cookie=download_cookie,
            )
        if kind is SiteKind.HDAREA:
            return HDAreaAdapter(
                credential,
                base_url=normalize_site_base_url(kind, base_url),
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.HDCITY:
            origin = normalize_site_base_url(kind, base_url)
            return HDCityAdapter(
                credential,
                profile=NexusPhpProfile(
                    site_id="hdcity",
                    default_base_url=trusted_site_base_url(SiteKind.HDCITY),
                    timezone_offset_minutes=480,
                    min_request_interval_seconds=2.0,
                    require_valid_torrent_metainfo=True,
                ),
                base_url=origin,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.RETROFLIX:
            origin = normalize_site_base_url(kind, base_url)
            return RetroFlixAdapter(
                credential,
                profile=NexusPhpProfile(
                    site_id="retroflix",
                    default_base_url=trusted_site_base_url(SiteKind.RETROFLIX),
                    timezone_offset_minutes=0,
                    min_request_interval_seconds=2.0,
                    require_valid_torrent_metainfo=True,
                ),
                base_url=origin,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.CSPT:
            origin = normalize_site_base_url(kind, base_url)
            return CSPTAdapter(
                credential,
                profile=NexusPhpProfile(
                    site_id="cspt",
                    default_base_url=trusted_site_base_url(SiteKind.CSPT),
                    timezone_offset_minutes=480,
                    min_request_interval_seconds=2.0,
                    require_valid_torrent_metainfo=True,
                ),
                base_url=origin,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        if kind is SiteKind.HAIDAN:
            origin = normalize_site_base_url(kind, base_url)
            return HaidanAdapter(
                credential,
                profile=NexusPhpProfile(
                    site_id="haidan",
                    default_base_url=trusted_site_base_url(SiteKind.HAIDAN),
                    timezone_offset_minutes=480,
                    min_request_interval_seconds=2.0,
                    require_valid_torrent_metainfo=True,
                ),
                base_url=origin,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        if kind in _CANDIDATE_NEXUS_KINDS:
            # Fail closed for direct factory callers too: never send a Cookie
            # to a host supplied outside the reviewed SiteProfileRegistry.
            origin = normalize_site_base_url(kind, base_url)
            date_offset, size_offset, seeders_offset, leechers_offset = (
                _CANDIDATE_NEXUS_COLUMNS.get(kind, (6, 5, 4, 3))
            )
            return CandidateNexusPhpAdapter(
                credential,
                profile=NexusPhpProfile(
                    site_id=kind.value.lower(),
                    default_base_url=trusted_site_base_url(kind),
                    timezone_offset_minutes=8 * 60,
                    date_cell_from_end=date_offset,
                    size_cell_from_end=size_offset,
                    seeders_cell_from_end=seeders_offset,
                    leechers_cell_from_end=leechers_offset,
                    min_request_interval_seconds=2.0,
                    require_valid_torrent_metainfo=True,
                    # HDDolby may take longer to render a details page during
                    # busy periods. Keep search, auth and torrent fetch capped
                    # by their existing per-request timeout.
                    detail_timeout_seconds=90.0 if kind is SiteKind.HDDOLBY else None,
                    douban_search_area=(
                        "5" if kind in {SiteKind.OURBITS, SiteKind.TJUPT} else None
                    ),
                ),
                base_url=origin,
                transport=self._transport,
                timeout_seconds=timeout_seconds,
                details_timeout_seconds=max(
                    timeout_seconds,
                    _CANDIDATE_DETAIL_TIMEOUT_SECONDS.get(kind, timeout_seconds),
                ),
                user_agent=user_agent,
                browser_emulation_enabled=browser_emulation_enabled,
                proxy_url=proxy_url,
            )
        raise ValueError("暂不支持该站点类型")


def _mteam_error_hint(content: bytes) -> str:
    """从非 bencode 的下载响应里提炼一句可展示提示（只认 JSON 的 message/msg/error）。"""

    if not content.startswith(b"{"):
        return ""
    try:
        parsed = json.loads(content[:2048].decode("utf-8", "replace"))
    except (ValueError, TypeError):
        return ""
    if not isinstance(parsed, Mapping):
        return ""
    for key in ("message", "msg", "error"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())[:80]
            return f"（站点返回：{text}）"
    return ""


class MTeamAdapter:
    """M-Team 官方 API 的只读适配器边界；不持久化 API Key 或下载 URL。"""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = _MTEAM_DEFAULT_BASE_URL,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout_seconds: float = 10.0,
        proxy_url: str | None = None,
        max_torrent_bytes: int = _MTEAM_TORRENT_LIMIT_BYTES,
    ) -> None:
        if not api_key.strip():
            raise ValueError("M-Team API Key 不能为空")
        if timeout_seconds <= 0:
            raise ValueError("M-Team timeout 必须为正数")
        if max_torrent_bytes <= 0:
            raise ValueError("torrent payload 上限必须为正数")
        self._api_key = api_key
        (
            self._site_origin,
            self._base_url,
            self._base_host,
            self._download_host_suffix,
        ) = _normalize_mteam_origins(base_url)
        self._transport = transport
        self._timeout_seconds = timeout_seconds
        self._proxy_url = proxy_url
        self._max_torrent_bytes = max_torrent_bytes

    async def capabilities(self) -> SiteSearchCapabilities:
        return SiteSearchCapabilities(
            supports_imdb_id=True,
            supports_douban_id=True,
            supports_category=True,
            supports_pagination=True,
            supports_detail_file_list=False,
            requires_download_token=True,
            min_request_interval_seconds=_MTEAM_MIN_REQUEST_INTERVAL_SECONDS,
            search_results_are_complete=True,
            max_verification_candidates=1,
        )

    async def test_connection(self) -> SiteConnectionResult:
        data = await self._post_api("/api/member/profile")
        if not isinstance(data, Mapping):
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team profile 响应格式无效")
        return SiteConnectionResult(_MTEAM_SITE_ID)

    async def fetch_user_profile(self) -> SiteUserProfile:
        data = await self._post_api("/api/member/profile")
        if not isinstance(data, Mapping):
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team profile 响应格式无效")
        sources = _mteam_profile_sources(data)
        uploaded = _first_nonnegative_int(sources, "uploaded", "upload", "uploadedBytes")
        downloaded = _first_nonnegative_int(sources, "downloaded", "download", "downloadedBytes")
        ratio = _first_nonnegative_float(sources, "ratio", "shareRatio", "shareRate")
        if ratio is None and uploaded is not None and downloaded not in {None, 0}:
            ratio = uploaded / downloaded
        profile = SiteUserProfile(
            site_id=_MTEAM_SITE_ID,
            uid=_first_text(sources, "id", "uid", "userId", max_length=128),
            username=_first_text(sources, "username", "name", "userName", max_length=256),
            user_level=_mteam_user_level(sources),
            real_uploaded_bytes=_first_nonnegative_int(
                sources, "realUploaded", "realUpload", "realUploadedBytes"
            ),
            real_downloaded_bytes=_first_nonnegative_int(
                sources, "realDownloaded", "realDownload", "realDownloadedBytes"
            ),
            uploaded_bytes=uploaded,
            downloaded_bytes=downloaded,
            ratio=ratio,
            torrents_posted=_first_nonnegative_int(
                sources, "torrentCount", "torrents", "publishedCount", "uploadCount"
            ),
            seeding_count=_first_nonnegative_int(sources, "seeding", "seedingCount", "seedCount"),
            seeding_size_bytes=_first_nonnegative_int(
                sources, "seedingSize", "seedingSizeBytes", "seedSize"
            ),
            bonus=_first_nonnegative_float(sources, "bonus", "bonusPoints", "magic"),
            seeding_points=_first_nonnegative_float(
                sources, "seedingPoints", "seedPoints", "seedBonus"
            ),
            bonus_per_hour=_first_nonnegative_float(
                sources, "bonusPerHour", "hourlyBonus", "bonusHour"
            ),
            join_time=_first_aware_datetime(sources, "joinTime", "join_time", "createdDate"),
            last_access_at=_first_aware_datetime(
                sources, "lastAccessAt", "last_access_at", "lastBrowse", "lastLogin"
            ),
            hnr_count=_first_nonnegative_int(
                sources, "hnrCount", "hnrUnsatisfied", "hnrPreWarning"
            ),
            message_count=_first_nonnegative_int(
                sources, "messageCount", "unreadMessages", "unreadMessageCount"
            ),
        )
        if profile.username is not None and (
            profile.torrents_posted is None
            or (profile.seeding_count is None and profile.seeding_size_bytes is None)
        ):
            # PT-Depiler reads all three values from myPeerStatistics. The
            # profile endpoint can already contain seeding fields while the
            # publication count remains absent, so request this endpoint when
            # any required statistic is missing and preserve fields already read.
            try:
                peer_data = await self._post_api("/api/tracker/myPeerStatistics")
                if isinstance(peer_data, Mapping):
                    profile = replace(
                        profile,
                        torrents_posted=(
                            profile.torrents_posted
                            if profile.torrents_posted is not None
                            else _optional_nonnegative_int(peer_data.get("uploadCount"))
                        ),
                        seeding_count=(
                            profile.seeding_count
                            if profile.seeding_count is not None
                            else _optional_nonnegative_int(peer_data.get("seederCount"))
                        ),
                        seeding_size_bytes=(
                            profile.seeding_size_bytes
                            if profile.seeding_size_bytes is not None
                            else _optional_nonnegative_int(peer_data.get("seederSize"))
                        ),
                    )
            except SiteAdapterError:
                pass
        if profile.username is not None and profile.bonus_per_hour is None:
            try:
                bonus_data = await self._post_api("/api/tracker/mybonus")
                if isinstance(bonus_data, Mapping):
                    formula_params = bonus_data.get("formulaParams")
                    if isinstance(formula_params, Mapping):
                        profile = replace(
                            profile,
                            bonus_per_hour=_optional_nonnegative_float(
                                formula_params.get("finalBs")
                            ),
                        )
            except SiteAdapterError:
                pass
        if profile.username is not None and profile.message_count is None:
            try:
                message_data = await self._post_api("/api/msg/notify/statistic")
                if isinstance(message_data, Mapping):
                    profile = replace(
                        profile,
                        message_count=_optional_nonnegative_int(message_data.get("unMake")),
                    )
            except SiteAdapterError:
                pass
        return profile

    async def search(self, query: SearchQuery) -> SearchPage:
        payload: dict[str, object] = {
            "pageNumber": query.page,
            "pageSize": query.page_size,
            "mode": _mteam_mode(query.media_type),
        }
        if query.query_text:
            payload["keyword"] = query.query_text
        for external_id in query.external_ids:
            if external_id.namespace == "imdb":
                payload["imdb"] = f"https://www.imdb.com/title/{external_id.value}/"
            elif external_id.namespace == "douban":
                payload["douban"] = f"https://movie.douban.com/subject/{external_id.value}/"

        data = await self._post_api("/api/torrent/search", json=payload)
        if not isinstance(data, Mapping):
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team 搜索响应格式无效")
        raw_items = data.get("data")
        if not isinstance(raw_items, list):
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team 搜索结果列表格式无效")
        items = tuple(_parse_mteam_candidate(item) for item in raw_items)
        total_hint = _optional_nonnegative_int(data.get("total"))
        has_more = total_hint is not None and query.page * query.page_size < total_hint
        return SearchPage(_MTEAM_SITE_ID, query.page, items, has_more, total_hint)

    async def list_seeding(self, cursor: str | None = None) -> SiteSeedingList:
        return SiteSeedingList(supported=False)

    async def fetch_details(self, torrent_id: str) -> TorrentDetails:
        normalized_id = _validate_torrent_id(torrent_id)
        data = await self._post_api("/api/torrent/detail", form={"id": normalized_id})
        return TorrentDetails(_parse_mteam_candidate(data))

    async def fetch_torrent(self, torrent_id: str) -> TorrentPayload:
        normalized_id = _validate_torrent_id(torrent_id)
        token_data = await self._post_api("/api/torrent/genDlToken", form={"id": normalized_id})
        if not isinstance(token_data, str):
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team 下载令牌响应格式无效")
        download_url = self._validate_download_url(token_data)
        content = await self._download_bounded(download_url)
        if not content.startswith(b"d"):
            # 下载地址偶发返回 JSON 错误页（限流/登录失效/风控）。不校验的话会
            # 被当成 torrent 继续往下传，最终只报一个没头没尾的解析失败。
            raise SiteAdapterError(
                "SITE_INVALID_RESPONSE",
                f"M-Team torrent 下载响应不是 bencode 内容{_mteam_error_hint(content)}",
            )
        return TorrentPayload(_MTEAM_SITE_ID, normalized_id, content)

    async def _post_api(
        self,
        path: str,
        *,
        json: Mapping[str, object] | None = None,
        form: Mapping[str, str] | None = None,
    ) -> object:
        headers = {
            "Accept": "application/json",
            "Origin": self._site_origin,
            "x-api-key": self._api_key,
        }
        try:
            async with httpx2.AsyncClient(
                headers=headers,
                timeout=self._timeout_seconds,
                follow_redirects=False,
                transport=self._transport,
                proxy=self._proxy_url,
            ) as client:
                response = await client.post(f"{self._base_url}{path}", json=json, data=form)
        except (httpx2.TimeoutException, httpx2.NetworkError) as exc:
            raise SiteAdapterError(
                "SITE_UNAVAILABLE", "M-Team 连接失败或超时", retryable=True
            ) from exc
        except httpx2.HTTPError as exc:
            raise SiteAdapterError(
                "SITE_HTTP_ERROR", "M-Team HTTP 请求失败", retryable=True
            ) from exc
        self._raise_for_http_status(response)
        try:
            envelope = response.json()
        except (ValueError, TypeError) as exc:
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team API 响应不是有效 JSON") from exc
        if not isinstance(envelope, Mapping):
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team API envelope 格式无效")
        code = str(envelope.get("code", ""))
        if code not in {"0", "200"}:
            if code in {"401", "403"}:
                raise SiteAdapterError("SITE_AUTH_FAILED", "M-Team API Key 无效或权限不足")
            raise SiteAdapterError("SITE_API_REJECTED", "M-Team API 拒绝请求")
        if "data" not in envelope:
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team API 响应缺少 data")
        return envelope["data"]

    def _raise_for_http_status(self, response: httpx2.Response) -> None:
        if response.status_code == 404:
            # 与 NexusPHP 对齐：只有明确的资源不存在才能判为站侧删种。
            raise SiteAdapterError("SITE_NOT_FOUND", "M-Team 该资源不存在")
        if response.status_code in {401, 403}:
            raise SiteAdapterError("SITE_AUTH_FAILED", "M-Team API Key 无效或权限不足")
        if response.status_code == 429:
            raise SiteAdapterError(
                "SITE_RATE_LIMITED",
                "M-Team API 请求达到限流",
                retryable=True,
                retry_after_seconds=_retry_after_seconds(response),
            )
        if response.status_code >= 500:
            raise SiteAdapterError("SITE_UNAVAILABLE", "M-Team API 暂时不可用", retryable=True)
        if response.status_code != 200:
            raise SiteAdapterError("SITE_HTTP_ERROR", "M-Team API 返回异常状态")

    def _validate_download_url(self, value: str) -> str:
        try:
            parsed = urlsplit(value.strip())
            host = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise SiteAdapterError("SITE_DOWNLOAD_URL_INVALID", "M-Team 下载 URL 无效") from exc
        if (
            parsed.scheme != "https"
            or host is None
            or port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or not _host_matches_suffix(host, self._download_host_suffix)
        ):
            raise SiteAdapterError("SITE_DOWNLOAD_URL_INVALID", "M-Team 下载 URL 不在允许域")
        return value.strip()

    @staticmethod
    def _validate_download_redirect_url(value: str) -> str:
        try:
            parsed = urlsplit(value.strip())
            host = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise SiteAdapterError(
                "SITE_DOWNLOAD_URL_INVALID", "M-Team 下载重定向 URL 无效"
            ) from exc
        if (
            parsed.scheme != "https"
            or host is None
            or port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or not any(
                _host_matches_suffix(host, suffix)
                for suffix in _MTEAM_DOWNLOAD_REDIRECT_HOST_SUFFIXES
            )
        ):
            raise SiteAdapterError("SITE_DOWNLOAD_URL_INVALID", "M-Team 下载重定向 URL 不在允许域")
        return value.strip()

    async def _download_bounded(self, download_url: str) -> bytes:
        chunks: list[bytes] = []
        total = 0
        try:
            current_url = download_url
            redirect_count = 0
            async with httpx2.AsyncClient(
                timeout=self._timeout_seconds,
                follow_redirects=False,
                transport=self._transport,
                proxy=self._proxy_url,
            ) as client:
                while True:
                    async with client.stream("GET", current_url) as response:
                        if response.status_code in {301, 302, 303, 307, 308}:
                            location = response.headers.get("location")
                            if location is None or redirect_count >= _MTEAM_MAX_DOWNLOAD_REDIRECTS:
                                raise SiteAdapterError(
                                    "SITE_TORRENT_FETCH_FAILED",
                                    "M-Team torrent 下载重定向无效或次数过多",
                                )
                            current_url = self._validate_download_redirect_url(
                                urljoin(current_url, location)
                            )
                            redirect_count += 1
                            continue
                        if response.status_code >= 500:
                            raise SiteAdapterError(
                                "SITE_UNAVAILABLE",
                                "M-Team torrent 下载暂时不可用",
                                retryable=True,
                            )
                        if response.status_code != 200:
                            raise SiteAdapterError(
                                "SITE_TORRENT_FETCH_FAILED", "M-Team torrent 下载失败"
                            )
                        length = _optional_nonnegative_int(response.headers.get("content-length"))
                        if length is not None and length > self._max_torrent_bytes:
                            raise SiteAdapterError(
                                "SITE_TORRENT_TOO_LARGE", "M-Team torrent 超过大小上限"
                            )
                        async for chunk in _response_chunks(response):
                            total += len(chunk)
                            if total > self._max_torrent_bytes:
                                raise SiteAdapterError(
                                    "SITE_TORRENT_TOO_LARGE", "M-Team torrent 超过大小上限"
                                )
                            chunks.append(chunk)
                        break
        except SiteAdapterError:
            raise
        except (httpx2.TimeoutException, httpx2.NetworkError) as exc:
            raise SiteAdapterError(
                "SITE_UNAVAILABLE", "M-Team torrent 下载失败或超时", retryable=True
            ) from exc
        except httpx2.HTTPError as exc:
            raise SiteAdapterError(
                "SITE_TORRENT_FETCH_FAILED", "M-Team torrent HTTP 请求失败"
            ) from exc
        content = b"".join(chunks)
        if not content:
            raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team torrent payload 为空")
        return content


async def _response_chunks(response: httpx2.Response) -> AsyncIterator[bytes]:
    async for chunk in response.aiter_bytes():
        if chunk:
            yield chunk


def _normalize_mteam_origins(value: str) -> tuple[str, str, str, str]:
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError("M-Team 站点 base URL 无效") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("M-Team 站点 base URL 必须是无凭证、无路径的 HTTPS origin")
    host = parsed.hostname.casefold()
    if port not in {None, 443} or not (host == "m-team.cc" or host.endswith(".m-team.cc")):
        raise ValueError("M-Team 站点地址必须位于 https://*.m-team.cc")
    site_origin = f"https://{host}"
    api_host = "api.m-team.cc"
    return site_origin, f"https://{api_host}", api_host, "m-team.cc"


def _host_matches_suffix(host: str, suffix: str) -> bool:
    normalized = host.casefold().rstrip(".")
    return normalized == suffix or normalized.endswith(f".{suffix}")


def _mteam_mode(media_type: SearchMediaType) -> str:
    if media_type is SearchMediaType.MOVIE:
        return "movie"
    if media_type is SearchMediaType.TV:
        return "tvshow"
    return "normal"


def _validate_torrent_id(value: str) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > 64 or not normalized.isdecimal():
        raise ValueError("M-Team torrent ID 必须是有限长度十进制 ID")
    return normalized


def _parse_mteam_candidate(value: object) -> CandidateMeta:
    if not isinstance(value, Mapping):
        raise SiteAdapterError("SITE_INVALID_RESPONSE", "M-Team torrent 条目格式无效")
    torrent_id = _required_text(value.get("id"), "torrent ID", max_length=64)
    display_name = _required_text(value.get("name"), "torrent 标题", max_length=1024)
    status = value.get("status")
    status_mapping = status if isinstance(status, Mapping) else {}
    return normalize_candidate_meta(
        site_id=_MTEAM_SITE_ID,
        torrent_id=torrent_id,
        display_name=display_name,
        total_size=_optional_nonnegative_int(value.get("size")),
        published_at=_optional_aware_datetime(value.get("createdDate")),
        category=_optional_text(value.get("category"), max_length=128),
        seeders=_optional_nonnegative_int(status_mapping.get("seeders")),
        leechers=_optional_nonnegative_int(status_mapping.get("leechers")),
        external_ids=_extract_external_ids(value),
    )


def _extract_external_ids(value: Mapping[object, object]) -> tuple[ExternalMediaId, ...]:
    result: list[ExternalMediaId] = []
    imdb = _optional_text(value.get("imdb"), max_length=512)
    if imdb is not None and (match := _IMDB_ID_RE.search(imdb)) is not None:
        result.append(ExternalMediaId("imdb", match.group(0).casefold()))
    douban = _optional_text(value.get("douban"), max_length=512)
    if douban is not None and (match := _DOUBAN_ID_RE.search(douban)) is not None:
        result.append(ExternalMediaId("douban", match.group(0)))
    return tuple(result)


def _required_text(value: object, label: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise SiteAdapterError("SITE_INVALID_RESPONSE", f"M-Team {label}格式无效")
    normalized = value.strip()
    if not normalized or len(normalized) > max_length:
        raise SiteAdapterError("SITE_INVALID_RESPONSE", f"M-Team {label}格式无效")
    return normalized


def _optional_text(value: object, *, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized if normalized and len(normalized) <= max_length else None


def _optional_nonnegative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if not isinstance(value, str):
        # int(1.75) silently becomes 1; a fractional count/byte size is not
        # a verified integer statistic, even when the JSON parser accepts it.
        return None
    normalized = value.strip()
    if not normalized.isascii() or not normalized.isdecimal():
        return None
    try:
        return int(normalized)
    except ValueError:
        return None


def _optional_nonnegative_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(cast(Any, value))
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if 0 <= parsed < float("inf") else None


def _mteam_profile_sources(value: Mapping[object, object]) -> tuple[Mapping[object, object], ...]:
    # Profile metadata and statistics may be nested under more than one
    # documented profile/status envelope. Never recurse into arbitrary JSON
    # fields such as search results, user-generated records, or lists.
    keys = ("member", "user", "profile", "status", "stats", "memberCount", "memberStatus")
    sources: list[Mapping[object, object]] = []
    pending: list[tuple[Mapping[object, object], int]] = [(value, 0)]
    seen: set[int] = set()
    while pending and len(sources) < 24:
        source, depth = pending.pop(0)
        if id(source) in seen:
            continue
        seen.add(id(source))
        sources.append(source)
        if depth < 3:
            for key in keys:
                nested = source.get(key)
                if isinstance(nested, Mapping):
                    pending.append((nested, depth + 1))
    return tuple(sources)


def _mteam_user_level(sources: tuple[Mapping[object, object], ...]) -> str | None:
    role = _first_text(sources, "role", "userRole", max_length=64)
    if (mapped := _mteam_role_name(role)) is not None:
        return mapped
    return _first_named_level(sources)


def _first_named_level(sources: tuple[Mapping[object, object], ...]) -> str | None:
    # 等级 ID 不等于站点等级名称。没有官方名称时保持未知，不猜测各站点等级表。
    for key in (
        "userClassName",
        "userLevelName",
        "levelName",
        "className",
        "groupName",
        "userGroupName",
        "userClass",
        "level",
    ):
        for source in sources:
            name = _optional_text(source.get(key), max_length=256)
            if name is not None and not name.isdecimal():
                return name
    return None


def _first_text(
    sources: tuple[Mapping[object, object], ...],
    *keys: str,
    max_length: int,
) -> str | None:
    for source in sources:
        for key in keys:
            if (value := _optional_text(source.get(key), max_length=max_length)) is not None:
                return value
    return None


def _first_nonnegative_int(sources: tuple[Mapping[object, object], ...], *keys: str) -> int | None:
    for source in sources:
        for key in keys:
            if (value := _optional_nonnegative_int(source.get(key))) is not None:
                return value
    return None


def _mteam_role_name(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if normalized in _MTEAM_ROLE_NAMES:
        return _MTEAM_ROLE_NAMES[normalized]
    return _MTEAM_ROLE_NAMES.get(normalized)


def _first_aware_datetime(
    sources: tuple[Mapping[object, object], ...], *keys: str
) -> datetime | None:
    for source in sources:
        for key in keys:
            if (value := _optional_aware_datetime(source.get(key))) is not None:
                return value
    return None


def _first_nonnegative_float(
    sources: tuple[Mapping[object, object], ...], *keys: str
) -> float | None:
    for source in sources:
        for key in keys:
            if (value := _optional_nonnegative_float(source.get(key))) is not None:
                return value
    return None


def _optional_aware_datetime(value: object) -> datetime | None:
    # M-Team's PT-Depiler definition parses createdDate/lastBrowse with the
    # site's +0800 timezone. API responses can contain ISO strings without an
    # offset or Unix timestamps; normalize these documented profile values
    # rather than silently dropping them from the overview/detail response.
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if not 0 <= timestamp < 4_102_444_800_000:
            return None
        if timestamp >= 100_000_000_000:
            timestamp /= 1000
        try:
            return datetime.fromtimestamp(timestamp, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if normalized.isascii() and normalized.isdecimal():
        try:
            timestamp = int(normalized)
        except ValueError:
            return None
        if timestamp >= 100_000_000_000:
            timestamp /= 1000
        if not 0 <= timestamp < 4_102_444_800:
            return None
        try:
            return datetime.fromtimestamp(timestamp, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
    return parsed


def _retry_after_seconds(response: httpx2.Response) -> float | None:
    """Compatibility entry for M-Team and older adapter contract tests."""
    return retry_after_seconds(response)

"""非 NexusPHP 站点的发种适配器骨架。

这里只实现与站点 API/自定义表单通信的通用协议层：鉴权头、CSRF、multipart/JSON
提交与结果解析。字段映射沿用 `publish_site_rules` 生成的站点规范字段。

当前状态：7 个专用平台均标记 LIVE_VERIFIED（与 publish_sites 的 live_verified 保持一致）。
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import urljoin

import httpx2

from backend.app.infrastructure.adapters.publish_nexusphp import (
    PublishSiteError,
    PublishSubmitResult,
)


def _cookie_value(cookie: str, name: str) -> str:
    for part in (cookie or "").split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key.strip().lower() == name.lower():
            return value.strip()
    return ""


def _first_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return ""


def _iter_mapping(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _iter_mapping(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _iter_mapping(item)


def _find_id(value: Any) -> str:
    for mapping in _iter_mapping(value):
        for key in ("id", "torrent_id", "torrentId", "torrentID"):
            candidate = _first_text(mapping.get(key))
            if candidate and candidate.isdigit():
                return candidate
    return ""


def _find_url(value: Any) -> str:
    for mapping in _iter_mapping(value):
        for key in ("detail_url", "detailUrl", "publish_url", "url", "download_url"):
            candidate = _first_text(mapping.get(key))
            if candidate.startswith(("http://", "https://", "/")):
                return candidate
    return ""


class CustomPublishClient:
    """按站点平台分发到专用 API/表单提交流程。"""

    def __init__(
        self,
        *,
        platform: str,
        base_url: str,
        cookie: str,
        timeout_seconds: float = 20.0,
        config: Mapping[str, Any] | None = None,
        form_fields: Mapping[str, str] | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        idempotency_key: str | None = None,
    ) -> None:
        self._platform = platform
        self._base_url = base_url.rstrip("/")
        self._cookie = cookie or ""
        self._timeout = timeout_seconds
        self._config = dict(config or {})
        self._form_fields = dict(form_fields or {})
        self._transport = transport
        self._idempotency_key = idempotency_key

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return urljoin(self._base_url + "/", path.lstrip("/"))

    def _base_headers(self, *, referer: str = "") -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Cookie": self._cookie,
            "User-Agent": "PackBreaker/1.4 (+publish adapter)",
        }
        if referer:
            headers["Referer"] = referer
        header = str(self._config.get("api_key_header") or "X-API-Key")
        if self._platform in {"mteam_api", "colapt_api"}:
            headers[header] = (
                _cookie_value(self._cookie, "api_key")
                or _cookie_value(self._cookie, "apikey")
                or self._cookie.strip()
            )
            return headers
        api_key = _cookie_value(self._cookie, "api_key") or _cookie_value(self._cookie, "apikey")
        if api_key:
            headers[header] = api_key
        return headers

    def _fields(self, title: str, subtitle: str, description: str) -> dict[str, str]:
        fields = dict(self._form_fields)
        defaults = {
            "name": title,
            "title": title,
            "small_descr": subtitle,
            "descr": description,
            "description": description,
            "technical_info": str(fields.get("technical_info") or ""),
        }
        for key, value in defaults.items():
            if key not in fields and value:
                fields[key] = value
        return {key: str(value) for key, value in fields.items() if str(value).strip()}

    @staticmethod
    def _mapping_key(prefix: str, value: str) -> str:
        text = value.strip().lower().replace(" ", "")
        if not text:
            return ""
        if text.startswith(prefix + "."):
            return text
        if prefix == "resolution" and text.startswith("r") and text[1:].isdigit():
            return f"resolution.{text}"
        return f"{prefix}.{text}"

    def _pick(self, section: str, value: str, default: str = "") -> str:
        mapping = self._config.get(section)
        if not isinstance(mapping, Mapping):
            return default
        key = self._mapping_key(section if section != "video_codec" else "video", value)
        if key and key in mapping:
            return str(mapping[key])
        raw = value.strip().lower().replace(" ", "")
        if raw and raw in mapping:
            return str(mapping[raw])
        return default

    def _defaults(self) -> Mapping[str, Any]:
        value = self._config.get("defaults")
        return value if isinstance(value, Mapping) else {}

    def _anonymous(self) -> str:
        value = str(self._form_fields.get("uplver") or "").strip().lower()
        return "true" if value in {"1", "true", "yes", "y", "on"} else "false"

    @staticmethod
    def _external_id(value: str, prefix: str) -> str:
        match = re.search(r"(?:tt|/subject/|/movie/)(\d+)", value)
        if match:
            return match.group(1)
        digits = re.fullmatch(r"\d+", value.strip())
        return digits.group(0) if digits else ""

    def _mteam_fields(self, **kwargs: Any) -> dict[str, str]:
        defaults = self._defaults()
        category = self._pick(
            "category", str(kwargs.get("category") or ""), str(defaults.get("category") or "")
        )
        source = self._pick(
            "source", str(kwargs.get("medium") or ""), str(defaults.get("source") or "")
        )
        category_map = self._config.get("category")
        movie_ids: set[str] = set()
        if isinstance(category_map, Mapping):
            movie_ids = {
                str(value)
                for key, value in category_map.items()
                if str(key).startswith("category.movie")
            }
        fields = {
            "name": str(kwargs.get("title") or ""),
            "smallDescr": str(self._form_fields.get("small_descr") or kwargs.get("subtitle") or ""),
            "descr": str(self._form_fields.get("descr") or kwargs.get("description") or ""),
            "category": category,
            "standard": self._pick(
                "standard", str(kwargs.get("resolution") or ""), str(defaults.get("standard") or "")
            ),
            "videoCodec": str(defaults.get("video_codec") or ""),
            "audioCodec": str(defaults.get("audio_codec") or ""),
            "processing": str(defaults.get("processing") or ""),
            "anonymous": self._anonymous(),
        }
        if category in movie_ids and source:
            fields["source"] = source
        media_info = str(self._form_fields.get("technical_info") or "")
        if media_info:
            fields["mediainfo"] = media_info
        imdb = self._external_id(str(self._form_fields.get("url") or ""), "tt")
        if imdb:
            fields["imdb"] = "tt" + imdb
        douban = self._external_id(str(self._form_fields.get("dburl") or ""), "db")
        if douban:
            fields["douban"] = douban
        return {key: value for key, value in fields.items() if value}

    def _rousi_facet_selections(self) -> list[dict[str, Any]]:
        """构造 Rousi 必填 facet：genre(多选)/region(单选)/resolution(单选)。"""
        cfg = self._config
        mappings = cfg.get("mappings") or {}
        if not isinstance(mappings, Mapping):
            mappings = {}
        category = str(self._form_fields.get("type") or "other")
        genre_map = cfg.get("genre_options_by_type") or {}
        genres = genre_map.get(category) if isinstance(genre_map, Mapping) else None
        genre_key = "其它"
        if isinstance(genres, list) and genres:
            genre_key = str(genres[-1]) if genres else "其它"
        region_map = mappings.get("region") or {}
        region_key = (
            str(region_map.get("default", "other")) if isinstance(region_map, Mapping) else "other"
        )
        resolution_map = mappings.get("resolution") or {}
        standard = str(self._form_fields.get("standard_sel") or "").strip()
        resolution_key = "other"
        if isinstance(resolution_map, Mapping):
            resolution_key = str(
                resolution_map.get(f"resolution.{standard}", resolution_map.get("default", "other"))
            )
        return [
            {"facet_id": "genre", "option_keys": [genre_key]},
            {"facet_id": "region", "option_keys": [region_key]},
            {"facet_id": "resolution", "option_keys": [resolution_key]},
        ]

    def _rousi_fields(self, **kwargs: Any) -> dict[str, str]:
        fields = {
            "category_id": str(self._form_fields.get("type") or ""),
            "title": str(kwargs.get("title") or ""),
            "subtitle": str(kwargs.get("subtitle") or ""),
            "description": str(self._form_fields.get("descr") or kwargs.get("description") or ""),
            "media_info": str(self._form_fields.get("technical_info") or ""),
            "anonymous": self._anonymous(),
        }
        imdb = self._external_id(str(self._form_fields.get("url") or ""), "tt")
        if imdb:
            # PeerGo expects the IMDb id with the "tt" prefix (tt0465925).
            fields["imdb_id"] = "tt" + imdb
        douban = self._external_id(str(self._form_fields.get("dburl") or ""), "db")
        if douban:
            fields["douban_id"] = douban
        # PeerGo's contract requires the base fields to be present even
        # when empty (subtitle/description/media_info); only optional ids
        # are omitted.
        return fields

    async def submit_upload(
        self,
        *,
        title: str,
        subtitle: str,
        description: str,
        category: str,
        resolution: str,
        medium: str,
        torrent_bytes: bytes,
        torrent_filename: str,
        screenshots: list[tuple[str, bytes]] | None = None,
    ) -> PublishSubmitResult:
        handlers = {
            "mteam_api": self._submit_mteam,
            "peergo": self._submit_rousi,
            "hxpt_api": self._submit_hxpt,
            "colapt_api": self._submit_colapt,
            "yemapt_api": self._submit_yemapt,
            "zhuque_api": self._submit_zhuque,
            "tjupt_custom": self._submit_tjupt,
        }
        handler = handlers.get(self._platform)
        if handler is None:
            raise PublishSiteError(
                "PUBLISH_SITE_UNSUPPORTED", f"站点平台 {self._platform} 没有专用发种适配器"
            )
        return await handler(
            title=title,
            subtitle=subtitle,
            description=description,
            category=category,
            resolution=resolution,
            medium=medium,
            torrent_bytes=torrent_bytes,
            torrent_filename=torrent_filename,
            screenshots=screenshots,
        )

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx2.Response:
        normalized_method = method.upper()
        idempotent = normalized_method in {"GET", "HEAD", "OPTIONS"}
        attempts = 3 if idempotent else 1
        last_exc: httpx2.HTTPError | None = None
        response: httpx2.Response | None = None
        for attempt in range(attempts):
            try:
                async with httpx2.AsyncClient(
                    timeout=self._timeout,
                    follow_redirects=True,
                    transport=self._transport,
                ) as client:
                    response = await client.request(normalized_method, url, **kwargs)
                break
            except httpx2.TransportError as exc:
                # 只对幂等请求自动重试；POST 已经离开本机时不能盲目重发，
                # 否则站点可能已创建种子而调用方再次提交产生重复种子。
                last_exc = exc
                if not idempotent:
                    safe_classes: tuple[type[BaseException], ...] = (
                        httpx2.ConnectError,
                        httpx2.ConnectTimeout,
                    )
                    pool_timeout = getattr(httpx2, "PoolTimeout", None)
                    if isinstance(pool_timeout, type):
                        safe_classes = (*safe_classes, pool_timeout)
                    if isinstance(exc, safe_classes):
                        detail = str(exc) or type(exc).__name__
                        raise PublishSiteError(
                            "PUBLISH_SITE_UNREACHABLE", f"站点请求失败：{detail}"
                        ) from exc
                    detail = str(exc) or type(exc).__name__
                    raise PublishSiteError(
                        "PUBLISH_SITE_UNKNOWN_RESULT",
                        f"提交请求结果未知：{detail}",
                        unknown_result=True,
                    ) from exc
                if attempt == attempts - 1:
                    break
                await asyncio.sleep(0.4 * (attempt + 1))
            except httpx2.HTTPError as exc:
                last_exc = exc
                if not idempotent:
                    detail = str(exc) or type(exc).__name__
                    raise PublishSiteError(
                        "PUBLISH_SITE_UNKNOWN_RESULT",
                        f"提交请求结果未知：{detail}",
                        unknown_result=True,
                    ) from exc
                break
        if response is None:
            detail = str(last_exc) or (type(last_exc).__name__ if last_exc else "")
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"站点请求失败：{detail}"
            ) from last_exc
        text = response.text
        lowered = text.lower()
        if "登录" in text and ("password" in lowered or "username" in lowered):
            raise PublishSiteError("PUBLISH_SITE_AUTH_EXPIRED", "站点登录已失效")
        if any(word in lowered for word in ("captcha", "验证码", "人机验证")):
            raise PublishSiteError("PUBLISH_SITE_CAPTCHA_REQUIRED", "站点要求验证码")
        if response.status_code >= 500:
            raise PublishSiteError(
                "PUBLISH_SITE_UNKNOWN_RESULT",
                f"站点返回 HTTP {response.status_code}，提交结果未知",
                unknown_result=True,
            )
        if response.status_code in {401, 403}:
            raise PublishSiteError(
                "PUBLISH_SITE_AUTH_EXPIRED", f"站点鉴权失败：HTTP {response.status_code}"
            )
        if any(word in text for word in ("已经存在", "重复种子", "duplicate")):
            raise PublishSiteError("PUBLISH_SITE_DUPLICATE", "目标站已存在相同种子")
        if response.status_code >= 400:
            raise PublishSiteError(
                "PUBLISH_SITE_REJECTED",
                f"站点拒绝提交（HTTP {response.status_code}）：{text[:200]}",
            )
        return response

    def _json(self, response: httpx2.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return None

    def _result(self, response: httpx2.Response, *, download_url: str = "") -> PublishSubmitResult:
        body = self._json(response)
        torrent_id = _find_id(body)
        remote_url = _find_url(body) or download_url
        if not remote_url:
            match = re.search(
                r"(?:details\.php\?id=|/torrent/|/api/v1/torrents/)(\d+)", response.text
            )
            if match:
                torrent_id = torrent_id or match.group(1)
                remote_url = str(response.url)
        if not torrent_id and not remote_url:
            remote_url = str(response.url)
        if remote_url and remote_url.startswith("/"):
            remote_url = urljoin(self._base_url + "/", remote_url.lstrip("/"))
        excerpt = re.sub(r"\s+", " ", response.text)[:500]
        return PublishSubmitResult(remote_url or None, torrent_id or None, excerpt)

    async def _multipart(
        self,
        *,
        url: str,
        fields: dict[str, str],
        torrent_bytes: bytes,
        torrent_filename: str,
        file_field: str = "file",
        headers: dict[str, str] | None = None,
        extra_files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
    ) -> PublishSubmitResult:
        request_headers = self._base_headers(referer=url)
        if headers:
            request_headers.update(headers)
        files: list[tuple[str, tuple[str, bytes, str]]] = [
            (file_field, (torrent_filename, torrent_bytes, "application/x-bittorrent"))
        ]
        if extra_files:
            files.extend(extra_files)
        response = await self._request(
            "POST",
            url,
            headers=request_headers,
            data=fields,
            files=files,
        )
        return self._result(response)

    async def _submit_mteam(self, **kwargs: Any) -> PublishSubmitResult:
        api_base = str(self._config.get("api_base") or "https://api.m-team.cc").rstrip("/")
        path = str(self._config.get("api_path") or "/api/torrent/createOredit")
        url = urljoin(api_base + "/", path.lstrip("/"))
        result = await self._multipart(
            url=url,
            fields=self._mteam_fields(**kwargs),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="file",
        )
        if result.remote_url is None and result.remote_torrent_id:
            detail_url = self._base_url.rstrip("/") + "/detail/" + result.remote_torrent_id
            return PublishSubmitResult(detail_url, result.remote_torrent_id, result.excerpt)
        return result

    async def _submit_rousi(self, **kwargs: Any) -> PublishSubmitResult:
        session_url = self._url("/api/v1/session")
        session_response = await self._request(
            "GET", session_url, headers=self._base_headers(referer=self._base_url + "/upload")
        )
        payload = self._json(session_response) or {}
        csrf = _first_text(payload.get("csrf_token")) if isinstance(payload, dict) else ""
        # PeerGo/Rousi requires a client-generated Idempotency-Key and at
        # least one screenshot on the upload form.
        headers: dict[str, str] = {}
        if csrf:
            headers["X-CSRF-Token"] = csrf
        headers["Idempotency-Key"] = self._idempotency_key or str(uuid.uuid4())
        screenshots = list(kwargs.get("screenshots") or [])
        # PeerGo reads all screenshots from the repeated `screenshots` part.
        extra_files: list[tuple[str, tuple[str, bytes, str]]] = []
        facets = self._rousi_facet_selections()
        for index, facet in enumerate(facets, start=1):
            extra_files.append(
                (
                    "facet_selections",
                    (
                        f"facet-selection-{index}.json",
                        json.dumps(facet, ensure_ascii=False).encode("utf-8"),
                        "application/json",
                    ),
                )
            )
        for name, data in screenshots:
            extra_files.append(("screenshots", (name, data, "image/jpeg")))
        return await self._multipart(
            url=self._url("/api/v1/torrents"),
            fields=self._rousi_fields(**kwargs),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="torrent_file",
            headers=headers,
            extra_files=extra_files,
        )

    async def _submit_hxpt(self, **kwargs: Any) -> PublishSubmitResult:
        raw_api = self._config.get("api")
        api: Mapping[str, Any] = raw_api if isinstance(raw_api, Mapping) else {}
        upload_path = str(api.get("upload_path") or "/api/v1/torrents")
        csrf_cookie = str(api.get("csrf_cookie") or "flux_csrf")
        csrf_header = str(api.get("csrf_header") or "x-csrf-token")
        csrf = _cookie_value(self._cookie, csrf_cookie)
        headers = {csrf_header: csrf} if csrf else {}
        return await self._multipart(
            url=self._url(upload_path),
            fields=self._fields(kwargs["title"], kwargs["subtitle"], kwargs["description"]),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="file",
            headers=headers,
        )

    async def _submit_colapt(self, **kwargs: Any) -> PublishSubmitResult:
        api_base = str(self._config.get("api_base") or self._base_url).rstrip("/")
        upload_path = str(self._config.get("upload_path") or "/api/v1/automation/torrents")
        submit_path = str(
            self._config.get("submit_path") or "/api/v1/automation/torrents/{id}/submit"
        )
        headers = self._base_headers(referer=self._base_url + "/upload")
        headers["Content-Type"] = "application/x-bittorrent"
        upload_response = await self._request(
            "POST",
            urljoin(api_base + "/", upload_path.lstrip("/")),
            headers=headers,
            content=kwargs["torrent_bytes"],
        )
        upload_json = self._json(upload_response) or {}
        torrent_id = _find_id(upload_json)
        if not torrent_id:
            raise PublishSiteError(
                "PUBLISH_SITE_UNKNOWN_RESULT", "可乐站上传成功但未返回种子 ID", unknown_result=True
            )
        submit_url = urljoin(api_base + "/", submit_path.replace("{id}", torrent_id).lstrip("/"))
        payload = {
            "expected_revision": int(upload_json.get("revision") or 1)
            if isinstance(upload_json, Mapping)
            else 1,
            "name": kwargs["title"],
            "description": kwargs["description"],
        }
        response = await self._request(
            "POST",
            submit_url,
            headers={
                **self._base_headers(referer=self._base_url + "/upload"),
                "Content-Type": "application/json",
                "Idempotency-Key": self._idempotency_key or uuid.uuid4().hex,
            },
            content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )
        return self._result(response)

    async def _submit_yemapt(self, **kwargs: Any) -> PublishSubmitResult:
        path = str(self._config.get("api_path") or "/api/torrent/addTorrent")
        return await self._multipart(
            url=self._url(path),
            fields=self._fields(kwargs["title"], kwargs["subtitle"], kwargs["description"]),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="torrent",
        )

    async def _submit_zhuque(self, **kwargs: Any) -> PublishSubmitResult:
        upload_page = self._url("/torrent/upload")
        await self._request("GET", upload_page, headers=self._base_headers(referer=upload_page))
        security_response = await self._request(
            "GET",
            self._url("/api/user/getSecurityInfo"),
            headers=self._base_headers(referer=upload_page),
        )
        security_json = self._json(security_response) or {}
        torrent_key = (
            _first_text(security_json.get("torrent_key"))
            if isinstance(security_json, Mapping)
            else ""
        )
        headers = {"X-Torrent-Key": torrent_key} if torrent_key else {}
        return await self._multipart(
            url=self._url("/api/torrent/upload"),
            fields=self._fields(kwargs["title"], kwargs["subtitle"], kwargs["description"]),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="torrent",
            headers=headers,
        )

    async def _submit_tjupt(self, **kwargs: Any) -> PublishSubmitResult:
        submit_path = str(self._config.get("upload_submit_path") or "/takeupload.php")
        file_field = str(self._config.get("upload_file_field") or "file")
        return await self._multipart(
            url=self._url(submit_path),
            fields=self._fields(kwargs["title"], kwargs["subtitle"], kwargs["description"]),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field=file_field,
        )

"""非 NexusPHP 站点的发种适配器骨架。

这里只实现与站点 API/自定义表单通信的通用协议层：鉴权头、CSRF、multipart/JSON
提交与结果解析。字段映射沿用 `publish_site_rules` 生成的站点规范字段。

当前状态：mock 可验证；真实账号与站点响应仍需逐站抽验后标记 LIVE_VERIFIED。
"""

from __future__ import annotations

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
    ) -> None:
        self._platform = platform
        self._base_url = base_url.rstrip("/")
        self._cookie = cookie or ""
        self._timeout = timeout_seconds
        self._config = dict(config or {})
        self._form_fields = dict(form_fields or {})
        self._transport = transport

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
        api_key = _cookie_value(self._cookie, "api_key") or _cookie_value(self._cookie, "apikey")
        if api_key:
            header = str(self._config.get("api_key_header") or "X-API-Key")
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
    ) -> PublishSubmitResult:
        del category, resolution, medium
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
            torrent_bytes=torrent_bytes,
            torrent_filename=torrent_filename,
        )

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx2.Response:
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.request(method, url, **kwargs)
        except httpx2.HTTPError as exc:
            raise PublishSiteError("PUBLISH_SITE_UNREACHABLE", f"站点请求失败：{exc}") from exc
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
    ) -> PublishSubmitResult:
        request_headers = self._base_headers(referer=url)
        if headers:
            request_headers.update(headers)
        response = await self._request(
            "POST",
            url,
            headers=request_headers,
            data=fields,
            files={file_field: (torrent_filename, torrent_bytes, "application/x-bittorrent")},
        )
        return self._result(response)

    async def _submit_mteam(self, **kwargs: Any) -> PublishSubmitResult:
        api_base = str(self._config.get("api_base") or "https://api.m-team.cc").rstrip("/")
        path = str(self._config.get("api_path") or "/api/torrent/createOredit")
        url = urljoin(api_base + "/", path.lstrip("/"))
        return await self._multipart(
            url=url,
            fields=self._fields(kwargs["title"], kwargs["subtitle"], kwargs["description"]),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="torrent",
        )

    async def _submit_rousi(self, **kwargs: Any) -> PublishSubmitResult:
        session_url = self._url("/api/v1/session")
        session_response = await self._request(
            "GET", session_url, headers=self._base_headers(referer=self._base_url + "/upload")
        )
        payload = self._json(session_response) or {}
        csrf = _first_text(payload.get("csrf_token")) if isinstance(payload, dict) else ""
        headers = {"X-CSRF-Token": csrf} if csrf else {}
        return await self._multipart(
            url=self._url("/api/v1/torrents"),
            fields=self._fields(kwargs["title"], kwargs["subtitle"], kwargs["description"]),
            torrent_bytes=kwargs["torrent_bytes"],
            torrent_filename=kwargs["torrent_filename"],
            file_field="torrent",
            headers=headers,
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
                "Idempotency-Key": uuid.uuid4().hex,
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

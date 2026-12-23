"""NexusPHP 通用发布适配器（只读探测上传页 + 表单提交）。

真实站点表单存在差异，本适配器按上传页实际解析结果提交；任何站点特化差异通过
内置站点规范与后续特化钩子处理。禁止绕过验证码：检测到即返回稳定错误码交人工。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx2


class PublishSiteError(RuntimeError):
    def __init__(self, code: str, message: str, *, unknown_result: bool = False) -> None:
        self.code = code
        self.unknown_result = unknown_result
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class UploadFormSpec:
    action_url: str
    hidden: dict[str, str] = field(default_factory=dict)
    selects: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    file_field: str = "file"
    requires_captcha: bool = False
    # 含空占位项的原始 option value 列表（按页面顺序），用于解析 "@index:N" 站点占位符。
    select_values: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PublishSubmitResult:
    remote_url: str | None
    remote_torrent_id: str | None
    excerpt: str


@dataclass(frozen=True, slots=True)
class NexusSearchCandidate:
    torrent_id: str
    title: str
    size_bytes: int
    url: str = ""


_DETAILS_ID_RE = re.compile(r"details(?:game)?\.php\?id=(\d+)", re.IGNORECASE)
_SIZE_TEXT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KIB|MIB|GIB|TIB)$", re.IGNORECASE)
_SIZE_UNITS = {
    "B": 1,
    "KB": 1024,
    "KIB": 1024,
    "MB": 1024**2,
    "MIB": 1024**2,
    "GB": 1024**3,
    "GIB": 1024**3,
    "TB": 1024**4,
    "TIB": 1024**4,
}


def parse_size_text(text: str) -> int:
    compact = "".join((text or "").split()).replace(",", ".")
    match = _SIZE_TEXT_RE.fullmatch(compact)
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).upper()
    return int(value * _SIZE_UNITS.get(unit, 1))


class _SearchPageParser(HTMLParser):
    """解析 NexusPHP 搜索结果表（class 含 torrents 的 table），兼容行内嵌套标题表格。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._table_stack: list[bool] = []
        self._result_depth: int | None = None
        self._result_done = False
        self._in_row = False
        self._row: dict[str, object] | None = None
        self._cell_parts: list[str] | None = None
        self._anchor: dict[str, object] | None = None
        self.candidates: list[NexusSearchCandidate] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        attributes = {key.lower(): (value or "") for key, value in attrs}
        if lowered == "table":
            if self._result_done:
                self._table_stack.append(False)
                return
            classes = attributes.get("class", "").split()
            is_result = self._result_depth is None and "torrents" in classes
            self._table_stack.append(is_result)
            if is_result:
                self._result_depth = len(self._table_stack)
            return
        at_result_level = (
            self._result_depth is not None and len(self._table_stack) == self._result_depth
        )
        if lowered == "tr" and at_result_level and not self._in_row and not self._result_done:
            self._in_row = True
            self._row = {"id": "", "title": "", "cells": []}
            self._cell_parts = None
            self._anchor = None
            return
        if lowered == "td" and at_result_level and self._in_row:
            self._cell_parts = []
            return
        if lowered == "a" and self._in_row and self._row is not None:
            href = attributes.get("href", "")
            match = _DETAILS_ID_RE.search(href)
            if match and not self._row.get("id"):
                self._anchor = {
                    "id": match.group(1),
                    "title": attributes.get("title", ""),
                    "parts": [],
                }
            return
        if lowered == "br" and at_result_level and self._cell_parts is not None:
            self._cell_parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._anchor is not None:
            parts = self._anchor.get("parts")
            if isinstance(parts, list):
                parts.append(data)
        if (
            self._result_depth is not None
            and len(self._table_stack) == self._result_depth
            and self._in_row
            and self._cell_parts is not None
        ):
            self._cell_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "table":
            if self._table_stack:
                popped = self._table_stack.pop()
                if popped and not self._result_done:
                    self._result_depth = None
                    self._result_done = True
            return
        at_result_level = (
            self._result_depth is not None
            and len(self._table_stack) == self._result_depth
            and self._in_row
            and self._row is not None
        )
        if not at_result_level:
            if lowered == "a" and self._anchor is not None:
                self._finalize_anchor()
            return
        if lowered == "a" and self._anchor is not None:
            self._finalize_anchor()
        elif lowered == "td" and self._cell_parts is not None:
            cells = self._row.get("cells") if self._row is not None else None
            if isinstance(cells, list):
                cells.append(" ".join("".join(self._cell_parts).split()))
            self._cell_parts = None
        elif lowered == "tr":
            self._finish_row()

    def _finalize_anchor(self) -> None:
        if self._anchor is None or self._row is None:
            return
        if not self._row.get("id"):
            parts = self._anchor.get("parts")
            text = "".join(parts).strip() if isinstance(parts, list) else ""
            self._row["id"] = str(self._anchor.get("id") or "")
            self._row["title"] = str(self._anchor.get("title") or "") or text
        self._anchor = None

    def _finish_row(self) -> None:
        row = self._row
        if row is not None:
            torrent_id = str(row.get("id") or "").strip()
            title = " ".join(str(row.get("title") or "").split())
            cells = row.get("cells")
            size_bytes = 0
            if isinstance(cells, list):
                for cell in cells:
                    size_bytes = parse_size_text(str(cell))
                    if size_bytes > 0:
                        break
            if torrent_id and title:
                self.candidates.append(
                    NexusSearchCandidate(torrent_id=torrent_id, title=title, size_bytes=size_bytes)
                )
        self._row = None
        self._in_row = False
        self._cell_parts = None
        self._anchor = None


def parse_search_page(page_html: str, *, base_url: str = "") -> list[NexusSearchCandidate]:
    parser = _SearchPageParser()
    try:
        parser.feed(page_html or "")
        parser.close()
    except Exception:  # noqa: BLE001 - 无法解析按空结果处理
        return []
    base = base_url.rstrip("/")
    return [
        NexusSearchCandidate(
            torrent_id=item.torrent_id,
            title=item.title,
            size_bytes=item.size_bytes,
            url=f"{base}/details.php?id={item.torrent_id}" if base else item.url,
        )
        for item in parser.candidates
    ]


class _UploadPageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None
        self._select_name: str | None = None
        self._option: tuple[str | None, list[str]] | None = None
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): (value or "") for key, value in attrs}
        if tag == "form":
            self._current = {
                "action": attributes.get("action", ""),
                "hidden": {},
                "selects": {},
                "select_values": {},
                "file_field": None,
                "captcha": False,
            }
            self.forms.append(self._current)
        elif self._current is not None:
            if tag == "input":
                input_type = attributes.get("type", "text").lower()
                name = attributes.get("name", "")
                if input_type == "file" and name and not self._current["file_field"]:
                    self._current["file_field"] = name
                elif input_type == "hidden" and name:
                    self._current["hidden"][name] = attributes.get("value", "")
                elif input_type == "password" and name:
                    self._current["hidden"].setdefault("__password_field__", name)
            elif tag == "select":
                self._select_name = attributes.get("name", "")
                if self._select_name:
                    self._current["selects"].setdefault(self._select_name, [])
                    self._current["select_values"].setdefault(self._select_name, [])
            elif tag == "option" and self._select_name:
                raw_option_value = attributes.get("value")
                self._option = (raw_option_value, [])
            elif tag == "img" and "captcha" in attributes.get("src", "").lower():
                self._current["captcha"] = True

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.text_parts.append(data.strip())
        if self._option is not None:
            self._option[1].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "option" and self._option is not None and self._select_name and self._current:
            raw_value, labels = self._option
            label = " ".join("".join(labels).split())
            value = label if raw_value is None else raw_value
            self._current["selects"][self._select_name].append((value, label))
            self._current["select_values"][self._select_name].append(value)
            self._option = None
        elif tag == "select":
            self._select_name = None
        elif tag == "form":
            self._current = None


def parse_upload_page(html: str) -> tuple[UploadFormSpec | None, str]:
    parser = _UploadPageParser()
    parser.feed(html)
    page_text = " ".join(parser.text_parts)
    selected: dict[str, Any] | None = None
    for form in parser.forms:
        if form.get("file_field"):
            selected = form
            break
    if selected is None:
        return None, page_text
    hidden = {key: value for key, value in selected["hidden"].items() if not key.startswith("__")}
    selects = {
        name: tuple((value, label) for value, label in options if value)
        for name, options in selected["selects"].items()
    }
    captcha = (
        bool(selected.get("captcha")) or "验证码" in page_text or "captcha" in page_text.lower()
    )
    select_values = {
        name: tuple(str(value) for value in values)
        for name, values in selected["select_values"].items()
    }
    return (
        UploadFormSpec(
            action_url=str(selected.get("action") or ""),
            hidden=hidden,
            selects=selects,
            file_field=str(selected.get("file_field") or "file"),
            requires_captcha=captcha,
            select_values=select_values,
        ),
        page_text,
    )


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(keyword.lower() in lowered for keyword in keywords)


_UPLOAD_SUCCESS_KEYWORDS = (
    "发布成功",
    "上传成功",
    "种子已发布",
    "成功发布",
    "uploaded successfully",
    "torrent uploaded",
    "successfully uploaded",
)
_UPLOAD_DETAILS_ID_RE = re.compile(r"details\.php\?id=(\d+)", re.I)


def _details_url(base_url: str, matched: str) -> str:
    return urljoin(base_url.rstrip("/") + "/", matched)


def _extract_upload_redirect(
    base_url: str,
    final_url: str,
    body: str,
    history_locations: tuple[str, ...] = (),
) -> tuple[str | None, str | None]:
    """只从真实跳转/成功页重定向链接中提取种子 ID，避免误抓页面里任意详情页链接。"""
    for candidate in (final_url, *history_locations):
        match = _UPLOAD_DETAILS_ID_RE.search(str(candidate or ""))
        if match:
            return _details_url(base_url, match.group(0)), match.group(1)
    for meta in re.finditer(r"<meta\b[^>]*>", body, re.I):
        tag = meta.group(0)
        if "refresh" not in tag.lower():
            continue
        content = re.search(r"""content\s*=\s*["']([^"']*)["']""", tag, re.I)
        if not content:
            continue
        target = re.search(r"""url\s*=\s*([^;\s"']+)""", content.group(1), re.I)
        if not target:
            continue
        match = _UPLOAD_DETAILS_ID_RE.search(target.group(1))
        if match:
            return _details_url(base_url, match.group(0)), match.group(1)
    for pattern in (
        r"""location(?:\.href)?\s*=\s*["']([^"']+)["']""",
        r"""location\.replace\(\s*["']([^"']+)["']\s*\)""",
    ):
        for js_match in re.finditer(pattern, body, re.I):
            match = _UPLOAD_DETAILS_ID_RE.search(js_match.group(1))
            if match:
                return _details_url(base_url, match.group(0)), match.group(1)
    for anchor in re.finditer(
        r"""<a\b[^>]*href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""",
        body,
        re.I | re.S,
    ):
        href = anchor.group(1)
        if "details.php?id=" not in href.lower():
            continue
        label = re.sub(r"<[^>]+>", " ", anchor.group(2))
        if "uploaded=1" in href.lower() or _contains_any(
            label, ("点击这里", "这里", "查看种子", "继续", "详情", "返回", "here", "continue")
        ):
            match = _UPLOAD_DETAILS_ID_RE.search(href)
            if match:
                return _details_url(base_url, match.group(0)), match.group(1)
    return None, None


def _choose_option(
    options: tuple[tuple[str, str], ...],
    keywords: tuple[str, ...],
) -> str | None:
    for value, label in options:
        if _contains_any(label, keywords):
            return value
    return None


def _resolve_action(base_url: str, action: str) -> str:
    if not action:
        return urljoin(base_url.rstrip("/") + "/", "upload.php")
    return urljoin(base_url.rstrip("/") + "/", action)


def _exception_code(exc: BaseException, *, submitted: bool = False) -> PublishSiteError:
    if isinstance(exc, (httpx2.ConnectError, httpx2.ConnectTimeout)):
        return PublishSiteError("PUBLISH_SITE_UNREACHABLE", "无法连接站点，请检查网络与站点地址")
    if submitted:
        return PublishSiteError(
            "PUBLISH_SITE_UNKNOWN_RESULT",
            "提交请求已发出但未收到完整响应，结果未知，需回查",
            unknown_result=True,
        )
    if isinstance(exc, httpx2.TimeoutException):
        return PublishSiteError(
            "PUBLISH_SITE_UNKNOWN_RESULT", "站点请求超时，提交结果未知，需回查", unknown_result=True
        )
    return PublishSiteError("PUBLISH_SITE_UNREACHABLE", "无法连接站点，请检查网络与站点地址")


@dataclass(frozen=True, slots=True)
class NexusPhpUploadDraft:
    title: str
    subtitle: str
    description: str
    category: str
    resolution: str
    medium: str


class NexusPhpPublishClient:
    """异步 NexusPHP 发布客户端；支持注入 httpx2 transport 做本地 mock 测试。"""

    def __init__(
        self,
        *,
        base_url: str,
        cookie: str,
        timeout_seconds: float = 20.0,
        user_agent: str | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        common_headers: dict[str, str] | None = None,
    ) -> None:
        self._base_url = base_url
        self._cookie = cookie
        self._timeout = timeout_seconds
        self._user_agent = user_agent or "PackBreaker-Publish/1.0"
        self._transport = transport
        self._extra_headers = common_headers or {}

    def _headers(self, referer: str | None = None) -> dict[str, str]:
        headers = {
            "User-Agent": self._user_agent,
            "Cookie": self._cookie,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if referer:
            headers["Referer"] = referer
        headers.update(self._extra_headers)
        return headers

    async def probe(self) -> tuple[UploadFormSpec, str]:
        url = urljoin(self._base_url.rstrip("/") + "/", "upload.php")
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                headers=self._headers(),
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.get(url)
        except httpx2.HTTPError as exc:
            raise _exception_code(exc) from exc
        if response.status_code >= 500:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"站点返回 HTTP {response.status_code}"
            )
        if response.status_code != 200:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"站点返回 HTTP {response.status_code}"
            )
        final_path = urlsplit(str(response.url)).path.lower()
        form, page_text = parse_upload_page(response.text)
        if form is None:
            if "login" in final_path or "登录" in page_text or "password" in response.text.lower():
                raise PublishSiteError(
                    "PUBLISH_SITE_AUTH_EXPIRED", "站点登录已失效，请重新配置 Cookie"
                )
            raise PublishSiteError("PUBLISH_SITE_REJECTED", "未找到上传表单，站点可能未开放发种")
        if form.requires_captcha:
            raise PublishSiteError(
                "PUBLISH_SITE_CAPTCHA_REQUIRED", "站点上传页需要验证码，请人工处理"
            )
        return form, page_text

    async def submit(
        self,
        *,
        form: UploadFormSpec,
        draft: NexusPhpUploadDraft,
        torrent_bytes: bytes,
        torrent_filename: str,
    ) -> PublishSubmitResult:
        data: dict[str, str] = {}
        data["name"] = draft.title
        if draft.subtitle:
            data["small_descr"] = draft.subtitle
        data["descr"] = draft.description
        type_field = (
            "type"
            if "type" in form.selects
            else (
                next((name for name in form.selects if "type" in name or "category" in name), None)
            )
        )
        if type_field is not None:
            options = form.selects[type_field]
            chosen = (
                _choose_option(options, (draft.resolution, "2160p", "4K", "1080p"))
                or _choose_option(options, ("电影", "Movie"))
                or (options[0][0] if options else "")
            )
            if chosen:
                data[type_field] = chosen
        return await self._post_upload(
            form=form,
            fields=data,
            torrent_bytes=torrent_bytes,
            torrent_filename=torrent_filename,
            file_field=None,
        )

    async def submit_fields(
        self,
        *,
        form: UploadFormSpec,
        fields: dict[str, str],
        torrent_bytes: bytes,
        torrent_filename: str,
        file_field: str | None = None,
    ) -> PublishSubmitResult:
        """按站点规范构造好的完整表单字段提交（支持 @index:N 下拉索引占位符）。"""
        return await self._post_upload(
            form=form,
            fields=fields,
            torrent_bytes=torrent_bytes,
            torrent_filename=torrent_filename,
            file_field=file_field,
        )

    @staticmethod
    def _resolve_index_fields(form: UploadFormSpec, fields: dict[str, str]) -> dict[str, str]:
        resolved: dict[str, str] = {}
        for key, raw_value in fields.items():
            name = key.strip()
            value = raw_value.strip()
            if not name or not value:
                continue
            if value.startswith("@index:"):
                try:
                    index = int(value.split(":", 1)[1])
                except ValueError:
                    index = -1
                options = form.select_values.get(name)
                if not options:
                    options = tuple(value for value, _ in form.selects.get(name, ()))
                if 0 <= index < len(options) and options[index].strip():
                    value = options[index].strip()
                else:
                    value = str(index)
            resolved[name] = value
        return resolved

    async def _post_upload(
        self,
        *,
        form: UploadFormSpec,
        fields: dict[str, str],
        torrent_bytes: bytes,
        torrent_filename: str,
        file_field: str | None,
    ) -> PublishSubmitResult:
        data: dict[str, str] = dict(form.hidden)
        data.update(self._resolve_index_fields(form, fields))
        action_url = _resolve_action(self._base_url, form.action_url)
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                headers=self._headers(referer=action_url),
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    action_url,
                    data=data,
                    files={
                        (file_field or form.file_field): (
                            torrent_filename,
                            torrent_bytes,
                            "application/x-bittorrent",
                        )
                    },
                )
        except httpx2.HTTPError as exc:
            raise _exception_code(exc, submitted=True) from exc
        body = response.text
        excerpt = re.sub(r"\s+", " ", body)[:500]
        final_url = str(response.url)
        if response.status_code >= 500:
            raise PublishSiteError(
                "PUBLISH_SITE_UNKNOWN_RESULT",
                f"站点返回 HTTP {response.status_code}，提交结果未知，需回查",
                unknown_result=True,
            )
        history_locations = tuple(
            str(prior.headers.get("location") or "") for prior in response.history
        )
        remote_url, remote_torrent_id = _extract_upload_redirect(
            self._base_url,
            final_url,
            body,
            history_locations=history_locations,
        )
        if remote_url and remote_torrent_id:
            return PublishSubmitResult(
                remote_url=remote_url,
                remote_torrent_id=remote_torrent_id,
                excerpt=excerpt,
            )
        lowered = body.lower()
        if _contains_any(lowered, ("验证码", "captcha", "人机")):
            raise PublishSiteError("PUBLISH_SITE_CAPTCHA_REQUIRED", "站点要求验证码或人机校验")
        if "登录" in body and ("password" in lowered or "username" in lowered):
            raise PublishSiteError("PUBLISH_SITE_AUTH_EXPIRED", "站点登录已失效，请重新配置 Cookie")
        if _contains_any(
            body,
            ("已经存在", "已存在", "重复种子", "重种", "duplicate", "already exists"),
        ):
            raise PublishSiteError("PUBLISH_SITE_DUPLICATE", "目标站已存在相同种子")
        if _contains_any(body, ("没有权限", "权限不足", "禁止发布", "不允许发布")):
            raise PublishSiteError("PUBLISH_SITE_REJECTED", "站点返回：没有发种权限")
        if response.status_code == 200 and _contains_any(body, _UPLOAD_SUCCESS_KEYWORDS):
            return PublishSubmitResult(remote_url=None, remote_torrent_id=None, excerpt=excerpt)
        raise PublishSiteError(
            "PUBLISH_SITE_REJECTED",
            f"站点未返回成功结果（HTTP {response.status_code}）：{excerpt[:160]}",
        )

    async def search_torrents(
        self,
        keyword: str,
        *,
        search_area: str = "0",
        search_area_param: str = "search_area",
        search_path: str = "torrents.php",
        params: dict[str, str] | None = None,
    ) -> tuple[list[NexusSearchCandidate], str]:
        """按关键字检索目标站种子，支持站点自定义搜索路径、范围参数与筛选条件。"""
        path = (search_path or "torrents.php").lstrip("/")
        url = urljoin(self._base_url.rstrip("/") + "/", path)
        query: dict[str, str] = {
            "search": keyword,
            (search_area_param or "search_area"): search_area,
            "search_mode": "0",
            "incldead": "0",
            "spstate": "0",
            "inclbookmarked": "0",
            "mytorrent": "0",
        }
        for key, value in (params or {}).items():
            if key.strip() and str(value).strip():
                query[key] = str(value).strip()
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                headers=self._headers(),
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.get(url, params=query)
        except httpx2.HTTPError as exc:
            raise _exception_code(exc) from exc
        final_path = urlsplit(str(response.url)).path.lower()
        if "login" in final_path:
            raise PublishSiteError("PUBLISH_SITE_AUTH_EXPIRED", "站点登录已失效，请重新配置 Cookie")
        if response.status_code >= 500:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"站点返回 HTTP {response.status_code}"
            )
        if response.status_code != 200:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"站点返回 HTTP {response.status_code}"
            )
        candidates = parse_search_page(response.text, base_url=self._base_url)
        return candidates, str(response.url)

    async def fetch_torrent_details(self, torrent_id: str) -> str:
        """读取来源站种子详情页 HTML，用于解析禁转/限转/分集声明。"""
        cleaned = (torrent_id or "").strip()
        if not cleaned:
            raise PublishSiteError("PUBLISH_INVALID_INPUT", "缺少来源种子 ID")
        url = urljoin(self._base_url.rstrip("/") + "/", f"details.php?id={quote(cleaned, safe='')}")
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                headers=self._headers(),
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.get(url)
        except httpx2.HTTPError as exc:
            raise _exception_code(exc) from exc
        final_path = urlsplit(str(response.url)).path.lower()
        if "login" in final_path:
            raise PublishSiteError(
                "PUBLISH_SITE_AUTH_EXPIRED", "来源站登录已失效，无法读取种子详情"
            )
        if response.status_code >= 400:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"来源站详情页返回 HTTP {response.status_code}"
            )
        return response.text

    async def download_torrent(self, torrent_id: str) -> bytes:
        """按种子 ID 下载来源站 .torrent 文件（需已登录 Cookie）。"""
        cleaned = (torrent_id or "").strip()
        if not cleaned:
            raise PublishSiteError("PUBLISH_INVALID_INPUT", "缺少来源种子 ID")
        url = urljoin(
            self._base_url.rstrip("/") + "/",
            f"download.php?id={quote(cleaned, safe='')}",
        )
        headers = self._headers(referer=url)
        headers["Accept"] = "application/x-bittorrent,application/octet-stream,*/*"
        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout,
                headers=headers,
                follow_redirects=True,
                transport=self._transport,
            ) as client:
                response = await client.get(url)
        except httpx2.HTTPError as exc:
            raise _exception_code(exc) from exc
        final_path = urlsplit(str(response.url)).path.lower()
        if "login" in final_path:
            raise PublishSiteError("PUBLISH_SITE_AUTH_EXPIRED", "来源站登录已失效，无法下载种子")
        if response.status_code >= 500:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"来源站返回 HTTP {response.status_code}"
            )
        if response.status_code in {401, 403}:
            raise PublishSiteError(
                "PUBLISH_SITE_AUTH_EXPIRED", f"来源站下载种子返回 HTTP {response.status_code}"
            )
        if response.status_code != 200:
            raise PublishSiteError(
                "PUBLISH_SITE_UNREACHABLE", f"来源站返回 HTTP {response.status_code}"
            )
        content = bytes(response.content or b"")
        if content.lstrip().startswith(b"d"):
            return content
        preview = content[:4096].decode("utf-8", errors="replace")
        lowered = preview.lower()
        if "captcha" in lowered or "验证码" in preview or "人机" in preview:
            raise PublishSiteError("PUBLISH_SITE_CAPTCHA_REQUIRED", "来源站下载种子需要验证码")
        if "password" in lowered or "登录" in preview or "login" in lowered:
            raise PublishSiteError("PUBLISH_SITE_AUTH_EXPIRED", "来源站登录已失效，无法下载种子")
        raise PublishSiteError("PUBLISH_SITE_REJECTED", "来源站未返回 .torrent 文件")


def build_headers(cookie: str, user_agent: str | None = None) -> dict[str, str]:
    return {"Cookie": cookie, "User-Agent": user_agent or "PackBreaker-Publish/1.0"}

"""发种图床：pixhost / chevereto（Lsky 兼容）/ 通用 HTTP 上传与测试。

- 上传结果统一返回图片直链 URL，供简介 BBCode 与发布后记录使用；
- 凭证 `auth_token` 在配置接口中掩码，不回显；
- 有界重试（默认 1 次，可配），仅网络异常与 5xx 重试，4xx 直接失败；
- `test_upload()` 使用内置 1x1 PNG 实际上传，验证配置是否可用。
"""

from __future__ import annotations

import base64
import copy
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2

MASKED_SECRET = "********"
DEFAULT_PIXHOST_DOMAIN = "img2.pixhost.cc"
PROVIDERS = ("pixhost", "chevereto", "generic_http", "none")

_TEST_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
_PIXHOST_DIRECT_RE = re.compile(r"(\d+)/([^/?#]+\.(?:jpg|jpeg|png|gif|webp))", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


class ImageHostError(RuntimeError):
    def __init__(self, message: str, *, code: str = "PUBLISH_IMAGE_HOST_FAILED") -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class DownloadedImage:
    data: bytes
    content_type: str
    filename: str


def default_image_host_settings() -> dict[str, Any]:
    return {
        "provider": "pixhost",
        "pixhost_domain": DEFAULT_PIXHOST_DOMAIN,
        "endpoint": "",
        "field_name": "file",
        "response_path": "",
        "auth_header": "Authorization",
        "auth_token": "",
        "timeout_seconds": 30,
        "max_retries": 1,
        "block_publish_on_failure": True,
    }


def _host_only(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        text = "https://" + text
    parsed = urlsplit(text)
    return (parsed.hostname or "").strip().lower()


def pixhost_direct_host(domain: str | None) -> str:
    host = _host_only(domain or "") or DEFAULT_PIXHOST_DOMAIN
    if host.startswith("api."):
        host = "img2." + host[4:]
    if host in {"pixhost.to", "pixhost.cc"}:
        host = "img2." + host
    return host


def pixhost_upload_url(domain: str | None) -> str:
    host = _host_only(domain or "")
    if host.startswith("api."):
        return f"https://{host}/images"
    direct = pixhost_direct_host(domain)
    if direct.startswith("img"):
        root = direct.split(".", 1)[1] if "." in direct else ""
        if root in {"pixhost.to", "pixhost.cc"}:
            return f"https://api.{root}/images"
    return "https://api.pixhost.cc/images"


def normalize_pixhost_result(show_url: str, domain: str | None = None) -> str:
    value = (show_url or "").strip()
    if not value:
        return ""
    direct_host = pixhost_direct_host(domain)
    match = _PIXHOST_DIRECT_RE.search(value)
    if match:
        return f"https://{direct_host}/images/{match.group(1)}/{match.group(2)}"
    parsed = urlsplit(value)
    if parsed.scheme and parsed.netloc and "/images/" in parsed.path:
        return urlunsplit(("https", direct_host, parsed.path, "", ""))
    return value


def _dig(payload: Any, path: str) -> Any:
    current = payload
    for raw_part in path.replace("[", ".").replace("]", "").split("."):
        part = raw_part.strip()
        if not part:
            continue
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return current


def _find_url(value: Any) -> str:
    preferred_keys = (
        "url",
        "direct_url",
        "show_url",
        "image_url",
        "src",
        "href",
        "link",
        "links",
    )
    if isinstance(value, str):
        text = value.strip()
        return text if text.lower().startswith(("http://", "https://")) else ""
    if isinstance(value, dict):
        for key in preferred_keys:
            if key in value:
                found = _find_url(value[key])
                if found:
                    return found
        for nested in value.values():
            found = _find_url(nested)
            if found:
                return found
        return ""
    if isinstance(value, list):
        for nested in value:
            found = _find_url(nested)
            if found:
                return found
    return ""


def extract_uploaded_url(
    text: str, *, response_path: str = "", content_type: str = "", provider: str = ""
) -> str:
    content = (text or "").strip()
    if not content:
        raise ImageHostError("图床返回空响应")
    payload: Any = None
    if "json" in content_type.lower() or content[:1] in "{[":
        try:
            payload = json.loads(content)
        except ValueError:
            payload = None
    if payload is not None:
        if response_path:
            found = _dig(payload, response_path)
            url = _find_url(found)
            if not url:
                raise ImageHostError(f"图床响应缺少配置路径 {response_path} 的图片地址")
            return normalize_pixhost_result(url) if provider == "pixhost" else url
        url = _find_url(payload)
        if not url:
            raise ImageHostError("图床响应中未找到图片地址")
        return normalize_pixhost_result(url) if provider == "pixhost" else url
    match = _URL_RE.search(content)
    if match:
        url = match.group(0).rstrip(".,);")
        return normalize_pixhost_result(url) if provider == "pixhost" else url
    raise ImageHostError("图床响应无法解析为图片地址")


def _auth_headers(config: dict[str, Any]) -> dict[str, str]:
    token = str(config.get("auth_token") or "").strip()
    if not token:
        return {}
    header_name = str(config.get("auth_header") or "Authorization").strip() or "Authorization"
    if header_name.lower() == "authorization" and not token.lower().startswith(
        ("bearer ", "basic ", "token ")
    ):
        token = f"Bearer {token}"
    return {header_name: token}


def _timeout_and_retries(config: dict[str, Any]) -> tuple[float, int]:
    try:
        timeout = float(config.get("timeout_seconds", 30) or 30)
    except (TypeError, ValueError):
        timeout = 30.0
    timeout = max(5.0, min(timeout, 180.0))
    try:
        retries = int(config.get("max_retries", 1) or 0)
    except (TypeError, ValueError):
        retries = 1
    retries = max(0, min(retries, 3))
    return timeout, retries


async def upload_image_bytes(
    config: dict[str, Any],
    data: bytes,
    *,
    filename: str = "screenshot.jpg",
    content_type: str = "image/jpeg",
    transport: httpx2.AsyncBaseTransport | None = None,
) -> str:
    provider = str(config.get("provider") or "pixhost").strip().lower()
    if provider == "none":
        raise ImageHostError("图床未启用（provider=none）", code="PUBLISH_IMAGE_HOST_DISABLED")
    if provider not in {"pixhost", "chevereto", "generic_http"}:
        raise ImageHostError(f"不支持的图床 Provider：{provider}")
    if not data:
        raise ImageHostError("待上传图片为空")

    if provider == "pixhost":
        url = pixhost_upload_url(str(config.get("pixhost_domain") or ""))
        field_name = "img"
        form_data = {"content_type": "0"}
        headers: dict[str, str] = {}
    else:
        url = str(config.get("endpoint") or "").strip()
        if not url:
            raise ImageHostError("图床未配置上传端点")
        field_name = str(config.get("field_name") or "file").strip() or "file"
        form_data = {}
        headers = _auth_headers(config)
    timeout, max_retries = _timeout_and_retries(config)
    attempts = max_retries + 1
    last_error = ""
    async with httpx2.AsyncClient(
        timeout=timeout,
        transport=transport,
        follow_redirects=True,
        headers={"User-Agent": "PackBreaker-Publish/1.0", **headers},
    ) as client:
        for attempt in range(attempts):
            try:
                response = await client.post(
                    url,
                    data=form_data,
                    files={field_name: (filename, data, content_type)},
                )
            except httpx2.HTTPError as exc:
                last_error = f"上传请求失败：{type(exc).__name__}: {exc}"
                if attempt + 1 < attempts:
                    continue
                raise ImageHostError(last_error) from exc
            if response.status_code >= 500 and attempt + 1 < attempts:
                last_error = f"图床返回 HTTP {response.status_code}"
                continue
            if response.status_code >= 400:
                excerpt = " ".join(response.text.split())[:160]
                raise ImageHostError(f"图床返回 HTTP {response.status_code}：{excerpt}")
            text = response.text
            if provider == "pixhost":
                try:
                    payload = json.loads(text)
                except ValueError as exc:
                    raise ImageHostError("pixhost 返回非 JSON 响应") from exc
                show_url = ""
                if isinstance(payload, dict):
                    show_url = str(payload.get("show_url") or "").strip()
                    if not show_url and isinstance(payload.get("data"), dict):
                        show_url = str(payload["data"].get("show_url") or "").strip()
                if not show_url:
                    raise ImageHostError("pixhost 响应缺少 show_url")
                return normalize_pixhost_result(show_url, str(config.get("pixhost_domain") or ""))
            return extract_uploaded_url(
                text,
                response_path=str(config.get("response_path") or "").strip(),
                content_type=response.headers.get("content-type", ""),
                provider=provider,
            )
    raise ImageHostError(last_error or "图床上传失败")


async def test_upload(
    config: dict[str, Any], *, transport: httpx2.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    provider = str(config.get("provider") or "pixhost").strip().lower()
    if provider == "none":
        return {"ok": False, "message": "当前图床 Provider 为 none（仅预览）", "url": ""}
    try:
        url = await upload_image_bytes(
            config,
            _TEST_PNG_BYTES,
            filename="packbreaker-test.png",
            content_type="image/png",
            transport=transport,
        )
    except ImageHostError as exc:
        return {"ok": False, "message": str(exc), "url": ""}
    return {"ok": True, "message": f"测试上传成功（{provider}）：{url}", "url": url}


def _extension_for(content_type: str) -> str:
    lowered = content_type.lower()
    if "png" in lowered:
        return ".png"
    if "webp" in lowered:
        return ".webp"
    if "gif" in lowered:
        return ".gif"
    return ".jpg"


async def download_remote_image(
    url: str,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout: float = 20.0,
    max_bytes: int = 20 * 1024 * 1024,
) -> DownloadedImage:
    trimmed = (url or "").strip()
    if not trimmed.lower().startswith(("http://", "https://")):
        raise ImageHostError("海报地址不是有效 URL")
    try:
        async with httpx2.AsyncClient(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": "PackBreaker-Publish/1.0"},
        ) as client:
            response = await client.get(trimmed)
    except httpx2.HTTPError as exc:
        raise ImageHostError(f"下载海报失败：{type(exc).__name__}") from exc
    if response.status_code != 200:
        raise ImageHostError(f"下载海报失败：HTTP {response.status_code}")
    data = response.content
    if len(data) > max_bytes:
        raise ImageHostError("海报文件超过 20MB 限制")
    content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
    if not content_type.startswith("image/"):
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            content_type = "image/png"
        elif data[:2] == b"\xff\xd8":
            content_type = "image/jpeg"
        elif data[:3] == b"GIF":
            content_type = "image/gif"
        else:
            raise ImageHostError(f"海报响应不是图片（{content_type or 'unknown'}）")
    filename = "poster" + _extension_for(content_type)
    return DownloadedImage(data=data, content_type=content_type, filename=filename)


_THANKS_LINE = re.compile(
    r"^\s*(?:thanks|thank you|thx|感谢|鸣谢|特别感谢|特别鸣谢)\b[:：,，\s\-—]*",
    re.IGNORECASE,
)


def _dedupe_thanks_lines(text: str) -> str:
    """去除简介中重复的致谢行，保留第一次出现。"""
    seen: set[str] = set()
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if _THANKS_LINE.match(stripped):
            key = re.sub(r"\s+", " ", stripped).casefold()
            if key in seen:
                continue
            seen.add(key)
        kept.append(line)
    return "\n".join(kept)


def compose_publish_description(
    description: str, *, image_urls: list[str], poster_url: str = ""
) -> str:
    text = _dedupe_thanks_lines((description or "").strip())
    extras: list[str] = []
    if poster_url and poster_url not in text:
        extras.append(f"[img]{poster_url}[/img]")
    for url in image_urls:
        if url and url not in text:
            extras.append(f"[img]{url}[/img]")
    if not extras:
        return text
    block = "\n".join(extras)
    return f"{text}\n\n{block}" if text else block


def mask_image_host_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cloned: dict[str, Any] = copy.deepcopy(settings)
    image_host = cloned.get("image_host")
    if isinstance(image_host, dict):
        token = image_host.get("auth_token")
        if isinstance(token, str) and token.strip():
            image_host["auth_token"] = MASKED_SECRET
    return cloned


def unmask_image_host_settings(incoming: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = copy.deepcopy(incoming)
    image_host = merged.get("image_host")
    if isinstance(image_host, dict) and image_host.get("auth_token") == MASKED_SECRET:
        current_host = current.get("image_host")
        current_token = ""
        if isinstance(current_host, dict):
            current_token = str(current_host.get("auth_token") or "")
        image_host["auth_token"] = current_token
    return merged


def validate_image_host_config(config: Any) -> None:
    if not isinstance(config, dict):
        raise ValueError("image_host 配置必须是对象")
    provider = str(config.get("provider") or "pixhost").strip().lower()
    if provider not in PROVIDERS:
        raise ValueError("图床 Provider 仅支持 pixhost / chevereto / generic_http / none")
    timeout = config.get("timeout_seconds", 30)
    if (
        not isinstance(timeout, (int, float))
        or isinstance(timeout, bool)
        or not 5 <= timeout <= 180
    ):
        raise ValueError("图床请求超时须在 5–180 秒之间")
    retries = config.get("max_retries", 1)
    if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= 3:
        raise ValueError("图床重试次数须在 0–3 之间")
    for key in ("pixhost_domain", "endpoint", "field_name", "response_path", "auth_header"):
        if key in config and not isinstance(config[key], str):
            raise ValueError(f"image_host.{key} 必须是字符串")
    if "auth_token" in config and not isinstance(config["auth_token"], str):
        raise ValueError("image_host.auth_token 必须是字符串")
    if "block_publish_on_failure" in config and not isinstance(
        config["block_publish_on_failure"], bool
    ):
        raise ValueError("image_host.block_publish_on_failure 必须是布尔值")
    if provider in {"chevereto", "generic_http"} and not str(config.get("endpoint") or "").strip():
        # 允许尚未配置时保存（默认值即如此），但提供帮助信息在测试时给出
        pass


__all__ = [
    "DEFAULT_PIXHOST_DOMAIN",
    "DownloadedImage",
    "ImageHostError",
    "MASKED_SECRET",
    "compose_publish_description",
    "default_image_host_settings",
    "download_remote_image",
    "extract_uploaded_url",
    "mask_image_host_settings",
    "normalize_pixhost_result",
    "pixhost_direct_host",
    "pixhost_upload_url",
    "test_upload",
    "unmask_image_host_settings",
    "upload_image_bytes",
    "validate_image_host_config",
]

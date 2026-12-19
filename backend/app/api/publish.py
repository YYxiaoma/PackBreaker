"""发种（种子发布）接口。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.app.api.dependencies import (
    AccessPrincipal,
    require_admin_csrf_principal,
    require_admin_principal,
)
from backend.app.application.errors import ApplicationError
from backend.app.application.publish import (
    CreateTaskInput,
    PublishService,
    SourceInput,
    read_asset_file,
)
from backend.app.domain.errors import ErrorCode
from backend.app.domain.publish import (
    PublishReviewDecision,
    PublishSourceKind,
    PublishTaskType,
)
from backend.app.infrastructure.publish_image_host import (
    mask_image_host_settings,
    unmask_image_host_settings,
)
from backend.app.infrastructure.publish_ptgen import (
    check_ptgen_nodes,
    mask_metadata_settings,
    node_catalog,
    unmask_metadata_settings,
)

router = APIRouter(prefix="/publish", tags=["publish"])
READ_ACCESS = require_admin_principal
WRITE_ACCESS = require_admin_csrf_principal


def _service(request: Request) -> PublishService:
    return cast(PublishService, request.app.state.publish_service)


def _bad_request(detail: str, status: int = 400) -> ApplicationError:
    return ApplicationError(
        code=ErrorCode.PUBLISH_INVALID_INPUT.value,
        status=status,
        title="发种请求无效",
        detail=detail,
    )


def _version_from_if_match(value: str | None) -> int:
    if value is None:
        raise _bad_request("修改草稿必须提供 If-Match 版本", 428)
    match = re.fullmatch(r'"(\d+)"', value.strip())
    if match is None:
        raise _bad_request('If-Match 必须使用形如 "3" 的强 ETag')
    version = int(match.group(1))
    if version < 1:
        raise _bad_request("If-Match 版本非法")
    return version


class SourceInputModel(BaseModel):
    kind: PublishSourceKind
    site_id: str | None = None
    torrent_id: str | None = None
    infohash: str | None = None
    torrent_bytes: str | None = Field(default=None, description="base64 编码的 .torrent 文件内容")
    local_path: str | None = None
    name: str | None = None
    format: str = "v1"
    piece_length: int | None = None
    source_tag: str | None = None
    downloader_id: str | None = None


class CreateTaskRequest(BaseModel):
    type: PublishTaskType
    target_site_ids: list[str]
    sources: list[SourceInputModel]
    title: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class DraftPatchRequest(BaseModel):
    fields: dict[str, Any]


class ReviewRequest(BaseModel):
    decision: PublishReviewDecision
    mode: str = "QUEUE"
    downloader_id: str | None = None
    reason: str | None = None
    skip_dupe: bool = False


class BatchApproveRequest(BaseModel):
    item_ids: list[str] = Field(default_factory=list)
    mode: str = "QUEUE"
    downloader_id: str | None = None
    skip_dupe: bool = False


class SitePublishSettingRequest(BaseModel):
    enabled: bool


class InspectLocalRequest(BaseModel):
    path: str


class SettingsUpdateRequest(BaseModel):
    version: int | None = None
    data: dict[str, Any]


class PtGenTestRequest(BaseModel):
    douban_id: str = ""


class ResolveManualRequest(BaseModel):
    action: str = "auto"


class ScreenshotsRegenerateRequest(BaseModel):
    revision: int | None = None


def _decode_torrent_bytes(value: str | None) -> bytes | None:
    if not value:
        return None
    import base64
    import binascii

    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise _bad_request("torrent_bytes 不是合法 base64") from exc


@router.get("/capabilities")
def get_capabilities(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).capabilities()


@router.get("/catalog")
def get_catalog(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).catalog()


@router.get("/stats")
def get_stats(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    site_id: str | None = None,
) -> dict[str, Any]:
    return _service(request).stats(site_id=site_id)


@router.get("/settings")
def get_settings(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    service = _service(request)
    with service._session_factory() as session:  # noqa: SLF001
        from backend.app.infrastructure.persistence.models import PublishSetting

        row = session.get(PublishSetting, "default")
        version = row.version if row is not None else 1
    masked = mask_metadata_settings(service.get_settings())
    return {"version": version, "data": mask_image_host_settings(masked)}


@router.put("/settings")
def put_settings(
    request: Request,
    payload: SettingsUpdateRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    service = _service(request)
    current = service.get_settings()
    incoming = unmask_image_host_settings(unmask_metadata_settings(payload.data, current), current)
    data = service.update_settings(incoming, expected_version=payload.version)
    with service._session_factory() as session:  # noqa: SLF001
        from backend.app.infrastructure.persistence.models import PublishSetting

        row = session.get(PublishSetting, "default")
        version = row.version if row is not None else 1
    return {"version": version, "data": mask_image_host_settings(mask_metadata_settings(data))}


@router.get("/ptgen/nodes")
def get_ptgen_nodes(
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return {"items": node_catalog()}


@router.post("/ptgen/test")
async def test_ptgen(
    request: Request,
    payload: PtGenTestRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    settings = _service(request).get_settings()
    return await check_ptgen_nodes(payload.douban_id, settings.get("metadata"))


@router.post("/settings/image-host/test")
async def test_image_host(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).test_image_host()


@router.get("/sources/candidates")
def source_candidates(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    kind: str = Query("seeding"),
    site_id: str | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    items = _service(request).source_candidates(kind, site_id=site_id, query=query)
    return {"items": items}


@router.post("/sources/inspect-local")
def inspect_local(
    request: Request,
    payload: InspectLocalRequest,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    del request
    raw = payload.path.strip()
    if not raw:
        raise _bad_request("请输入本地影片路径")
    path = Path(raw)
    if not path.exists():
        return {
            "exists": False,
            "path": str(path),
            "message": "路径不存在或不可访问",
        }
    if path.is_file():
        files = [path]
        root = path.parent
    else:
        root = path
        files = sorted(item for item in root.rglob("*") if item.is_file())
    video_files = [
        item
        for item in files
        if item.suffix.lower()
        in {".mkv", ".mp4", ".ts", ".m2ts", ".avi", ".mov", ".m4v", ".webm", ".mpg", ".mpeg"}
    ]
    total = sum(item.stat().st_size for item in files)
    existing_torrents = [str(item) for item in root.glob("*.torrent")] + (
        [str(item) for item in root.parent.glob("*.torrent")] if path.is_file() else []
    )
    from backend.app.infrastructure.publish_media import guess_title

    primary = max(video_files, key=lambda item: item.stat().st_size) if video_files else None
    ignored_sample = [str(item.name) for item in files if "sample" in item.name.lower()]
    return {
        "exists": True,
        "path": str(path),
        "is_directory": path.is_dir(),
        "file_count": len(files),
        "total_bytes": total,
        "primary_video": primary.name if primary else None,
        "ignored_samples": ignored_sample,
        "existing_torrents": existing_torrents[:5],
        "title_guess": guess_title(primary.name if primary else path.name),
    }


@router.post("/sources/resolve-local")
def resolve_local_preview(
    request: Request,
    payload: CreateTaskRequest,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    del request, payload
    return {"supported": False, "message": "请在创建任务后查看来源定位结果"}


@router.get("/sources/{source_id}")
def source_detail(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).get_source_detail(source_id)


@router.patch("/sources/{source_id}/draft")
def patch_draft(
    request: Request,
    source_id: str,
    payload: DraftPatchRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    if_match: Annotated[str | None, Query(alias="if_match")] = None,
) -> dict[str, Any]:
    expected = _version_from_if_match(if_match)
    return _service(request).patch_draft(
        source_id, expected_revision=expected, fields=payload.fields
    )


@router.post("/sources/{source_id}/refresh-metadata")
async def refresh_metadata(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    if_match: Annotated[str | None, Query(alias="if_match")] = None,
) -> dict[str, Any]:
    expected = _version_from_if_match(if_match)
    return await _service(request).refresh_source_metadata(source_id, expected_revision=expected)


@router.post("/sources/{source_id}/precheck")
async def rerun_precheck(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).rerun_precheck(source_id)


@router.post("/sources/{source_id}/screenshots/regenerate")
async def regenerate_screenshots(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    payload: ScreenshotsRegenerateRequest | None = None,
) -> dict[str, Any]:
    revision = payload.revision if payload is not None else None
    return await _service(request).regenerate_screenshots(source_id, expected_revision=revision)


@router.post("/sources/{source_id}/build/pause")
def pause_build(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).pause_build(source_id)


@router.post("/sources/{source_id}/build/resume")
def resume_build(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).resume_build(source_id)


@router.post("/sources/{source_id}/build/cancel")
def cancel_build(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).cancel_build(source_id)


@router.post("/sources/{source_id}/ai-revise")
async def rerun_ai_revise(
    request: Request,
    source_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    result = await _service(request).rerun_ai_revise(source_id)
    return {"result": result}


@router.post("/sources/{source_id}/ai-revise/{review_id}/revert")
def revert_ai(
    request: Request,
    source_id: str,
    review_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    field: str | None = None,
) -> dict[str, Any]:
    return _service(request).revert_ai_change(source_id, review_id, field)


@router.get("/sources/{source_id}/assets/{asset_id}")
def get_asset(
    request: Request,
    source_id: str,
    asset_id: str,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> FileResponse:
    path, media_type = read_asset_file(_service(request), source_id, asset_id)
    return FileResponse(path, media_type=media_type)


@router.post("/tasks")
def create_task(
    request: Request,
    payload: CreateTaskRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    sources = tuple(
        SourceInput(
            kind=item.kind,
            site_id=item.site_id,
            torrent_id=item.torrent_id,
            infohash=item.infohash,
            torrent_bytes=_decode_torrent_bytes(item.torrent_bytes),
            local_path=item.local_path,
            name=item.name,
            format=item.format,
            piece_length=item.piece_length,
            source_tag=item.source_tag,
            downloader_id=item.downloader_id,
        )
        for item in payload.sources
    )
    task_id = _service(request).create_task(
        CreateTaskInput(
            type=payload.type,
            target_site_ids=tuple(payload.target_site_ids),
            sources=sources,
            title=payload.title,
            options=dict(payload.options),
        )
    )
    return _service(request).get_task(task_id)


@router.get("/tasks")
def list_tasks(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    type: str | None = Query(default=None, alias="type"),
    status: str | None = None,
    query: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    return _service(request).list_tasks(
        task_type=type, status=status, query=query, page=page, page_size=page_size
    )


@router.get("/tasks/{task_id}")
def get_task(
    request: Request,
    task_id: str,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).get_task(task_id)


@router.delete("/tasks/{task_id}")
def delete_task(
    request: Request,
    task_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    purge_assets: bool = False,
) -> dict[str, Any]:
    return _service(request).delete_task(task_id, purge_assets=purge_assets)


@router.get("/tasks/{task_id}/queue")
def task_queue(
    request: Request,
    task_id: str,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).task_queue(task_id)


@router.post("/tasks/{task_id}/approve")
def approve_task(
    request: Request,
    task_id: str,
    payload: BatchApproveRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    service = _service(request)
    detail = service.get_task(task_id)
    item_ids = payload.item_ids or [
        str(item["id"])
        for item in detail.get("items", [])
        if item.get("status") == "PENDING_REVIEW"
    ]
    if not item_ids:
        raise _bad_request("没有可确认发布的条目")
    return service.review_items(
        item_ids=item_ids,
        decision=PublishReviewDecision.APPROVE,
        mode=payload.mode,
        downloader_id=payload.downloader_id,
        skip_dupe=payload.skip_dupe,
    )


@router.post("/items/{item_id}/review")
def review_item(
    request: Request,
    item_id: str,
    payload: ReviewRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).review_items(
        item_ids=[item_id],
        decision=payload.decision,
        mode=payload.mode,
        downloader_id=payload.downloader_id,
        reason=payload.reason,
        skip_dupe=payload.skip_dupe,
    )


@router.post("/items/{item_id}/retry")
def retry_item(
    request: Request,
    item_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).retry_item(item_id)


@router.post("/items/{item_id}/reconcile")
async def reconcile_item(
    request: Request,
    item_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).reconcile_item(item_id)


@router.post("/items/{item_id}/re-add-seed")
async def re_add_seed(
    request: Request,
    item_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).re_add_seed(item_id)


@router.post("/items/{item_id}/resolve-manual")
async def resolve_manual(
    request: Request,
    item_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    payload: ResolveManualRequest | None = None,
) -> dict[str, Any]:
    action = payload.action if payload is not None else "auto"
    return await _service(request).resolve_manual(item_id, action=action)


@router.post("/queue/{entry_id}/cancel")
def cancel_queue_entry(
    request: Request,
    entry_id: str,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).cancel_queue_entry(entry_id)


@router.put("/sites/{site_id}/setting")
def set_site_publish(
    request: Request,
    site_id: str,
    payload: SitePublishSettingRequest,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).set_site_publish(site_id, enabled=payload.enabled)

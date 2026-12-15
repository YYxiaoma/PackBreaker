"""任务中心 · 辅种任务接口。

计划任务 CRUD、批次与执行记录查询、统计卡片与候选预览；执行类接口
（手动执行 / 计划任务立即执行 / 失败重试）与源种子扫描只入队并返回 202，
真正的下载器 ADD 与扫描由后台 ``CrossSeedDriver`` 推进，前端通过轮询
``GET /batches/{id}``、``GET /runs/{id}``、``GET /sources/scan/{id}`` 拿结果。

计划任务是作用域型的（下载器集合 + 过滤条件），``POST /tasks/scope-preview``
让用户在保存前先确认「这套过滤器会命中多少种子」。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Header, Query, Request, status
from pydantic import BaseModel, Field

from backend.app.api.dependencies import (
    AccessPrincipal,
    require_admin_csrf_principal,
    require_admin_principal,
)
from backend.app.application.cross_seeding import CrossSeedService
from backend.app.application.cross_seeding_index_settings import CrossSeedIndexSettingUpdate
from backend.app.application.errors import ApplicationError

router = APIRouter(prefix="/cross-seeding", tags=["cross-seeding"])
READ_ACCESS = require_admin_principal
WRITE_ACCESS = require_admin_csrf_principal


def _service(request: Request) -> CrossSeedService:
    return cast(CrossSeedService, request.app.state.cross_seed_service)


class CrossSeedSummaryResponse(BaseModel):
    source_count: int
    last_scanned_at: datetime | None = None
    candidate_count: int
    success_today: int
    failed_today: int
    skipped_today: int
    site_count: int
    run_count: int
    auto_approved: bool


class CrossSeedSourceResponse(BaseModel):
    source_key: str
    downloader_id: str
    downloader_name: str | None = None
    torrent_hash: str
    site_key: str | None = None
    name: str
    size_bytes: int
    save_path: str
    strategies: list[str]
    seeded_sites: list[str]
    status: str
    member_count: int = 1
    member_downloaders: list[str] = Field(default_factory=list)
    torrent_hashes: list[str] = Field(default_factory=list)
    fingerprint: dict[str, Any] = Field(default_factory=dict)
    first_seen_at: datetime | None = None


class CrossSeedFacetValue(BaseModel):
    value: str
    count: int


class CrossSeedFacetResponse(BaseModel):
    total: int
    tags: list[CrossSeedFacetValue] = Field(default_factory=list)
    categories: list[CrossSeedFacetValue] = Field(default_factory=list)
    paths: list[CrossSeedFacetValue] = Field(default_factory=list)


class CrossSeedScanRequest(BaseModel):
    downloader_ids: list[str] = Field(default_factory=list)


class CrossSeedScanJobResponse(BaseModel):
    """扫描任务：POST 返回入队结果，GET 返回进度，两者共用同一契约。"""

    scan_id: str
    status: str
    trigger_label: str
    downloader_ids: list[str] = Field(default_factory=list)
    scanned: int = 0
    added: int = 0
    removed: int = 0
    message: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    accepted: bool = True
    detail: str | None = None


class CrossSeedTaskResponse(BaseModel):
    id: str
    name: str
    source_downloader_ids: list[str]
    source_filters: dict[str, Any]
    filter_summary: list[str] = Field(default_factory=list)
    max_sources_per_run: int
    max_adds_per_run: int
    max_name_search_per_run: int
    skip_seeded_sites: bool
    only_new_since_last_run: bool
    recall_strategy: str
    target_sites: list[str]
    schedule_mode: str
    cron_expression: str | None
    interval_minutes: int | None
    dry_run: bool
    notify: bool
    status: str
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_window_at: datetime | None
    catch_up_mode: str
    catch_up_max_windows: int
    catch_up_lookback_minutes: int
    last_catch_up: dict[str, Any] | None
    last_result: str | None
    version: int
    created_at: datetime
    updated_at: datetime


class CrossSeedTaskDeleteResponse(BaseModel):
    deleted: bool
    id: str


class CrossSeedTaskListResponse(BaseModel):
    items: list[CrossSeedTaskResponse]
    total: int
    page: int
    page_size: int


class CrossSeedTaskCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    # 作用域：扫哪些下载器 + 哪些种子
    source_downloader_ids: list[str] = Field(min_length=1, max_length=32)
    source_filters: dict[str, Any] = Field(default_factory=dict)
    target_sites: list[str] = Field(min_length=1)
    recall_strategy: Literal["AUTO", "PIECES_FIRST", "NAME_ONLY"] = "AUTO"
    # 预算：0 表示不限（仅 max_sources_per_run 允许 0）
    max_sources_per_run: int = Field(default=2000, ge=0, le=20000)
    max_adds_per_run: int = Field(default=50, ge=1, le=500)
    max_name_search_per_run: int = Field(default=20, ge=0, le=500)
    skip_seeded_sites: bool = True
    only_new_since_last_run: bool = True
    schedule_mode: Literal["MANUAL", "CRON", "INTERVAL"] = "MANUAL"
    cron_expression: str | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=10080)
    catch_up_mode: Literal["NONE", "SINGLE", "PER_WINDOW"] = "SINGLE"
    catch_up_max_windows: int = Field(default=6, ge=1, le=72)
    catch_up_lookback_minutes: int = Field(default=1440, ge=60, le=10080)
    dry_run: bool = False
    notify: bool = True


class CrossSeedTaskUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    source_downloader_ids: list[str] | None = Field(default=None, min_length=1, max_length=32)
    source_filters: dict[str, Any] | None = None
    target_sites: list[str] | None = None
    recall_strategy: Literal["AUTO", "PIECES_FIRST", "NAME_ONLY"] | None = None
    max_sources_per_run: int | None = Field(default=None, ge=0, le=20000)
    max_adds_per_run: int | None = Field(default=None, ge=1, le=500)
    max_name_search_per_run: int | None = Field(default=None, ge=0, le=500)
    skip_seeded_sites: bool | None = None
    only_new_since_last_run: bool | None = None
    schedule_mode: Literal["MANUAL", "CRON", "INTERVAL"] | None = None
    cron_expression: str | None = None
    interval_minutes: int | None = Field(default=None, ge=5, le=10080)
    catch_up_mode: Literal["NONE", "SINGLE", "PER_WINDOW"] | None = None
    catch_up_max_windows: int | None = Field(default=None, ge=1, le=72)
    catch_up_lookback_minutes: int | None = Field(default=None, ge=60, le=10080)
    dry_run: bool | None = None
    notify: bool | None = None
    status: Literal["ENABLED", "PAUSED"] | None = None


class CrossSeedScopePreviewRequest(BaseModel):
    source_downloader_ids: list[str] = Field(min_length=1, max_length=32)
    source_filters: dict[str, Any] = Field(default_factory=dict)


class CrossSeedScopeSample(BaseModel):
    source_key: str
    name: str
    site_key: str | None = None
    downloader_name: str | None = None
    save_path: str
    size_bytes: int
    member_count: int = 1


class CrossSeedScopePreviewResponse(BaseModel):
    downloader_ids: list[str]
    considered: int
    matched: int
    sources: int
    filtered: dict[str, int] = Field(default_factory=dict)
    samples: list[CrossSeedScopeSample] = Field(default_factory=list)
    scanned_at: datetime


class CrossSeedRunAcceptedResponse(BaseModel):
    run_id: str
    accepted: bool


class CrossSeedBatchAcceptedResponse(BaseModel):
    batch_id: str
    accepted: bool = True
    status: str | None = None
    detail: str | None = None


class CrossSeedCandidateResponse(BaseModel):
    id: str
    # 预览阶段的候选 id（site:torrent_id），用于和执行记录里的 uuid 对齐
    preview_id: str | None = None
    site_key: str
    remote_torrent_id: str
    title: str
    info_hash: str | None
    pieces_hash: str | None
    strategy: str | None
    status: str
    confidence: str | None
    evidence: dict[str, Any]
    size_delta_bytes: int | None
    reason: str | None


class CrossSeedRunResponse(BaseModel):
    id: str
    task_id: str | None
    batch_id: str | None = None
    source: str
    trigger_label: str
    trigger_kind: str
    schedule_window_start: datetime | None
    schedule_window_end: datetime | None
    catch_up_windows: int
    source_key: str
    source_torrent_name: str
    source_site_key: str | None
    target_site_key: str
    strategy: str | None
    status: str
    result: str | None
    error_code: str | None
    error_detail: str | None
    duration_ms: int
    torrent_hash: str | None
    allow_name_search: bool = True
    started_at: datetime
    finished_at: datetime | None


class CrossSeedRunDetailResponse(CrossSeedRunResponse):
    candidates: list[CrossSeedCandidateResponse]


class CrossSeedRunListResponse(BaseModel):
    items: list[CrossSeedRunResponse]
    total: int
    page: int
    page_size: int
    counts: dict[str, int]


class CrossSeedBatchItemResponse(BaseModel):
    source_key: str
    source_name: str
    size_bytes: int
    state: str
    skip_reason: str
    skip_detail: str | None = None
    run_id: str | None = None
    updated_at: datetime


class CrossSeedBatchResponse(BaseModel):
    id: str
    task_id: str | None
    trigger_label: str
    trigger_kind: str
    schedule_window_start: datetime | None
    schedule_window_end: datetime | None
    catch_up_windows: int
    status: str
    phase: str
    dry_run: bool
    downloader_ids: list[str] = Field(default_factory=list)
    target_sites: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    skip_reasons: dict[str, int] = Field(default_factory=dict)
    result: str | None
    error_code: str | None
    error_detail: str | None
    started_at: datetime
    finished_at: datetime | None
    created_at: datetime


class CrossSeedBatchDetailResponse(CrossSeedBatchResponse):
    items: list[CrossSeedBatchItemResponse] = Field(default_factory=list)
    item_total: int = 0
    runs: list[CrossSeedRunResponse] = Field(default_factory=list)


class CrossSeedBatchListResponse(BaseModel):
    items: list[CrossSeedBatchResponse]
    total: int
    page: int
    page_size: int


class CrossSeedSettingsResponse(BaseModel):
    auto_approved: bool
    request_budget: int
    request_interval_seconds: int
    cache_ttl_hours: int
    skip_checking: bool
    index_enabled: bool = False
    index_providers: list[str] = Field(default_factory=list)


class CrossSeedIndexStatusResponse(BaseModel):
    enabled: bool
    providers: list[str] = Field(default_factory=list)
    valid_hits: int = 0


class CrossSeedIndexSettingResponse(BaseModel):
    enabled: bool
    token_configured: bool
    base_url: str
    batch_size: int
    sid_map: dict[str, str] = Field(default_factory=dict)
    auto_refresh_enabled: bool
    refresh_interval_minutes: int
    refresh_batch_size: int
    refresh_cursor: str | None = None
    refresh_processed: int = 0
    refresh_total: int = 0
    refresh_round_started_at: datetime | None = None
    refresh_last_at: datetime | None = None
    refresh_last_result: dict[str, Any] = Field(default_factory=dict)
    connection_status: Literal["UNTESTED", "OK", "FAILED"] = "UNTESTED"
    last_test_at: datetime | None = None
    last_error_code: str | None = None
    version: int
    created_at: datetime
    updated_at: datetime


class CrossSeedIndexSettingUpdateRequest(BaseModel):
    enabled: bool = False
    token_action: Literal["KEEP", "SET", "CLEAR"] = "KEEP"
    token: str | None = Field(default=None, max_length=512)
    base_url: str = Field(default="https://2025.iyuu.cn", max_length=2048)
    batch_size: int = Field(default=200, ge=1, le=200)
    sid_map: dict[str, str] = Field(default_factory=dict)
    auto_refresh_enabled: bool = False
    refresh_interval_minutes: int = Field(default=30, ge=5, le=1440)
    refresh_batch_size: int = Field(default=200, ge=1, le=2000)
    expected_version: int | None = Field(default=None, ge=1)


class CrossSeedIndexProbeRequest(BaseModel):
    token: str | None = Field(default=None, max_length=512)
    base_url: str | None = Field(default=None, max_length=2048)


class CrossSeedIndexProbeResponse(BaseModel):
    status: Literal["OK", "FAILED"]
    tested_at: datetime
    site_count: int = 0
    error_code: str | None = None
    base_url: str


class CrossSeedIndexRefreshResponse(BaseModel):
    requested: int = 0
    hits: int = 0
    providers: dict[str, Any] = Field(default_factory=dict)
    cursor: str | None = None
    processed: int = 0
    total: int = 0
    wrapped: bool = False
    batch_size: int = 0
    refreshed_at: datetime | None = None


class CrossSeedCacheClearResponse(BaseModel):
    cleared: bool
    plans_cleared: int = 0


class CrossSeedPreviewRequest(BaseModel):
    source_key: str = Field(min_length=1)
    target_sites: list[str] = Field(min_length=1)
    recall_strategy: Literal["AUTO", "PIECES_FIRST", "NAME_ONLY"] = "AUTO"
    dry_run: bool = False


class CrossSeedPreviewResponse(BaseModel):
    plan_digest: str
    candidates: list[CrossSeedCandidateResponse]
    layers: list[str] = Field(default_factory=list)


class CrossSeedExecuteRequest(BaseModel):
    plan_digest: str = Field(min_length=1)
    expected_candidate_count: int | None = Field(default=None, ge=0)
    dry_run: bool = False


class CrossSeedActionResponse(BaseModel):
    run_id: str | None
    accepted: bool = True


class CrossSeedExecuteOutcome(BaseModel):
    candidate_id: str
    site_key: str
    status: str
    result: str | None = None
    error_code: str | None = None
    detail: str
    journal_id: str | None = None
    torrent_hash: str | None = None
    verification_level: str | None = None


class CrossSeedReconcileResponse(BaseModel):
    run_id: str
    reconciled: int = 0
    pending: int = 0


class CrossSeedExecuteResponse(BaseModel):
    run_id: str
    accepted: bool = True
    # 入队后立即返回 RUNNING；试运行为 COMPLETED + result=DRY_RUN。
    status: str | None = None
    result: str | None = None
    error_code: str | None = None
    detail: str | None = None
    added: int = 0
    existed: int = 0
    reconcile_required: int = 0
    failed: int = 0
    outcomes: list[CrossSeedExecuteOutcome] = Field(default_factory=list)


@router.get("/summary", response_model=CrossSeedSummaryResponse)
async def get_summary(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).summary()


@router.get("/sources", response_model=list[CrossSeedSourceResponse])
async def list_sources(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    keyword: str = Query(default="", max_length=255),
) -> list[dict[str, Any]]:
    return _service(request).list_sources(keyword=keyword)


@router.get("/sources/facets", response_model=CrossSeedFacetResponse)
async def get_source_facets(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    downloader_ids: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    """过滤条件的候选值：标签、分类、目录。只读下载器列表，不写库。"""

    return await _service(request).facets(downloader_ids=list(downloader_ids or []))


@router.post(
    "/sources/scan",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CrossSeedScanJobResponse,
)
async def scan_sources(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    payload: CrossSeedScanRequest | None = None,
) -> dict[str, Any]:
    scope = payload.downloader_ids if payload is not None else []
    return _service(request).enqueue_scan(downloader_ids=scope)


@router.get("/sources/scan/{scan_id}", response_model=CrossSeedScanJobResponse)
async def get_scan_job(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    scan_id: str,
) -> dict[str, Any]:
    return _service(request).get_scan(scan_id)


@router.get("/tasks", response_model=CrossSeedTaskListResponse)
async def list_tasks(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    status_filter: str | None = Query(default=None, alias="status"),
    target_site: str | None = Query(default=None, max_length=64),
    keyword: str = Query(default="", max_length=255),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    return _service(request).list_tasks(
        status=status_filter,
        target_site=target_site,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


@router.post("/tasks/scope-preview", response_model=CrossSeedScopePreviewResponse)
async def preview_scope(
    payload: CrossSeedScopePreviewRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    """按作用域试算：命中多少、被哪条规则挡掉多少、样例是什么。

    只读：不写扫描结果、不建批次、不碰下载器写入。
    """

    return await _service(request).scope_preview(payload.model_dump())


@router.get("/tasks/{task_id}", response_model=CrossSeedTaskResponse)
async def get_task(
    task_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).get_task(task_id)


@router.post("/tasks", status_code=status.HTTP_201_CREATED, response_model=CrossSeedTaskResponse)
async def create_task(
    payload: CrossSeedTaskCreateRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).create_task(payload.model_dump())


@router.put("/tasks/{task_id}", response_model=CrossSeedTaskResponse)
async def update_task(
    task_id: str,
    payload: CrossSeedTaskUpdateRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    try:
        expected_version = int(str(if_match or "").strip('"'))
    except ValueError as exc:
        raise ApplicationError(
            code="CROSS_SEED_VERSION_CONFLICT",
            status=428,
            title="缺少有效的 If-Match",
            detail="更新计划任务必须提供当前版本号",
        ) from exc
    data = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    if payload.cron_expression is None and "cron_expression" in payload.model_dump(
        exclude_unset=True
    ):
        data["cron_expression"] = None
    return _service(request).update_task(task_id, expected_version=expected_version, payload=data)


@router.delete("/tasks/{task_id}", response_model=CrossSeedTaskDeleteResponse)
async def delete_task(
    task_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    try:
        expected_version = int(str(if_match or "").strip('"'))
    except ValueError as exc:
        raise ApplicationError(
            code="CROSS_SEED_VERSION_CONFLICT",
            status=428,
            title="缺少有效的 If-Match",
            detail="删除计划任务必须提供当前版本号",
        ) from exc
    return _service(request).delete_task(task_id, expected_version=expected_version)


@router.post(
    "/tasks/{task_id}/run",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CrossSeedBatchAcceptedResponse,
)
async def run_task(
    task_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).run_task_now(task_id)


@router.get("/batches", response_model=CrossSeedBatchListResponse)
async def list_batches(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    task_id: str | None = Query(default=None, max_length=36),
    result: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    return _service(request).list_batches(
        task_id=task_id, result=result, page=page, page_size=page_size
    )


@router.get("/batches/{batch_id}", response_model=CrossSeedBatchDetailResponse)
async def get_batch(
    batch_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    item_limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    return _service(request).get_batch(batch_id, item_limit=item_limit)


@router.get("/runs", response_model=CrossSeedRunListResponse)
async def list_runs(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
    task_id: str | None = Query(default=None, max_length=36),
    batch_id: str | None = Query(default=None, max_length=36),
    source: str | None = Query(default=None),
    result: str | None = Query(default=None),
    target_site: str | None = Query(default=None, max_length=64),
    strategy: str | None = Query(default=None, max_length=32),
    error_code: str | None = Query(default=None, max_length=64),
    keyword: str = Query(default="", max_length=255),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    return _service(request).list_runs(
        task_id=task_id,
        batch_id=batch_id,
        source=source,
        result=result,
        target_site=target_site,
        strategy=strategy,
        error_code=error_code,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


@router.get("/runs/{run_id}", response_model=CrossSeedRunDetailResponse)
async def get_run(
    run_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).get_run(run_id)


@router.post(
    "/runs/{run_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CrossSeedExecuteResponse,
)
async def retry_run(
    run_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).retry_run(run_id)


@router.post(
    "/runs/{run_id}/reconcile",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CrossSeedReconcileResponse,
)
async def reconcile_run(
    run_id: str,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).reconcile_run(run_id)


@router.post("/preview", response_model=CrossSeedPreviewResponse)
async def preview(
    payload: CrossSeedPreviewRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).preview(payload.model_dump())


@router.post(
    "/execute",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=CrossSeedExecuteResponse,
)
async def execute(
    payload: CrossSeedExecuteRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return await _service(request).execute(payload.model_dump())


@router.get("/settings", response_model=CrossSeedSettingsResponse)
async def get_settings(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    return _service(request).settings()


@router.post("/cache/clear", response_model=CrossSeedCacheClearResponse)
async def clear_cache(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    return _service(request).clear_cache()


def _index_service(request: Request) -> Any | None:
    return getattr(request.app.state, "cross_seed_index_service", None)


@router.get("/index/status", response_model=CrossSeedIndexStatusResponse)
async def get_index_status(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    service = _index_service(request)
    if service is None:
        return {"enabled": False, "providers": [], "valid_hits": 0}
    return dict(service.status())


@router.post("/index/refresh", response_model=CrossSeedIndexRefreshResponse)
async def refresh_index(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
    limit: int = Query(default=200, ge=1, le=2000),
) -> dict[str, Any]:
    """推进一片全量刷新；反复调用会带着 cursor 扫完全部源种子。"""

    settings_service = _index_settings_service(request)
    if settings_service is None:
        return await _service(request).refresh_hash_index(limit=limit)
    result: dict[str, Any] = await settings_service.refresh_slice(batch_size=limit)
    return result


def _index_settings_service(request: Request) -> Any | None:
    return getattr(request.app.state, "cross_seed_index_setting_service", None)


@router.get("/index/settings", response_model=CrossSeedIndexSettingResponse)
async def get_index_settings(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(READ_ACCESS)],
) -> dict[str, Any]:
    service = _index_settings_service(request)
    if service is None:
        raise ApplicationError(
            code="CROSS_SEED_INDEX_UNAVAILABLE",
            status=503,
            title="索引配置不可用",
            detail="索引配置服务未初始化",
        )
    return dict(service.get())


@router.put("/index/settings", response_model=CrossSeedIndexSettingResponse)
async def update_index_settings(
    payload: CrossSeedIndexSettingUpdateRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    service = _index_settings_service(request)
    if service is None:
        raise ApplicationError(
            code="CROSS_SEED_INDEX_UNAVAILABLE",
            status=503,
            title="索引配置不可用",
            detail="索引配置服务未初始化",
        )
    change = CrossSeedIndexSettingUpdate(
        enabled=payload.enabled,
        token_action=payload.token_action,
        token=payload.token,
        base_url=payload.base_url,
        batch_size=payload.batch_size,
        sid_map=dict(payload.sid_map),
        auto_refresh_enabled=payload.auto_refresh_enabled,
        refresh_interval_minutes=payload.refresh_interval_minutes,
        refresh_batch_size=payload.refresh_batch_size,
    )
    return dict(service.update(change, expected_version=payload.expected_version))


@router.post("/index/settings/probe", response_model=CrossSeedIndexProbeResponse)
async def probe_index_settings(
    payload: CrossSeedIndexProbeRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(WRITE_ACCESS)],
) -> dict[str, Any]:
    """验证 Token：带 token 时测草稿值，不带则测已保存的凭证。"""

    service = _index_settings_service(request)
    if service is None:
        raise ApplicationError(
            code="CROSS_SEED_INDEX_UNAVAILABLE",
            status=503,
            title="索引配置不可用",
            detail="索引配置服务未初始化",
        )
    return dict(await service.probe(token=payload.token, base_url=payload.base_url))

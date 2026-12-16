"""新手引导接口：只读状态聚合 + 用户偏好写入。

``GET /onboarding`` 只读数据库并返回上手清单完成度与漫游状态，不触发任何外部访问；
``PUT /onboarding/preferences`` 只更新引导偏好单例，省略的字段保持不变。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.app.api.dependencies import (
    AccessPrincipal,
    require_admin_csrf_principal,
    require_admin_principal,
)
from backend.app.application.onboarding import (
    ONBOARDING_TOUR_VERSION,
    OnboardingService,
    OnboardingStateView,
)
from backend.app.infrastructure.runtime import RuntimeManager

router = APIRouter(tags=["onboarding"])
ONBOARDING_READ = require_admin_principal
ONBOARDING_WRITE = require_admin_csrf_principal


def _service(request: Request) -> OnboardingService:
    runtime = cast(RuntimeManager, request.app.state.runtime)
    return OnboardingService(runtime.session_factory)


class OnboardingChecklistItemResponse(BaseModel):
    key: str
    title: str
    hint: str
    route: str
    optional: bool
    completed: bool


class OnboardingChecklistResponse(BaseModel):
    items: list[OnboardingChecklistItemResponse]
    completed_count: int
    total_count: int
    all_completed: bool


class OnboardingTourResponse(BaseModel):
    current_version: int
    seen_version: int
    should_auto_start: bool


class OnboardingPreferencesResponse(BaseModel):
    checklist_collapsed: bool
    checklist_hidden: bool


class OnboardingStateResponse(BaseModel):
    generated_at: datetime
    tour: OnboardingTourResponse
    preferences: OnboardingPreferencesResponse
    checklist: OnboardingChecklistResponse


class OnboardingPreferencesUpdateRequest(BaseModel):
    tour_seen_version: int | None = Field(default=None, ge=0, le=ONBOARDING_TOUR_VERSION)
    checklist_collapsed: bool | None = None
    checklist_hidden: bool | None = None


def _state_response(state: OnboardingStateView) -> OnboardingStateResponse:
    items = [
        OnboardingChecklistItemResponse(
            key=item.key,
            title=item.title,
            hint=item.hint,
            route=item.route,
            optional=item.optional,
            completed=item.completed,
        )
        for item in state.checklist
    ]
    completed_count = sum(1 for item in items if item.completed)
    return OnboardingStateResponse(
        generated_at=state.generated_at,
        tour=OnboardingTourResponse(
            current_version=state.tour_current_version,
            seen_version=state.preferences.tour_seen_version,
            should_auto_start=state.should_auto_start,
        ),
        preferences=OnboardingPreferencesResponse(
            checklist_collapsed=state.preferences.checklist_collapsed,
            checklist_hidden=state.preferences.checklist_hidden,
        ),
        checklist=OnboardingChecklistResponse(
            items=items,
            completed_count=completed_count,
            total_count=len(items),
            all_completed=completed_count == len(items),
        ),
    )


def _no_store(response: OnboardingStateResponse) -> JSONResponse:
    return JSONResponse(
        response.model_dump(mode="json"),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/onboarding", response_model=OnboardingStateResponse)
async def get_onboarding_state(
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(ONBOARDING_READ)],
) -> JSONResponse:
    """只读聚合：不探测站点/下载器，不写任何业务表。"""

    return _no_store(_state_response(_service(request).get_state()))


@router.put("/onboarding/preferences", response_model=OnboardingStateResponse)
async def update_onboarding_preferences(
    payload: OnboardingPreferencesUpdateRequest,
    request: Request,
    _principal: Annotated[AccessPrincipal, Depends(ONBOARDING_WRITE)],
) -> JSONResponse:
    """只写引导偏好；省略的字段保持当前值。"""

    state = _service(request).update_preferences(
        tour_seen_version=payload.tour_seen_version,
        checklist_collapsed=payload.checklist_collapsed,
        checklist_hidden=payload.checklist_hidden,
    )
    return _no_store(_state_response(state))

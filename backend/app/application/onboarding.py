"""新手引导应用服务。

- 读：``get_state`` 只读数据库，把「上手清单」每一项映射为对真实业务表的只读计数，
  不探测站点/下载器、不访问索引或文件系统，也不会创建任务或运行记录。
- 写：``update_preferences`` 只更新 ``onboarding_preference`` 单例（漫游已读版本、
  清单收起/隐藏），不触碰任何业务数据。

清单判定口径：
- ``site_ready``：存在已启用且最近连接测试为 OK 的站点；
- ``downloader_ready``：存在已启用且最近连接测试为 OK 的下载器；
- ``iyuu_ready``（可选）：IYUU 索引配置已保存 Token；
- ``unpack_task_created``：至少存在一条拆包任务定义；
- ``dry_run_completed``：至少存在一条试运行记录——试运行批次（``cross_seed_batch.dry_run``）
  或单种子候选预览试运行运行（``cross_seed_run.result = 'DRY_RUN'``），只记录、不写入下载器。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.domain.cross_seeding import CrossSeedRunResult
from backend.app.infrastructure.persistence.database import begin_immediate_write
from backend.app.infrastructure.persistence.models import (
    CrossSeedBatch,
    CrossSeedIndexSetting,
    CrossSeedRun,
    Downloader,
    OnboardingPreference,
    PublishItem,
    PublishTask,
    Site,
    UnpackDefinition,
    utc_now,
)

ONBOARDING_TOUR_VERSION = 2
_PREFERENCE_ID = "default"


@dataclass(frozen=True)
class OnboardingChecklistItemTemplate:
    key: str
    title: str
    hint: str
    route: str
    optional: bool = False


# 顺序即首次配置的推荐顺序：站点 → 下载器 → IYUU → 拆包任务 → 试运行。
_CHECKLIST_ITEMS: tuple[OnboardingChecklistItemTemplate, ...] = (
    OnboardingChecklistItemTemplate(
        key="site_ready",
        title="配置站点并测试连接",
        hint="在「站点配置」添加站点并测试连接；使用 CookieCloud 自动同步也可以。",
        route="配置中心/站点配置",
    ),
    OnboardingChecklistItemTemplate(
        key="downloader_ready",
        title="添加下载器并连接成功",
        hint="在「下载器配置」添加 qBittorrent 或 Transmission，保存并完成连接测试。",
        route="配置中心/下载器配置",
    ),
    OnboardingChecklistItemTemplate(
        key="iyuu_ready",
        title="配置 IYUU 索引凭证",
        hint="使用跨站辅种时，需要在「IYUU配置」保存 Token。",
        route="配置中心/IYUU配置",
        optional=True,
    ),
    OnboardingChecklistItemTemplate(
        key="unpack_task_created",
        title="创建第一个拆包任务",
        hint="在「数据拆包」创建手动或监控任务；先创建定义，不要求立即执行。",
        route="任务中心/数据拆包",
    ),
    OnboardingChecklistItemTemplate(
        key="dry_run_completed",
        title="体验一次无副作用试运行",
        hint="在「辅种任务」执行一次试运行（候选预览或任务试运行均可）：只记录命中，不向下载器写入。",
        route="任务中心/辅种任务",
    ),
    OnboardingChecklistItemTemplate(
        key="publish_task_created",
        title="创建第一个发种任务",
        hint="在「任务中心/发种任务」选择一种多站、一站多种或自制发种；需要已连接下载器、可发种站点与本地影片数据。",
        route="任务中心/发种任务",
    ),
    OnboardingChecklistItemTemplate(
        key="publish_reviewed",
        title="审核并发布一个种子",
        hint="打开审核页检查 AI 修正标注、截图与预检结果，确认发布。",
        route="任务中心/发种任务",
    ),
)


@dataclass(frozen=True)
class OnboardingChecklistItemView:
    key: str
    title: str
    hint: str
    route: str
    optional: bool
    completed: bool


@dataclass(frozen=True)
class OnboardingPreferenceView:
    tour_seen_version: int
    checklist_collapsed: bool
    checklist_hidden: bool


@dataclass(frozen=True)
class OnboardingStateView:
    generated_at: datetime
    tour_current_version: int
    preferences: OnboardingPreferenceView
    checklist: tuple[OnboardingChecklistItemView, ...]

    @property
    def should_auto_start(self) -> bool:
        return self.preferences.tour_seen_version < self.tour_current_version


def checklist_items(completed: dict[str, bool]) -> tuple[OnboardingChecklistItemView, ...]:
    return tuple(
        OnboardingChecklistItemView(
            key=item.key,
            title=item.title,
            hint=item.hint,
            route=item.route,
            optional=item.optional,
            completed=bool(completed.get(item.key, False)),
        )
        for item in _CHECKLIST_ITEMS
    )


def preference_view(row: OnboardingPreference | None) -> OnboardingPreferenceView:
    if row is None:
        return OnboardingPreferenceView(
            tour_seen_version=0,
            checklist_collapsed=False,
            checklist_hidden=False,
        )
    return OnboardingPreferenceView(
        tour_seen_version=row.tour_seen_version,
        checklist_collapsed=row.checklist_collapsed,
        checklist_hidden=row.checklist_hidden,
    )


def _checklist_completion(session: Session) -> dict[str, bool]:
    site_ok = session.scalar(
        select(Site.id).where(Site.enabled.is_(True), Site.connection_status == "OK").limit(1)
    )
    downloader_ok = session.scalar(
        select(Downloader.id)
        .where(Downloader.enabled.is_(True), Downloader.connection_status == "OK")
        .limit(1)
    )
    iyuu_token = session.scalar(
        select(CrossSeedIndexSetting.id)
        .where(CrossSeedIndexSetting.token_secret_id.is_not(None))
        .limit(1)
    )
    unpack_task = session.scalar(select(UnpackDefinition.id).limit(1))
    dry_run_batch = session.scalar(
        select(CrossSeedBatch.id).where(CrossSeedBatch.dry_run.is_(True)).limit(1)
    )
    # 单种子「候选预览 → 试运行」只落 cross_seed_run（无批次），同样算一次无副作用试运行。
    dry_run_run = session.scalar(
        select(CrossSeedRun.id)
        .where(CrossSeedRun.result == CrossSeedRunResult.DRY_RUN.value)
        .limit(1)
    )
    publish_task = session.scalar(select(PublishTask.id).limit(1))
    publish_reviewed = session.scalar(
        select(PublishItem.id).where(PublishItem.status.in_(["SUBMITTED", "SEEDING"])).limit(1)
    )
    return {
        "site_ready": site_ok is not None,
        "downloader_ready": downloader_ok is not None,
        "iyuu_ready": iyuu_token is not None,
        "unpack_task_created": unpack_task is not None,
        "dry_run_completed": dry_run_batch is not None or dry_run_run is not None,
        "publish_task_created": publish_task is not None,
        "publish_reviewed": publish_reviewed is not None,
    }


class OnboardingService:
    """新手引导状态聚合与偏好持久化。"""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def get_state(self, *, now: datetime | None = None) -> OnboardingStateView:
        with self._session_factory() as session:
            row = session.get(OnboardingPreference, _PREFERENCE_ID)
            preferences = preference_view(row)
            completed = _checklist_completion(session)
        return OnboardingStateView(
            generated_at=(now or datetime.now(UTC)).astimezone(UTC),
            tour_current_version=ONBOARDING_TOUR_VERSION,
            preferences=preferences,
            checklist=checklist_items(completed),
        )

    def update_preferences(
        self,
        *,
        tour_seen_version: int | None = None,
        checklist_collapsed: bool | None = None,
        checklist_hidden: bool | None = None,
    ) -> OnboardingStateView:
        now = utc_now()
        with self._session_factory() as session:
            begin_immediate_write(session)
            row = session.get(OnboardingPreference, _PREFERENCE_ID)
            created = row is None
            if row is None:
                row = OnboardingPreference(
                    id=_PREFERENCE_ID,
                    tour_seen_version=0,
                    checklist_collapsed=False,
                    checklist_hidden=False,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            changed = False
            if tour_seen_version is not None and row.tour_seen_version != tour_seen_version:
                row.tour_seen_version = tour_seen_version
                changed = True
            if checklist_collapsed is not None and row.checklist_collapsed != checklist_collapsed:
                row.checklist_collapsed = checklist_collapsed
                changed = True
            if checklist_hidden is not None and row.checklist_hidden != checklist_hidden:
                row.checklist_hidden = checklist_hidden
                changed = True
            if changed and not created:
                row.version += 1
                row.updated_at = now
            session.commit()
        return self.get_state()

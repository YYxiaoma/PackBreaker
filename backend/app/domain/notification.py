from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class NotificationChannelKind(StrEnum):
    TELEGRAM = "TELEGRAM"
    SERVERCHAN = "SERVERCHAN"


class NotificationEventType(StrEnum):
    AUTH_LOGIN_SUCCESS = "AUTH_LOGIN_SUCCESS"
    AUTH_PASSWORD_CHANGED = "AUTH_PASSWORD_CHANGED"
    TASK_EXECUTION_RESULT = "TASK_EXECUTION_RESULT"
    DOWNLOADER_CREATED = "DOWNLOADER_CREATED"
    SITE_CREATED = "SITE_CREATED"
    VERSION_UPDATE_AVAILABLE = "VERSION_UPDATE_AVAILABLE"
    SITE_RELIABILITY = "SITE_RELIABILITY"
    CROSS_SEED_BATCH_RESULT = "CROSS_SEED_BATCH_RESULT"


# 默认订阅集合必须与真正有生产者的产品事件一致，否则 UI 上的勾选
# 永远不会产生通知（历史缺陷：7 种事件里只有 2 种真的发送过）。
PRODUCT_NOTIFICATION_EVENT_TYPES: tuple[NotificationEventType, ...] = (
    NotificationEventType.AUTH_LOGIN_SUCCESS,
    NotificationEventType.AUTH_PASSWORD_CHANGED,
    NotificationEventType.TASK_EXECUTION_RESULT,
    NotificationEventType.DOWNLOADER_CREATED,
    NotificationEventType.SITE_CREATED,
    NotificationEventType.VERSION_UPDATE_AVAILABLE,
    NotificationEventType.SITE_RELIABILITY,
    NotificationEventType.CROSS_SEED_BATCH_RESULT,
)

DEFAULT_NOTIFICATION_AGGREGATION_SECONDS = 300


class NotificationSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class NotificationDeliveryState(StrEnum):
    PENDING = "PENDING"
    RETRY = "RETRY"
    DELIVERED = "DELIVERED"
    DEAD = "DEAD"


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    title: str
    body: str
    severity: NotificationSeverity
    event_key: str
    link: str | None = None
    repeat_count: int = 1

    def __post_init__(self) -> None:
        if not self.title or len(self.title) > 64:
            raise ValueError("通知标题长度无效")
        if not self.body or len(self.body) > 2048:
            raise ValueError("通知正文长度无效")
        if not self.event_key or len(self.event_key) > 128:
            raise ValueError("通知事件键长度无效")
        if self.link is not None and len(self.link) > 1024:
            raise ValueError("通知链接长度无效")
        if self.repeat_count < 1:
            raise ValueError("通知重复次数必须大于 0")


@dataclass(frozen=True, slots=True)
class TelegramCredential:
    bot_token: str
    chat_id: str


@dataclass(frozen=True, slots=True)
class ServerChanCredential:
    send_key: str


NotificationCredential = TelegramCredential | ServerChanCredential


@dataclass(frozen=True, slots=True)
class NotificationTestResult:
    ok: bool
    provider: NotificationChannelKind


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    provider: NotificationChannelKind


class NotificationDeliveryError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class NotificationProvider(Protocol):
    async def test_connection(self) -> NotificationTestResult: ...

    async def send(self, message: NotificationMessage) -> DeliveryResult: ...


_TERMINAL_MESSAGES: dict[str, tuple[str, NotificationSeverity]] = {
    "DONE": ("辅种任务已完成", NotificationSeverity.INFO),
    "FAILED": ("辅种任务失败", NotificationSeverity.ERROR),
    "CANCELLED": ("辅种任务已取消", NotificationSeverity.INFO),
}

_UNPACK_TERMINAL_MESSAGES: dict[str, tuple[str, NotificationSeverity]] = {
    "COMPLETED": ("数据拆包任务已完成", NotificationSeverity.INFO),
    "COMPLETED_WITH_ERRORS": ("数据拆包任务完成但存在异常", NotificationSeverity.WARNING),
}


_PRODUCT_EVENT_TEMPLATES: dict[NotificationEventType, tuple[str, NotificationSeverity, str]] = {
    NotificationEventType.AUTH_LOGIN_SUCCESS: (
        "管理员登录成功",
        NotificationSeverity.INFO,
        "管理员账号 {subject} 登录成功。",
    ),
    NotificationEventType.AUTH_PASSWORD_CHANGED: (
        "管理员密码已修改",
        NotificationSeverity.WARNING,
        "管理员账号 {subject} 的登录密码已修改；如非本人操作请立即检查。",
    ),
    NotificationEventType.DOWNLOADER_CREATED: (
        "已添加下载器",
        NotificationSeverity.INFO,
        "新增下载器 {subject}。",
    ),
    NotificationEventType.SITE_CREATED: (
        "已添加站点",
        NotificationSeverity.INFO,
        "新增站点 {subject}。",
    ),
    NotificationEventType.VERSION_UPDATE_AVAILABLE: (
        "发现新版本",
        NotificationSeverity.INFO,
        "当前版本 {subject}，检测到可用更新。",
    ),
    NotificationEventType.CROSS_SEED_BATCH_RESULT: (
        "跨站辅种批次结束",
        NotificationSeverity.INFO,
        "任务「{subject}」的辅种批次已结束，请到任务中心查看结果。",
    ),
}


def notification_message_for_product_event(
    *,
    event_type: NotificationEventType,
    subject_id: str,
    detail: str | None = None,
) -> NotificationMessage | None:
    template = _PRODUCT_EVENT_TEMPLATES.get(event_type)
    if template is None:
        return None
    title, severity, body_template = template
    safe_subject = subject_id[:128]
    return NotificationMessage(
        title=title,
        body=body_template.format(subject=safe_subject)[:2048],
        severity=severity,
        event_key=event_type.value,
        link=detail,
    )


def notification_message_for_site_reliability_event(
    *,
    site_id: str,
    event_type: str,
    error_code: str | None,
) -> NotificationMessage | None:
    if event_type == "CIRCUIT_OPENED":
        safe_code = (
            error_code
            if error_code
            and len(error_code) <= 64
            and error_code.isascii()
            and error_code == error_code.upper()
            and error_code.replace("_", "").isalnum()
            else "SITE_RELIABILITY_FAILURE"
        )
        return NotificationMessage(
            title="站点自动化已熔断",
            body=f"站点配置 {site_id} 因连续异常进入熔断保护；错误码：{safe_code}。",
            severity=NotificationSeverity.WARNING,
            event_key="SITE_CIRCUIT_OPENED",
        )
    if event_type == "CIRCUIT_RECOVERED":
        return NotificationMessage(
            title="站点自动化已恢复",
            body=f"站点配置 {site_id} 已通过半开探测并恢复正常调用。",
            severity=NotificationSeverity.INFO,
            event_key="SITE_CIRCUIT_RECOVERED",
        )
    return None


def notification_message_for_task_event(
    *,
    task_id: str,
    event_type: str,
    to_status: str,
    link: str | None,
) -> NotificationMessage | None:
    terminal = _TERMINAL_MESSAGES.get(to_status)
    if terminal is not None:
        title, severity = terminal
        return NotificationMessage(
            title=title,
            body=f"任务 {task_id} 状态已变为 {to_status}。",
            severity=severity,
            event_key=f"TASK_{to_status}",
            link=link,
        )

    if event_type.endswith("_RECONCILE_REQUIRED"):
        return NotificationMessage(
            title="任务需要人工对账",
            body=f"任务 {task_id} 出现需要人工重新证明的操作结果。",
            severity=NotificationSeverity.WARNING,
            event_key="OPERATION_RECONCILE_REQUIRED",
            link=link,
        )
    if event_type.endswith("_ROLLBACK_BLOCKED"):
        return NotificationMessage(
            title="任务回滚被阻断",
            body=f"任务 {task_id} 的资源回滚被安全门阻断，需要人工检查。",
            severity=NotificationSeverity.ERROR,
            event_key="OPERATION_ROLLBACK_BLOCKED",
            link=link,
        )
    return None


def notification_message_for_unpack_execution_result(
    *,
    execution_id: str,
    status: str,
    link: str | None = None,
) -> NotificationMessage | None:
    terminal = _UNPACK_TERMINAL_MESSAGES.get(status)
    if terminal is None:
        return None
    title, severity = terminal
    status_label = "已完成" if status == "COMPLETED" else "已完成，但存在异常"
    return NotificationMessage(
        title=title,
        body=f"数据拆包执行 {execution_id} {status_label}。",
        severity=severity,
        event_key=f"UNPACK_{status}",
        link=link,
    )

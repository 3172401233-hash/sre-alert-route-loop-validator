"""通知出口抽象。

本项目是纯计算的路由模拟器：默认 :class:`RecordingNotifier` 只把通知
记录在内存里，**不会** 调用邮件、IM、webhook 等任何真实通道。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Protocol


@dataclass(frozen=True)
class Notification:
    """一次去重后的实际通知。"""

    alert_id: str
    receiver: str
    due_at: float
    node_ids: List[str]
    paths: List[str] = field(default_factory=list)


class Notifier(Protocol):
    """通知出口协议；如需接真实通道，请在业务系统里自行实现。"""

    def send(self, notification: Notification) -> None:
        ...


class RecordingNotifier:
    """默认通知出口：仅记录，不产生任何外部副作用。"""

    def __init__(self) -> None:
        self.sent = []  # type: List[Notification]

    def send(self, notification: Notification) -> None:
        self.sent.append(notification)

    def receivers(self) -> List[str]:
        return [item.receiver for item in self.sent]

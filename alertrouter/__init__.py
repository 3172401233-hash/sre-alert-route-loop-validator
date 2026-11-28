"""告警路由状态机与循环验证器（纯计算，不发送任何真实通知）。"""

from .engine import RoutingEngine, RoutingResult, RoutingContext
from .model import (
    Alert,
    EscalationRule,
    Matcher,
    Route,
    RouteSet,
    Silence,
)
from .notifier import Notifier, RecordingNotifier
from .validator import CycleValidator, Cycle, StopNode, SilenceOverlap

__all__ = [
    "Alert",
    "Cycle",
    "CycleValidator",
    "EscalationRule",
    "Matcher",
    "Notifier",
    "RecordingNotifier",
    "Route",
    "RouteSet",
    "RoutingContext",
    "RoutingEngine",
    "RoutingResult",
    "Silence",
    "SilenceOverlap",
    "StopNode",
]

__version__ = "1.0.0"

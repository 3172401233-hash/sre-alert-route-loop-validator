"""路由状态机：计算每次告警的实际通知集合。

状态机分两个阶段：

1. **路由遍历**：按 Alertmanager 语义深度优先遍历路由树，命中且
   ``continue=false`` 的节点会截断后续兄弟节点（父路由截断）；
   ``continue=true`` 的节点继续 fan-out，可能形成重复/循环。
2. **升级递归**：命中节点上的升级规则在等待 ``wait_seconds`` 后把
   目标节点重新送入状态机；升级链与 continue 边统一用访问集合守卫，
   任何重复进入同一节点的路径都会被记录为循环而不是无限执行。

静默规则只抑制通知下发，不抑制遍历，所以“静默只作用于一个分支”时，
另一个分支上的循环依然会被检测出来。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .model import Alert, Route, RouteSet, Silence
from .notifier import Notifier, Notification, RecordingNotifier


@dataclass(frozen=True)
class Dispatch:
    """状态机对某个节点的一次投递（含被静默的投递）。"""

    node_id: str
    receiver: Optional[str]
    path: str
    due_at: float
    via: str
    silenced: bool
    silence_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class DuplicateReport:
    """同一 receiver 被多个节点/路径重复通知的证据。"""

    receiver: str
    node_ids: Tuple[str, ...]
    paths: Tuple[str, ...]
    count: int


@dataclass
class RoutingContext:
    """单次告警求值过程中的可变状态。"""

    alert: Alert
    route_set: RouteSet
    dispatches: List[Dispatch] = field(default_factory=list)
    visit_count: Dict[str, int] = field(default_factory=dict)
    matched_nodes: List[str] = field(default_factory=list)
    cycles: List[List[str]] = field(default_factory=list)

    def enter(
        self, node_id: str, path: Tuple[str, ...]
    ) -> Tuple[bool, int]:
        """返回 (是否构成循环重入, 该节点累计进入次数)。

        只有当前调用路径上已经出现过同一节点才算循环；菱形汇聚等
        DAG 场景下同一节点经不同路径重复到达是合法的重复通知。
        """
        node_only = tuple(
            hop[len("escalate:"):] if hop.startswith("escalate:") else hop
            for hop in path
        )
        is_reentry = node_id in node_only[:-1]
        count = self.visit_count.get(node_id, 0) + 1
        self.visit_count[node_id] = count
        return is_reentry, count


@dataclass
class RoutingResult:
    """一次告警的完整计算结果。"""

    alert_id: str
    matched_nodes: List[str]
    dispatches: List[Dispatch]
    notifications: List[Any]
    duplicates: List[DuplicateReport]
    silenced_dispatches: List[Dispatch]
    cycles: List[List[str]]
    stop_nodes: List[str]

    @property
    def receivers(self) -> List[str]:
        return [item.receiver for item in self.notifications]


@dataclass(frozen=True)
class _WorkItem:
    node_id: str
    path: Tuple[str, ...]
    due_at: float
    via: str
    chain: Tuple[str, ...]


class RoutingEngine:
    """路由状态机。构造时传入路由树与静默规则，可重复求值多条告警。"""

    def __init__(
        self,
        route_set: RouteSet,
        notifier: Optional[Notifier] = None,
    ) -> None:
        self.route_set = route_set
        self.notifier = notifier or RecordingNotifier()

    def route_all(self, alerts: Sequence[Alert]) -> List[RoutingResult]:
        return [self.route(alert) for alert in alerts]

    def route(self, alert: Alert) -> RoutingResult:
        context = RoutingContext(alert=alert, route_set=self.route_set)
        root = self.route_set.root
        work_items = [
            _WorkItem(
                node_id=root.node_id,
                path=(root.node_id,),
                due_at=alert.starts_at,
                via="route",
                chain=(),
            )
        ]

        while work_items:
            item = work_items.pop(0)
            self._process_item(item, alert, context, work_items)

        notifications, duplicates = self._materialize(context)
        stop_nodes = self._compute_stop_nodes(alert, context)
        return RoutingResult(
            alert_id=alert.alert_id,
            matched_nodes=list(context.matched_nodes),
            dispatches=list(context.dispatches),
            notifications=notifications,
            duplicates=duplicates,
            silenced_dispatches=[
                dispatch for dispatch in context.dispatches if dispatch.silenced
            ],
            cycles=self._normalize_cycles(context.cycles),
            stop_nodes=stop_nodes,
        )

    def _process_item(
        self,
        item: _WorkItem,
        alert: Alert,
        context: RoutingContext,
        work_items: List[_WorkItem],
    ) -> None:
        node = self.route_set.get(item.node_id)
        if item.via == "route":
            if not node.matches(alert.labels):
                return
            is_reentry, _ = context.enter(node.node_id, item.path)
            if is_reentry:
                context.cycles.append(list(item.path))
                return
            context.matched_nodes.append(node.node_id)
        else:
            is_reentry, _ = context.enter(node.node_id, item.path)
            if is_reentry:
                context.cycles.append(list(item.path))
                return

        matching_children = [
            child for child in node.children if child.matches(alert.labels)
        ]
        # 父路由截断：只要存在命中的子节点，父节点自身不再下发通知
        #（Alertmanager 语义：子路由接管该告警）。
        if not (item.via == "route" and matching_children):
            self._dispatch(node, item, alert, context)
        for rule in node.escalations:
            chain = item.chain + (node.node_id,)
            target_path = item.path + ("escalate:%s" % rule.target_id,)
            work_items.append(
                _WorkItem(
                    node_id=rule.target_id,
                    path=target_path,
                    due_at=item.due_at + rule.wait_seconds,
                    via="escalation",
                    chain=chain,
                )
            )

        self._enqueue_children(node, item, alert, context, work_items)

    def _enqueue_children(
        self,
        node: Route,
        item: _WorkItem,
        alert: Alert,
        context: RoutingContext,
        work_items: List[_WorkItem],
    ) -> None:
        for child in node.children:
            if not child.matches(alert.labels):
                continue
            child_path = item.path + (child.node_id,)
            work_items.append(
                _WorkItem(
                    node_id=child.node_id,
                    path=child_path,
                    due_at=item.due_at,
                    via="route",
                    chain=item.chain,
                )
            )
            if not child.continue_:
                # Alertmanager 语义：第一个命中且 continue=false 的子节点
                # 截断后续兄弟（父路由截断）。
                break

    def _dispatch(
        self,
        node: Route,
        item: _WorkItem,
        alert: Alert,
        context: RoutingContext,
    ) -> None:
        receiver = node.effective_receiver()
        if receiver is None:
            return
        due_at = item.due_at
        if item.via == "route":
            due_at = item.due_at + node.effective_group_wait()
        active_silences = self._active_silences(node.node_id, alert)
        dispatch = Dispatch(
            node_id=node.node_id,
            receiver=receiver,
            path="->".join(item.path),
            due_at=due_at,
            via=item.via,
            silenced=bool(active_silences),
            silence_ids=tuple(silence.silence_id for silence in active_silences),
        )
        context.dispatches.append(dispatch)

    def _active_silences(self, node_id: str, alert: Alert) -> List[Silence]:
        active = []  # type: List[Silence]
        for silence in self.route_set.silences:
            if silence.matches(alert.labels) and silence.covers(node_id):
                active.append(silence)
        return active

    def _materialize(
        self, context: RoutingContext
    ) -> Tuple[List[Any], List[DuplicateReport]]:
        deliverable = [
            dispatch
            for dispatch in context.dispatches
            if not dispatch.silenced and dispatch.receiver
        ]
        grouped = {}  # type: Dict[str, List[Dispatch]]
        for dispatch in deliverable:
            grouped.setdefault(dispatch.receiver, []).append(dispatch)

        notifications = []
        duplicates = []
        for receiver in sorted(grouped):
            dispatches = sorted(grouped[receiver], key=lambda item: item.due_at)
            first = dispatches[0]
            record = Notification(
                alert_id=context.alert.alert_id,
                receiver=receiver,
                due_at=first.due_at,
                node_ids=[item.node_id for item in dispatches],
                paths=[item.path for item in dispatches],
            )
            self.notifier.send(record)
            notifications.append(record)
            if len(dispatches) > 1:
                duplicates.append(
                    DuplicateReport(
                        receiver=receiver,
                        node_ids=tuple(item.node_id for item in dispatches),
                        paths=tuple(item.path for item in dispatches),
                        count=len(dispatches),
                    )
                )
        return notifications, duplicates

    def _compute_stop_nodes(
        self, alert: Alert, context: RoutingContext
    ) -> List[str]:
        blocked = set()  # type: set
        for cycle in context.cycles:
            reentry = self._reentry_node(cycle)
            if reentry:
                blocked.add(reentry)

        # 静默终止节点：自身被静默，且所有升级出口也都被阻塞或静默，
        # 该节点不会再产生任何实际通知，应作为停止节点。
        changed = True
        silenced_ids = {
            dispatch.node_id for dispatch in context.dispatches if dispatch.silenced
        }
        while changed:
            changed = False
            for node_id in list(silenced_ids):
                if node_id in blocked:
                    continue
                node = self.route_set.get(node_id)
                targets = [rule.target_id for rule in node.escalations]
                if not targets:
                    blocked.add(node_id)
                    changed = True
                    continue
                if all(
                    target in blocked or target in silenced_ids
                    for target in targets
                ):
                    blocked.add(node_id)
                    changed = True
        return sorted(blocked)

    @staticmethod
    def _reentry_node(cycle_path: Sequence[str]) -> Optional[str]:
        for hop in reversed(cycle_path):
            if hop.startswith("escalate:"):
                return hop[len("escalate:"):]
        seen = set()  # type: set
        for hop in cycle_path:
            if hop.startswith("escalate:"):
                node_id = hop[len("escalate:"):]
            else:
                node_id = hop
            if node_id in seen:
                return node_id
            seen.add(node_id)
        return cycle_path[-1] if cycle_path else None

    @staticmethod
    def _normalize_cycles(cycles: List[List[str]]) -> List[List[str]]:
        unique = {}  # type: Dict[Tuple[str, ...], List[str]]
        for cycle in cycles:
            key = tuple(cycle)
            unique[key] = cycle
        return [unique[key] for key in sorted(unique)]

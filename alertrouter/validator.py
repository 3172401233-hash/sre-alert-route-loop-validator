"""循环验证器：在路由图上静态/按告警识别循环与停止节点。

图由三类有向边构成：

- ``child``：树边（父 -> 命中的子）；
- ``continue``：命中且 ``continue=true`` 的节点指向其后续命中兄弟，
  这是“多个 continue 规则互相触发、团队之间循环”的来源；
- ``escalate``：升级规则边，目标节点重新进入状态机，可多级递归。

验证器先按告警标签裁剪出“有效可达子图”，再在该子图上做三色 DFS，
避免把根本不会命中的分支误报成循环。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .model import Alert, Route, RouteSet, Silence


@dataclass(frozen=True)
class Cycle:
    """一条循环链。``nodes`` 为节点序列，``edges`` 标注每条边的类型。"""

    nodes: Tuple[str, ...]
    edges: Tuple[str, ...]

    def describe(self) -> str:
        parts = [self.nodes[0]]
        for index, edge in enumerate(self.edges):
            parts.append(" --%s--> %s" % (edge, self.nodes[index + 1]))
        return "".join(parts)


@dataclass(frozen=True)
class StopNode:
    """应停止节点及其原因。"""

    node_id: str
    reason: str


@dataclass(frozen=True)
class SilenceOverlap:
    """同一节点被多条生效静默同时覆盖的证据。"""

    node_id: str
    silence_ids: Tuple[str, ...]


@dataclass
class ValidationReport:
    cycles: List[Cycle] = field(default_factory=list)
    stop_nodes: List[StopNode] = field(default_factory=list)
    silence_overlaps: List[SilenceOverlap] = field(default_factory=list)
    duplicate_receivers: Dict[str, Tuple[str, ...]] = field(default_factory=dict)

    @property
    def has_cycle(self) -> bool:
        return bool(self.cycles)


class CycleValidator:
    """对 :class:`RouteSet` 做静态/按告警的循环与范围校验。"""

    def __init__(self, route_set: RouteSet) -> None:
        self.route_set = route_set

    def validate(self, alert: Optional[Alert] = None) -> ValidationReport:
        report = ValidationReport()
        graph = self.build_graph(alert.labels if alert else None)
        report.cycles = self.find_cycles(graph)
        report.stop_nodes = self.compute_stop_nodes(alert, report.cycles)
        if alert is not None:
            report.silence_overlaps = self.find_silence_overlaps(alert)
        report.duplicate_receivers = self.find_duplicate_receivers()
        return report

    def build_graph(
        self, labels: Optional[Dict[str, str]] = None
    ) -> Dict[str, List[Tuple[str, str]]]:
        """构造有效边图：``node_id -> [(target_id, edge_type), ...]``。"""
        graph = {
            node.node_id: [] for node in self.route_set.all_nodes()
        }  # type: Dict[str, List[Tuple[str, str]]]

        def matching(node: Route) -> bool:
            return labels is None or node.matches(labels)

        for node in self.route_set.all_nodes():
            if not matching(node):
                continue
            matching_children = [
                child for child in node.children if matching(child)
            ]
            for index, child in enumerate(matching_children):
                graph[node.node_id].append((child.node_id, "child"))
                if child.continue_ and index + 1 < len(matching_children):
                    graph[child.node_id].append(
                        (matching_children[index + 1].node_id, "continue")
                    )
                if not child.continue_:
                    # continue=false 的子节点截断后续兄弟。
                    break
            for rule in node.escalations:
                target = self.route_set.get(rule.target_id)
                if matching(target):
                    graph[node.node_id].append((rule.target_id, "escalate"))
        return graph

    def find_cycles(
        self, graph: Dict[str, List[Tuple[str, str]]]
    ) -> List[Cycle]:
        """三色 DFS：white=0, gray=1, black=2，回溯栈记录边类型。"""
        colors = {node_id: 0 for node_id in graph}
        stack_nodes = []  # type: List[str]
        stack_edges = []  # type: List[str]
        found = {}  # type: Dict[Tuple[str, ...], Cycle]

        def visit(node_id: str) -> None:
            colors[node_id] = 1
            stack_nodes.append(node_id)
            for target, edge_type in graph.get(node_id, []):
                if colors[target] == 0:
                    stack_edges.append(edge_type)
                    visit(target)
                    stack_edges.pop()
                elif colors[target] == 1 and target in stack_nodes:
                    start = stack_nodes.index(target)
                    nodes = tuple(stack_nodes[start:] + [target])
                    edges = tuple(stack_edges[start:])
                    found[nodes] = Cycle(nodes=nodes, edges=edges)
            stack_nodes.pop()
            colors[node_id] = 2

        for node_id in sorted(graph):
            if colors[node_id] == 0:
                visit(node_id)
        return [found[key] for key in sorted(found)]

    def compute_stop_nodes(
        self, alert: Optional[Alert], cycles: Sequence[Cycle]
    ) -> List[StopNode]:
        stops = {}  # type: Dict[str, StopNode]
        for cycle in cycles:
            entry = cycle.nodes[0]
            stops[entry] = StopNode(
                node_id=entry,
                reason="循环重入节点，继续投递会在 %s 上无限触发"
                % cycle.describe(),
            )

        if alert is None:
            return [stops[key] for key in sorted(stops)]

        silenced = set()  # type: set
        for node in self.route_set.all_nodes():
            if self._silences_for(node.node_id, alert):
                silenced.add(node.node_id)

        changed = True
        graph = self.build_graph(alert.labels)
        while changed:
            changed = False
            for node_id in list(silenced):
                if node_id in stops:
                    continue
                outgoing = [
                    target
                    for target, edge_type in graph.get(node_id, [])
                    if edge_type == "escalate"
                ]
                if not outgoing or all(target in stops for target in outgoing):
                    stops[node_id] = StopNode(
                        node_id=node_id,
                        reason="该节点被静默且升级出口均已停止，不再产生实际通知",
                    )
                    changed = True
        return [stops[key] for key in sorted(stops)]

    def find_silence_overlaps(self, alert: Alert) -> List[SilenceOverlap]:
        overlaps = []  # type: List[SilenceOverlap]
        for node in self.route_set.all_nodes():
            active = self._silences_for(node.node_id, alert)
            if len(active) > 1:
                overlaps.append(
                    SilenceOverlap(
                        node_id=node.node_id,
                        silence_ids=tuple(
                            silence.silence_id for silence in active
                        ),
                    )
                )
        return overlaps

    def find_duplicate_receivers(self) -> Dict[str, Tuple[str, ...]]:
        """静态预检：同一 receiver 被配置在多个节点上（重复通知风险）。"""
        receivers = {}  # type: Dict[str, List[str]]
        for node in self.route_set.all_nodes():
            receiver = node.receiver
            if receiver:
                receivers.setdefault(receiver, []).append(node.node_id)
        return {
            receiver: tuple(sorted(node_ids))
            for receiver, node_ids in sorted(receivers.items())
            if len(node_ids) > 1
        }

    def _silences_for(self, node_id: str, alert: Alert) -> List[Silence]:
        active = []  # type: List[Silence]
        for silence in self.route_set.silences:
            if silence.matches(alert.labels) and silence.covers(node_id):
                active.append(silence)
        return active

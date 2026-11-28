"""路由树、匹配器、静默与升级规则的数据模型。

兼容 Python 3.8.2：仅使用 dataclasses、typing 与标准库。
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


_EQUAL = "="
_NOT_EQUAL = "!="
_MATCH = "=~"
_NOT_MATCH = "!~"
_OPERATORS = (_NOT_MATCH, _NOT_EQUAL, _MATCH, _EQUAL)


class RouteConfigError(ValueError):
    """路由树/规则配置不合法时抛出。"""


@dataclass(frozen=True)
class Matcher:
    """标签匹配器，语义对齐 Alertmanager 四种操作符。

    - ``label = value`` / ``label != value``：精确相等/不等。
    - ``label =~ regex`` / ``label !~ regex``：完全锚定正则匹配/不匹配。

    缺失的标签按空字符串处理，因此 ``=~`` 也能区分“标签不存在”。
    """

    label: str
    op: str
    value: str
    _regex: Optional[re.Pattern] = field(
        default=None, repr=False, compare=False, init=False
    )

    def __post_init__(self) -> None:
        if self.op not in _OPERATORS:
            raise RouteConfigError("不支持的匹配操作符: %s" % self.op)
        if not self.label:
            raise RouteConfigError("匹配器的 label 不能为空")
        pattern = None
        if self.op in (_MATCH, _NOT_MATCH):
            try:
                pattern = re.compile("^(?:" + self.value + ")$")
            except re.error as exc:
                raise RouteConfigError(
                    "标签 %s 的正则非法 %r: %s" % (self.label, self.value, exc)
                )
        object.__setattr__(self, "_regex", pattern)

    @classmethod
    def parse(cls, text: str) -> "Matcher":
        """解析形如 ``severity=\"critical\"``、``team=~\"on-.*\"`` 的字符串。"""
        text = text.strip()
        op_index = -1
        op = ""
        for candidate in _OPERATORS:
            index = text.find(candidate)
            if index > 0 and (op_index == -1 or index < op_index):
                op_index = index
                op = candidate
        if op_index <= 0:
            raise RouteConfigError("无法解析匹配器: %r" % text)
        label = text[:op_index].strip()
        raw_value = text[op_index + len(op):].strip()
        if len(raw_value) >= 2 and raw_value[0] in ("'", '"'):
            quote = raw_value[0]
            if raw_value[-1] != quote:
                raise RouteConfigError("匹配器的值引号未闭合: %r" % text)
            value = raw_value[1:-1]
        else:
            value = raw_value
        return cls(label=label, op=op, value=value)

    def matches(self, labels: Dict[str, str]) -> bool:
        actual = labels.get(self.label, "")
        if self.op == _EQUAL:
            return actual == self.value
        if self.op == _NOT_EQUAL:
            return actual != self.value
        matched = self._regex.match(actual) is not None  # type: ignore[union-attr]
        if self.op == _MATCH:
            return matched
        return not matched

    def __str__(self) -> str:
        return '%s%s"%s"' % (self.label, self.op, self.value)


@dataclass
class Route:
    """路由树节点。

    - ``continue_`` 为真时，命中后继续评估后续兄弟节点（continue 规则）。
    - ``receiver`` 为空时继承最近的父级 receiver（父路由通知/截断语义）。
    - ``group_wait`` 为空时继承父级，根节点缺省 0 秒。
    - ``escalations`` 为命中该节点后的升级规则，按顺序递归触发。
    """

    node_id: str
    matchers: List[Matcher] = field(default_factory=list)
    receiver: Optional[str] = None
    continue_: bool = False
    group_wait: float = 0.0
    children: List["Route"] = field(default_factory=list)
    escalations: List["EscalationRule"] = field(default_factory=list)
    parent: Optional["Route"] = field(default=None, repr=False, compare=False)

    def matches(self, labels: Dict[str, str]) -> bool:
        return all(matcher.matches(labels) for matcher in self.matchers)

    def effective_receiver(self) -> Optional[str]:
        node = self
        while node is not None:
            if node.receiver:
                return node.receiver
            node = node.parent
        return None

    def effective_group_wait(self) -> float:
        node = self
        while node is not None:
            if node.group_wait > 0:
                return node.group_wait
            node = node.parent
        return 0.0


@dataclass(frozen=True)
class EscalationRule:
    """升级规则：等待 ``wait_seconds`` 后把告警投递给 ``target_id`` 节点。

    目标节点会以新的入口重新进入状态机，因此升级可多级递归，
    也可能与 continue 边共同构成循环。
    """

    target_id: str
    wait_seconds: float = 0.0
    receiver: Optional[str] = None


@dataclass(frozen=True)
class Silence:
    """静默规则。

    - ``scope_ids`` 为空表示全局静默（作用于所有节点）。
    - 非空时只静默指定节点及其整棵子树（静默范围）。
    - 匹配器全部命中时该静默生效；静默只抑制通知，不改变路由遍历，
      因此被静默分支上的循环依然会被验证器识别。
    """

    silence_id: str
    matchers: List[Matcher] = field(default_factory=list)
    scope_ids: Tuple[str, ...] = ()

    def matches(self, labels: Dict[str, str]) -> bool:
        return all(matcher.matches(labels) for matcher in self.matchers)

    def covers(self, node_id: str) -> bool:
        if not self.scope_ids:
            return True
        return node_id in self.scope_ids


@dataclass(frozen=True)
class Alert:
    """一次告警事件，``labels`` 参与匹配，``starts_at`` 为相对时间基准（秒）。"""

    alert_id: str
    labels: Dict[str, str]
    starts_at: float = 0.0


@dataclass
class RouteSet:
    """一棵路由树加上静默规则的完整配置，并提供字典加载入口。"""

    root: Route
    silences: List[Silence] = field(default_factory=list)
    _by_id: Dict[str, Route] = field(default_factory=dict, repr=False, init=False)

    def __post_init__(self) -> None:
        self._index_tree(self.root, parent=None)
        self._validate_references()

    def get(self, node_id: str) -> Route:
        if node_id not in self._by_id:
            raise RouteConfigError("路由节点不存在: %s" % node_id)
        return self._by_id[node_id]

    def all_nodes(self) -> List[Route]:
        return list(self._by_id.values())

    def subtree_ids(self, node_id: str) -> List[str]:
        node = self.get(node_id)
        result = []  # type: List[str]
        stack = [node]
        while stack:
            current = stack.pop()
            result.append(current.node_id)
            stack.extend(current.children)
        return result

    def _index_tree(self, node: Route, parent: Optional[Route]) -> None:
        if not node.node_id:
            raise RouteConfigError("路由节点 id 不能为空")
        if node.node_id in self._by_id:
            raise RouteConfigError("路由节点 id 重复: %s" % node.node_id)
        node.parent = parent
        self._by_id[node.node_id] = node
        for child in node.children:
            self._index_tree(child, node)

    def _validate_references(self) -> None:
        for node in self._by_id.values():
            for rule in node.escalations:
                if rule.wait_seconds < 0:
                    raise RouteConfigError(
                        "节点 %s 的升级等待时间不能为负" % node.node_id
                    )
                if rule.target_id not in self._by_id:
                    raise RouteConfigError(
                        "节点 %s 升级到不存在的节点 %s"
                        % (node.node_id, rule.target_id)
                    )
        for silence in self.silences:
            for scope_id in silence.scope_ids:
                if scope_id not in self._by_id:
                    raise RouteConfigError(
                        "静默 %s 引用了不存在的节点 %s"
                        % (silence.silence_id, scope_id)
                    )

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "RouteSet":
        silences = [
            _silence_from_dict(item)
            for item in payload.get("silences", [])
        ]
        root = _route_from_dict(payload["root"])
        return cls(root=root, silences=silences)


def _matchers_from_dict(raw: Any) -> List[Matcher]:
    if raw is None:
        return []
    matchers = []  # type: List[Matcher]
    for item in raw:
        if isinstance(item, str):
            matchers.append(Matcher.parse(item))
        elif isinstance(item, dict):
            op = item.get("op", "=")
            matchers.append(
                Matcher(
                    label=item["label"],
                    op=op,
                    value=str(item.get("value", "")),
                )
            )
        else:
            raise RouteConfigError("无法识别的匹配器配置: %r" % item)
    return matchers


def _route_from_dict(raw: Dict[str, Any]) -> Route:
    children = [_route_from_dict(child) for child in raw.get("children", [])]
    escalations = [
        EscalationRule(
            target_id=item["target_id"],
            wait_seconds=float(item.get("wait_seconds", 0.0)),
            receiver=item.get("receiver"),
        )
        for item in raw.get("escalations", [])
    ]
    return Route(
        node_id=raw["id"],
        matchers=_matchers_from_dict(raw.get("matchers")),
        receiver=raw.get("receiver"),
        continue_=bool(raw.get("continue", False)),
        group_wait=float(raw.get("group_wait", 0.0)),
        children=children,
        escalations=escalations,
    )


def _silence_from_dict(raw: Dict[str, Any]) -> Silence:
    scope = raw.get("scope_ids") or raw.get("scope") or ()
    if isinstance(scope, str):
        scope = (scope,)
    return Silence(
        silence_id=raw["id"],
        matchers=_matchers_from_dict(raw.get("matchers")),
        scope_ids=tuple(scope),
    )


def labels_for_compare(labels: Sequence[Tuple[str, str]]) -> Dict[str, str]:
    """测试辅助：把元组列表转成标签字典。"""
    return dict(labels)

"""测试夹具：构造可复用的路由树与规则。"""

from alertrouter.model import (
    Alert,
    EscalationRule,
    Matcher,
    Route,
    RouteSet,
    Silence,
)


def m(label, op, value):
    return Matcher(label=label, op=op, value=value)


def build_loop_route_set():
    """root -> (sre, db) 两个 continue 兄弟，互相升级形成团队循环。"""
    sre = Route(
        node_id="sre",
        matchers=[m("team", "=~", "sre|all")],
        receiver="sre-oncall",
        continue_=True,
        group_wait=30,
        escalations=[EscalationRule(target_id="dba", wait_seconds=60)],
    )
    dba = Route(
        node_id="dba",
        matchers=[m("team", "=~", "dba|all")],
        receiver="dba-oncall",
        continue_=True,
        group_wait=15,
        escalations=[EscalationRule(target_id="sre", wait_seconds=90)],
    )
    root = Route(
        node_id="root",
        receiver="platform-default",
        group_wait=10,
        children=[sre, dba],
    )
    return RouteSet(root=root)


def build_truncation_route_set():
    """用于验证 continue=false 的父路由截断与 receiver 继承。"""
    first = Route(
        node_id="first",
        matchers=[m("severity", "=", "critical")],
        receiver="team-a",
        continue_=False,
    )
    second = Route(
        node_id="second",
        matchers=[m("severity", "=~", "critical|warning")],
        receiver="team-b",
        continue_=True,
    )
    third = Route(
        node_id="third",
        matchers=[m("severity", "=", "warning")],
        receiver="team-c",
    )
    duplicate = Route(
        node_id="dup",
        matchers=[m("dup", "=", "true")],
        receiver="team-a",
    )
    root = Route(
        node_id="root",
        receiver="platform-default",
        children=[first, second, third, duplicate],
    )
    return RouteSet(root=root)


def build_silence_route_set():
    """全局静默 + 仅作用于 dba 子树的静默，验证静默范围与重叠。"""
    route_set = build_loop_route_set()
    global_silence = Silence(
        silence_id="global-maintenance",
        matchers=[m("env", "=", "prod"), m("maintenance", "=", "true")],
    )
    dba_silence = Silence(
        silence_id="dba-freeze",
        matchers=[m("env", "=", "prod")],
        scope_ids=("dba",),
    )
    route_set.silences.append(global_silence)
    route_set.silences.append(dba_silence)
    return route_set


def build_escalation_route_set():
    """L1 -> L2 -> L3 多级升级，另加菱形汇聚制造重复通知。"""
    l3 = Route(node_id="l3", receiver="director", group_wait=5)
    l2 = Route(
        node_id="l2",
        receiver="manager",
        group_wait=5,
        escalations=[EscalationRule(target_id="l3", wait_seconds=300)],
    )
    l1 = Route(
        node_id="l1",
        matchers=[m("severity", "=", "critical")],
        receiver="oncall",
        group_wait=10,
        escalations=[
            EscalationRule(target_id="l2", wait_seconds=120),
            EscalationRule(target_id="l3", wait_seconds=300),
        ],
    )
    root = Route(node_id="root", children=[l1, l2, l3])
    return RouteSet(root=root)


def alert(alert_id="a1", **labels):
    return Alert(alert_id=alert_id, labels=labels)

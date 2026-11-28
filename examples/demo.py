"""端到端示例：continue 兄弟 + 互相升级 + 分支静默。

运行方式：``python3 examples/demo.py``

本示例**只在内存里计算**通知集合与循环报告，不连接任何真实通知通道。
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alertrouter.engine import RoutingEngine  # noqa: E402
from alertrouter.model import Alert, RouteSet  # noqa: E402
from alertrouter.validator import CycleValidator  # noqa: E402


CONFIG = {
    "root": {
        "id": "root",
        "receiver": "platform-default",
        "group_wait": 10,
        "children": [
            {
                "id": "sre",
                "matchers": ['team=~"sre|all"'],
                "receiver": "sre-oncall",
                "continue": True,
                "group_wait": 30,
                "escalations": [
                    {"target_id": "dba", "wait_seconds": 60}
                ],
            },
            {
                "id": "dba",
                "matchers": ['team=~"dba|all"'],
                "receiver": "dba-oncall",
                "continue": True,
                "group_wait": 15,
                "escalations": [
                    {"target_id": "sre", "wait_seconds": 90}
                ],
            },
        ],
    },
    "silences": [
        {
            "id": "dba-freeze",
            "matchers": ['env="prod"'],
            "scope_ids": ["dba"],
        }
    ],
}


def main() -> None:
    route_set = RouteSet.from_dict(CONFIG)
    engine = RoutingEngine(route_set)
    alert = Alert(
        alert_id="alert-001",
        labels={"team": "all", "env": "prod"},
    )
    result = engine.route(alert)

    print("告警:", alert.alert_id, alert.labels)
    print("\n实际通知集合（已按 receiver 去重）:")
    for notification in result.notifications:
        print(
            "  - receiver=%s due_at=%ss nodes=%s"
            % (
                notification.receiver,
                notification.due_at,
                notification.node_ids,
            )
        )

    print("\n重复通知证据:")
    for duplicate in result.duplicates:
        print(
            "  - receiver=%s 命中 %d 次: %s"
            % (duplicate.receiver, duplicate.count, duplicate.paths)
        )

    print("\n静默投递（不产生实际通知）:")
    for dispatch in result.silenced_dispatches:
        print(
            "  - node=%s silences=%s path=%s"
            % (dispatch.node_id, dispatch.silence_ids, dispatch.path)
        )

    print("\n循环链:")
    for cycle in result.cycles:
        print("  -", "->".join(cycle))

    print("\n应停止节点:", result.stop_nodes)

    report = CycleValidator(route_set).validate(alert)
    print("\n验证器静态结论:")
    for cycle in report.cycles:
        print("  - 循环:", cycle.describe())
    for stop in report.stop_nodes:
        print("  - 停止:", stop.node_id, "|", stop.reason)
    for overlap in report.silence_overlaps:
        print("  - 静默重叠:", overlap)
    print(
        "\n重复 receiver 预检:",
        json.dumps(report.duplicate_receivers, ensure_ascii=False),
    )
    print("\n注意：本程序不会发送任何真实通知。")


if __name__ == "__main__":
    main()

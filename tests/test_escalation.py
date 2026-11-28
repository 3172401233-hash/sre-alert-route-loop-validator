import unittest

from alertrouter.engine import RoutingEngine
from alertrouter.model import (
    EscalationRule,
    Matcher,
    Route,
    RouteSet,
    Silence,
)
from alertrouter.validator import CycleValidator

from .factories import alert, build_escalation_route_set


class EscalationTest(unittest.TestCase):
    def test_multi_level_escalation_notifies_l1_l2_l3(self):
        route_set = build_escalation_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", severity="critical")
        )
        self.assertEqual(
            result.receivers, ["director", "manager", "oncall"]
        )
        by_receiver = {
            notification.receiver: notification
            for notification in result.notifications
        }
        self.assertEqual(by_receiver["oncall"].due_at, 10)
        self.assertEqual(by_receiver["manager"].due_at, 120)
        # l3 有两条到达路径：l1 直达 300s，经 l2 为 120+300=420s，取最短。
        self.assertEqual(by_receiver["director"].due_at, 300)
        director_paths = by_receiver["director"].paths
        self.assertEqual(len(director_paths), 2)

    def test_escalation_chain_paths_are_recorded(self):
        route_set = build_escalation_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", severity="critical")
        )
        manager_dispatch = next(
            dispatch
            for dispatch in result.dispatches
            if dispatch.node_id == "l2"
        )
        self.assertIn("escalate:l2", manager_dispatch.path)
        self.assertEqual(manager_dispatch.via, "escalation")

    def test_recursive_escalation_cycle_is_guarded(self):
        back = EscalationRule(target_id="l1", wait_seconds=30)
        l2 = Route(
            node_id="l2",
            receiver="manager",
            escalations=[back],
        )
        l1 = Route(
            node_id="l1",
            matchers=[Matcher("severity", "=", "critical")],
            receiver="oncall",
            escalations=[EscalationRule(target_id="l2", wait_seconds=60)],
        )
        route_set = RouteSet(
            root=Route(node_id="root", children=[l1, l2])
        )
        result = RoutingEngine(route_set).route(
            alert("a1", severity="critical")
        )
        self.assertEqual(
            set(result.receivers), {"oncall", "manager"}
        )
        self.assertTrue(result.cycles)
        self.assertIn("l1", result.stop_nodes)

        report = CycleValidator(route_set).validate(
            alert("a1", severity="critical")
        )
        self.assertTrue(report.has_cycle)

    def test_escalation_into_silenced_target_emits_no_notification(self):
        l2 = Route(node_id="l2", receiver="manager")
        l1 = Route(
            node_id="l1",
            matchers=[Matcher("severity", "=", "critical")],
            receiver="oncall",
            escalations=[EscalationRule(target_id="l2", wait_seconds=60)],
        )
        silence = Silence(
            silence_id="freeze-l2",
            matchers=[Matcher("env", "=", "prod")],
            scope_ids=("l2",),
        )
        route_set = RouteSet(
            root=Route(node_id="root", children=[l1, l2]),
            silences=[silence],
        )
        result = RoutingEngine(route_set).route(
            alert("a1", severity="critical", env="prod")
        )
        self.assertEqual(result.receivers, ["oncall"])
        self.assertEqual(
            [item.node_id for item in result.silenced_dispatches], ["l2"]
        )

    def test_diamond_escalation_duplicates_receiver_once(self):
        join = Route(node_id="join", receiver="ops")
        left = Route(
            node_id="left",
            receiver="dev",
            escalations=[EscalationRule(target_id="join", wait_seconds=30)],
        )
        right = Route(
            node_id="right",
            receiver="dev",
            escalations=[EscalationRule(target_id="join", wait_seconds=45)],
        )
        start = Route(
            node_id="start",
            matchers=[Matcher("fire", "=", "yes")],
            receiver="dev",
            escalations=[
                EscalationRule(target_id="left", wait_seconds=10),
                EscalationRule(target_id="right", wait_seconds=10),
            ],
        )
        route_set = RouteSet(
            root=Route(
                node_id="root",
                children=[start, left, right, join],
            )
        )
        result = RoutingEngine(route_set).route(alert("a1", fire="yes"))
        ops = [
            notification
            for notification in result.notifications
            if notification.receiver == "ops"
        ]
        self.assertEqual(len(ops), 1, "菱形汇聚只通知一次")
        self.assertEqual(ops[0].node_ids, ["join", "join"])
        duplicate = next(
            item for item in result.duplicates if item.receiver == "ops"
        )
        self.assertEqual(duplicate.count, 2)
        self.assertEqual(duplicate.node_ids, ("join", "join"))


if __name__ == "__main__":
    unittest.main()

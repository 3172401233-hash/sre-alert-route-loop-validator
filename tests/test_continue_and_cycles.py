import unittest

from alertrouter.engine import RoutingEngine
from alertrouter.validator import CycleValidator

from .factories import (
    alert,
    build_loop_route_set,
    build_truncation_route_set,
)


class ContinueAndCycleTest(unittest.TestCase):
    def test_continue_fanout_notifies_both_siblings(self):
        route_set = build_loop_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="prod")
        )
        self.assertEqual(
            set(result.receivers), {"sre-oncall", "dba-oncall"}
        )
        self.assertEqual(result.matched_nodes, ["root", "sre", "dba"])

    def test_mutual_escalation_is_reported_as_cycle_chain(self):
        route_set = build_loop_route_set()
        engine = RoutingEngine(route_set)
        result = engine.route(alert("a1", team="all", env="prod"))

        self.assertTrue(result.cycles, "互相升级必须产生循环链")
        chain_nodes = {
            node
            for cycle in result.cycles
            for hop in cycle
            for node in [hop.split(":")[-1]]
        }
        self.assertIn("sre", chain_nodes)
        self.assertIn("dba", chain_nodes)

        report = CycleValidator(route_set).validate(
            alert("a1", team="all", env="prod")
        )
        self.assertTrue(report.has_cycle)
        described = " ".join(cycle.describe() for cycle in report.cycles)
        self.assertIn("escalate", described)

    def test_stop_nodes_are_cycle_reentry_points(self):
        route_set = build_loop_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="prod")
        )
        self.assertTrue(
            {"sre", "dba"}.intersection(result.stop_nodes),
            "循环重入节点应出现在应停止节点中: %s" % result.stop_nodes,
        )

    def test_continue_false_truncates_later_siblings(self):
        route_set = build_truncation_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", severity="critical", dup="false")
        )
        # first 命中且 continue=false，其后的 second/third/dup 全部被截断。
        self.assertIn("first", result.matched_nodes)
        self.assertNotIn("second", result.matched_nodes)
        self.assertNotIn("third", result.matched_nodes)
        self.assertNotIn("dup", result.matched_nodes)

    def test_continue_true_keeps_evaluating_siblings(self):
        route_set = build_truncation_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", severity="warning")
        )
        self.assertEqual(result.matched_nodes, ["root", "second", "third"])
        self.assertEqual(set(result.receivers), {"team-b", "team-c"})

    def test_same_receiver_on_two_nodes_is_deduplicated_and_reported(self):
        from alertrouter.model import Matcher, Route, RouteSet

        leaf_one = Route(
            node_id="leaf-one",
            matchers=[Matcher("kind", "=", "disk")],
            receiver="team-a",
            continue_=True,
        )
        leaf_two = Route(
            node_id="leaf-two",
            matchers=[Matcher("kind", "=~", "disk|cpu")],
            receiver="team-a",
        )
        route_set = RouteSet(
            root=Route(node_id="root", children=[leaf_one, leaf_two])
        )
        result = RoutingEngine(route_set).route(alert("a1", kind="disk"))
        team_a = [
            notification
            for notification in result.notifications
            if notification.receiver == "team-a"
        ]
        self.assertEqual(len(team_a), 1, "同一 receiver 实际只通知一次")
        self.assertEqual(
            team_a[0].node_ids, ["leaf-one", "leaf-two"]
        )
        duplicate = next(
            item for item in result.duplicates if item.receiver == "team-a"
        )
        self.assertEqual(duplicate.count, 2)
        self.assertEqual(
            CycleValidator(route_set).find_duplicate_receivers()["team-a"],
            ("leaf-one", "leaf-two"),
        )

    def test_inherited_receiver_and_group_wait(self):
        route_set = build_truncation_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", severity="info")
        )
        self.assertEqual(result.receivers, ["platform-default"])
        dispatch = result.dispatches[0]
        self.assertEqual(dispatch.node_id, "root")


if __name__ == "__main__":
    unittest.main()

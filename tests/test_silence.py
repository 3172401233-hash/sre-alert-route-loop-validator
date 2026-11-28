import unittest

from alertrouter.engine import RoutingEngine
from alertrouter.validator import CycleValidator

from .factories import alert, build_silence_route_set


class SilenceTest(unittest.TestCase):
    def test_scoped_silence_only_suppresses_one_branch(self):
        route_set = build_silence_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="prod", maintenance="false")
        )
        silenced_nodes = {
            dispatch.node_id
            for dispatch in result.silenced_dispatches
        }
        self.assertEqual(silenced_nodes, {"dba"})
        self.assertIn("sre-oncall", result.receivers)
        self.assertNotIn("dba-oncall", result.receivers)

    def test_silenced_branch_still_participates_in_cycle_detection(self):
        route_set = build_silence_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="prod", maintenance="false")
        )
        self.assertTrue(
            result.cycles,
            "静默只抑制通知，不能掩盖 continue/升级循环",
        )

    def test_global_silence_suppresses_every_actual_notification(self):
        route_set = build_silence_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="prod", maintenance="true")
        )
        self.assertEqual(result.notifications, [])
        self.assertEqual(
            {dispatch.node_id for dispatch in result.silenced_dispatches},
            {"sre", "dba"},
        )

    def test_silence_overlap_is_reported(self):
        route_set = build_silence_route_set()
        report = CycleValidator(route_set).validate(
            alert("a1", team="all", env="prod", maintenance="true")
        )
        overlap = next(
            item
            for item in report.silence_overlaps
            if item.node_id == "dba"
        )
        self.assertEqual(
            set(overlap.silence_ids),
            {"global-maintenance", "dba-freeze"},
        )

    def test_silenced_terminal_is_a_stop_node(self):
        route_set = build_silence_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="prod", maintenance="false")
        )
        # dba 被静默，但它的升级出口 sre 仍活跃，因此 dba 不是终止节点；
        # 循环重入节点仍需停止。
        self.assertIn("sre", result.stop_nodes)

    def test_silence_does_not_match_other_alert(self):
        route_set = build_silence_route_set()
        result = RoutingEngine(route_set).route(
            alert("a1", team="all", env="staging", maintenance="false")
        )
        self.assertEqual(
            result.silenced_dispatches,
            [],
            "标签不匹配时静默不生效",
        )
        self.assertEqual(
            set(result.receivers), {"sre-oncall", "dba-oncall"}
        )


if __name__ == "__main__":
    unittest.main()

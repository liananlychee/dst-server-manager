# -*- coding: utf-8 -*-
import unittest
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestCpuUsage(AgentTestCase):
    def setUp(self):
        super().setUp()
        agent.CPU_USAGE_CACHE.update({"at": None, "ticks": None, "result": None})

    def ticks(self, user=0, idle=0, iowait=0, steal=0):
        return (user, 0, 0, idle, iowait, 0, 0, steal)

    def test_kernel_columns_ignore_guest_and_unrelated_lines(self):
        before = agent.parse_cpu_stat("cpu 100 0 0 100 0 0 0 0 80 5\ncpu0 100 0 0 100\nintr 99\ncpu_bad 1 2 3 4\ncpu1 invalid 2 3 4\ncpu2 -1 2 3 4")
        after = agent.parse_cpu_stat("cpu 150 0 0 150 0 0 0 0 130 55\ncpu0 150 0 0 150")
        self.assertEqual(set(before), {"cpu", "cpu0"})
        self.assertEqual(len(before["cpu0"]), 8)
        self.assertEqual(agent.cpu_usage_percent(before["cpu"], after["cpu"]), 50.0)

    def test_per_core_values_and_aggregate_are_independent(self):
        before = {key: self.ticks(100, 100) for key in ("cpu", "cpu0", "cpu2", "cpu10")}
        after = {"cpu": self.ticks(140, 160), "cpu0": self.ticks(200, 100),
                 "cpu2": self.ticks(100, 200), "cpu10": self.ticks(125, 175)}
        result = agent.cpu_usage_result(before, after, 2)
        self.assertEqual(result["usage"], 40.0)
        self.assertEqual([(core["id"], core["usage"]) for core in result["cores"]], [(0, 100.0), (2, 0.0), (10, 25.0)])
        self.assertTrue(result["available"])

    def test_zero_ticks_missing_or_reset_are_unknown_not_zero_usage(self):
        ticks = self.ticks(100, 200)
        for before, after in ((None, ticks), (ticks, None), (ticks, ticks), (ticks, self.ticks(10, 20))):
            self.assertIsNone(agent.cpu_usage_percent(before, after))
        self.assertFalse(agent.cpu_usage_result({}, {}, 0)["available"])

    def test_iowait_regression_is_handled_and_steal_is_non_idle(self):
        before = self.ticks(100, 100, 20, 0)
        after = self.ticks(120, 140, 10, 40)
        self.assertEqual(agent.cpu_usage_percent(before, after), 60.0)
        self.assertEqual(agent.cpu_usage_percent(self.ticks(), self.ticks(20, 60, 20)), 20.0)

    def test_hotplug_cores_are_reported_without_making_up_values(self):
        before = {"cpu": self.ticks(100, 100), "cpu0": self.ticks(100, 100), "cpu1": self.ticks(100, 100)}
        after = {"cpu": self.ticks(150, 150), "cpu0": self.ticks(150, 150), "cpu4": self.ticks(5, 5)}
        result = agent.cpu_usage_result(before, after, 2)
        self.assertEqual([core["id"] for core in result["cores"]], [0, 4])
        self.assertIsNone(result["cores"][1]["usage"])

    def test_initial_short_sample_then_cached_and_regular_samples(self):
        first = "cpu 100 0 0 100\ncpu0 100 0 0 100"
        second = "cpu 150 0 0 150\ncpu0 150 0 0 150"
        third = "cpu 175 0 0 225\ncpu0 175 0 0 225"
        with mock.patch.object(agent, "read_text", side_effect=[first, second, third]) as read, \
                mock.patch.object(agent.time, "sleep") as sleep, \
                mock.patch.object(agent.time, "monotonic", side_effect=[0, .25, .6, 2.25]):
            initial = agent.op_system_cpu({}, self.ctx())
            cached = agent.op_system_cpu({}, self.ctx())
            regular = agent.op_system_cpu({}, self.ctx())
        self.assertEqual(initial["usage"], 50.0)
        self.assertIs(initial, cached)
        self.assertEqual(regular["usage"], 25.0)
        self.assertEqual(regular["sampleSeconds"], 2)
        self.assertEqual(read.call_count, 3)
        sleep.assert_called_once_with(.25)

    def test_returning_after_long_pause_uses_fresh_short_sample(self):
        agent.CPU_USAGE_CACHE.update({"at": 0, "ticks": {"cpu": self.ticks()}, "result": {"usage": 10}})
        first = "cpu 500 0 0 500\ncpu0 500 0 0 500"
        second = "cpu 580 0 0 520\ncpu0 580 0 0 520"
        with mock.patch.object(agent, "read_text", side_effect=[first, second]), \
                mock.patch.object(agent.time, "sleep") as sleep, \
                mock.patch.object(agent.time, "monotonic", side_effect=[60, 60.25]):
            result = agent.op_system_cpu({}, self.ctx())
        self.assertEqual(result["usage"], 80.0)
        self.assertEqual(result["sampleSeconds"], .25)
        sleep.assert_called_once_with(.25)

    def test_missing_proc_stat_reports_unavailable_without_sleeping(self):
        with mock.patch.object(agent, "read_text", return_value=""), mock.patch.object(agent.time, "sleep") as sleep:
            result = agent.op_system_cpu({}, self.ctx())
        self.assertFalse(result["available"])
        self.assertIsNone(result["usage"])
        self.assertEqual(result["cores"], [])
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()

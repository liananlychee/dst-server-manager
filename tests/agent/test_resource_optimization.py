# -*- coding: utf-8 -*-
import copy
import json
import os
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestResourceDiagnostics(AgentTestCase):
    def test_memory_available_already_contains_reclaimable_cache(self):
        text = "MemTotal: 1000 kB\nMemAvailable: 300 kB\nMemFree: 50 kB\nCached: 220 kB\nSReclaimable: 30 kB\nShmem: 10 kB\nSwapTotal: 200 kB\nSwapFree: 150 kB\n"
        with mock.patch.object(agent, "read_text", return_value=text):
            result = agent.resource_memory()
        self.assertEqual(result["available"], 300 * 1024)
        self.assertEqual(result["used"], 700 * 1024)
        self.assertEqual(result["cache"], 240 * 1024)
        self.assertEqual(result["swapUsed"], 50 * 1024)

    def test_process_stat_handles_spaces_and_parentheses(self):
        fields = ["S"] + ["0"] * 22
        fields[11], fields[12], fields[16], fields[19] = "100", "20", "-5", "12345"
        result = agent.resource_stat("123 (test ) program) " + " ".join(fields))
        self.assertEqual(result, {"ticks": 120, "nice": -5, "start": 12345})
        self.assertIsNone(agent.resource_stat("truncated"))

    def test_diagnostic_is_read_only_and_handles_reused_pid(self):
        sample = {1: {"pid": 1, "name": "game", "memory": 200, "swap": 0, "game": True,
                      "ticks": 1, "start": 10, "nice": 0, "_exe": "/private/path"}}
        after = copy.deepcopy(sample)
        after[1].update(start=11, ticks=100)
        with mock.patch.object(agent, "resource_processes", side_effect=[sample, after]), \
                mock.patch.object(agent.time, "sleep"), \
                mock.patch.object(agent, "which", return_value=None), \
                mock.patch.object(agent, "resource_services", return_value=[]), \
                mock.patch.object(agent, "cleanup_disk_usage", return_value={"total": 100, "free": 10}), \
                mock.patch.object(agent, "save_resource_state") as save, \
                mock.patch.object(agent, "resource_drop_caches") as drop:
            result = agent.op_system_resources({}, self.ctx())
        self.assertIsNone(result["processes"][0]["cpu"])
        self.assertNotIn("_exe", result["processes"][0])
        self.assertNotIn("start", result["processes"][0])
        self.assertEqual(result["gameMemory"], 200)
        save.assert_not_called()
        drop.assert_not_called()


class TestResourceOptimization(AgentTestCase):
    def setUp(self):
        super(TestResourceOptimization, self).setUp()
        self.context = self.ctx()
        self.context.run = mock.Mock(return_value=(0, "ok"))
        self.memory = {"total": 1000, "available": 200}
        for target, kwargs in (("resource_memory", {"return_value": self.memory}),
                               ("cleanup_disk_usage", {"return_value": {"total": 1000, "free": 100}}),
                               ("resource_drop_caches", {}),
                               ("resource_services", {"return_value": []}),
                               ("which", {"return_value": "/usr/bin/tool"})):
            patch = mock.patch.object(agent, target, **kwargs)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(agent.os, "geteuid", return_value=0)
        patch.start()
        self.addCleanup(patch.stop)

    def apply(self, actions, **kwargs):
        params = {"actions": actions, "confirm": u"优化服务器资源"}
        params.update(kwargs)
        return agent.op_system_optimize(params, self.context)

    def test_validation_and_confirmation_precede_changes(self):
        for params in ({"actions": ["unknown"], "confirm": u"优化服务器资源"},
                       {"actions": ["journal"]},
                       {"actions": ["services"], "services": ["sshd.service"], "confirm": u"优化服务器资源"},
                       {"actions": ["services"], "services": [{}], "confirm": u"优化服务器资源"},
                       {"actions": ["journal"], "days": "7", "confirm": u"优化服务器资源"}):
            with self.assertRaises(agent.AgentError):
                agent.op_system_optimize(params, self.context)
        self.context.run.assert_not_called()
        agent.resource_drop_caches.assert_not_called()

    def test_non_root_cannot_modify_system_resources(self):
        with mock.patch.object(agent.os, "geteuid", return_value=1000):
            with self.assertRaises(agent.AgentError):
                self.apply(["journal"])
            self.apply(["pauseEmpty"])
        self.context.run.assert_not_called()

    def test_pause_empty_preserves_other_settings_and_does_not_stop_rooms(self):
        self.make_cluster()
        path = os.path.join(agent.cluster_dir("1"), "cluster.ini")
        ini = agent.Ini.parse(agent.read_text(path))
        ini.set("GAMEPLAY", "pause_when_empty", "false")
        agent.write_atomic(path, ini.dump())
        original = agent.read_text(path)
        with mock.patch.object(agent, "op_server_stop") as stop:
            result = self.apply(["pauseEmpty"])
        self.assertTrue(result["results"][0]["ok"])
        self.assertEqual(agent.read_text(path), original.replace("pause_when_empty = false", "pause_when_empty = true"))
        self.assertTrue(os.path.exists(path + ".bak"))
        stop.assert_not_called()
        self.context.run.assert_not_called()

    def test_journal_uses_age_limit_and_never_rotates_current_files(self):
        result = self.apply(["journal"], days=14)
        self.context.run.assert_called_once_with(["journalctl", "--no-pager", "--vacuum-time=14d"], timeout=120)
        self.assertTrue(result["results"][0]["ok"])
        agent.resource_drop_caches.assert_not_called()

    def test_partial_failure_is_reported_and_cancellation_skips_remaining(self):
        self.context.run.return_value = (1, "journal failed")
        result = self.apply(["journal", "memory"])
        self.assertEqual([item["ok"] for item in result["results"]], [False, True])
        agent.resource_drop_caches.assert_called_once()
        agent.resource_drop_caches.reset_mock()
        self.context.cancelled = True
        result = self.apply(["memory"])
        self.assertFalse(result["results"][0]["ok"])
        agent.resource_drop_caches.assert_not_called()

    def test_only_selected_active_services_stop_and_restore(self):
        agent.resource_services.return_value = [{"id": "fwupd.service", "active": True}, {"id": "cups.service", "active": False}]
        result = self.apply(["services"], services=["fwupd.service", "cups.service"])
        self.context.run.assert_called_once_with(["systemctl", "stop", "fwupd.service"], timeout=60)
        self.assertTrue(result["canRestore"])
        saved = agent.resource_state()
        self.assertEqual(saved["services"], ["fwupd.service"])
        restored = agent.op_system_optimizationRestore({"confirm": u"恢复服务与优先级"}, self.context)
        self.assertEqual(restored["restored"], 1)
        self.assertFalse(restored["canRestore"])
        self.assertEqual(self.context.run.call_args[0][0], ["systemctl", "start", "fwupd.service"])

    def test_service_failure_retains_recovery_record(self):
        agent.resource_services.return_value = [{"id": "fwupd.service", "active": True}]
        self.context.run.return_value = (1, "timeout")
        result = self.apply(["services"], services=["fwupd.service"])
        self.assertFalse(result["results"][0]["ok"])
        self.assertTrue(result["canRestore"])
        restored = agent.op_system_optimizationRestore({"confirm": u"恢复服务与优先级"}, self.context)
        self.assertTrue(restored["canRestore"])
        self.assertEqual(len(restored["errors"]), 1)

    def test_restore_rejects_foreign_service_and_stale_game_process(self):
        state = agent.resource_state()
        state["services"] = ["sshd.service"]
        state["priorities"] = [{"pid": 10, "tid": 10, "start": 100, "processStart": 100, "nice": 0}]
        agent.save_resource_state(state)
        with mock.patch.object(agent, "resource_process", return_value={"game": True, "start": 200}), \
                mock.patch.object(agent.os, "setpriority", create=True) as change:
            restored = agent.op_system_optimizationRestore({"confirm": u"恢复服务与优先级"}, self.context)
        change.assert_not_called()
        self.context.run.assert_not_called()
        self.assertFalse(restored["canRestore"])
        self.assertTrue(restored["errors"])

    def test_corrupted_recovery_record_aborts_before_changes(self):
        agent.write_atomic(os.path.join(agent.panel_dir(), "resource-optimization.json"), "corrupted")
        with self.assertRaises(agent.AgentError):
            self.apply(["journal"])
        self.context.run.assert_not_called()

    def test_other_maintenance_blocks_optimization(self):
        with mock.patch.object(agent, "disk_activity_lock", side_effect=agent.AgentError("busy", code="busy")):
            with self.assertRaises(agent.AgentError):
                self.apply(["journal"])
        self.context.run.assert_not_called()


class TestResourcePriority(AgentTestCase):
    def test_threads_are_adjusted_with_original_values_recorded_and_restored(self):
        state = agent.resource_state()
        process = {"pid": 100, "game": True, "start": 900}
        nice = {101: 0, 102: -10}
        def stat_text(path, default=""):
            if path.endswith("/stat"):
                fields = ["S"] + ["0"] * 22
                fields[19] = "901"
                return "101 (game) " + " ".join(fields)
            return ""
        with mock.patch.object(agent, "resource_processes", return_value={100: process}), \
                mock.patch.object(agent, "resource_process", return_value=process), \
                mock.patch.object(agent.os, "listdir", return_value=["101", "102"]), \
                mock.patch.object(agent, "read_text", side_effect=stat_text), \
                mock.patch.object(agent.os, "getpriority", side_effect=lambda _which, tid: nice[tid], create=True), \
                mock.patch.object(agent.os, "setpriority", side_effect=lambda _which, tid, value: nice.update({tid: value}), create=True):
            self.assertEqual(agent.resource_prioritize(state), 1)
            self.assertEqual(nice, {101: -5, 102: -10})
        self.assertEqual(state["priorities"], [{"pid": 100, "tid": 101, "start": 901, "processStart": 900, "nice": 0}])
        agent.save_resource_state(state)
        with mock.patch.object(agent, "resource_process", return_value=process), \
                mock.patch.object(agent, "resource_stat", return_value={"start": 901}), \
                mock.patch.object(agent.os, "geteuid", return_value=0), \
                mock.patch.object(agent.os, "getpriority", return_value=-5, create=True), \
                mock.patch.object(agent.os, "setpriority", create=True) as change:
            restored = agent.op_system_optimizationRestore({"confirm": u"恢复服务与优先级"}, self.ctx())
        change.assert_called_once_with(os.PRIO_PROCESS, 101, 0)
        self.assertFalse(restored["canRestore"])

    def test_drop_caches_syncs_first_and_sync_failure_prevents_write(self):
        context = self.ctx()
        context.run = mock.Mock(return_value=(0, ""))
        with mock.patch("builtins.open", mock.mock_open()) as handle:
            agent.resource_drop_caches(context)
        context.run.assert_called_once_with(["sync"], timeout=60)
        handle.assert_called_once_with("/proc/sys/vm/drop_caches", "w")
        handle().write.assert_called_once_with("3\n")
        context.run.return_value = (1, "error")
        with mock.patch("builtins.open", mock.mock_open()) as handle:
            with self.assertRaises(agent.AgentError):
                agent.resource_drop_caches(context)
        handle.assert_not_called()

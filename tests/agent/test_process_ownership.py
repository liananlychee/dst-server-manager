# -*- coding: utf-8 -*-
import os
from unittest import mock
from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestProcessOwnership(AgentTestCase):
    def setUp(self):
        super(TestProcessOwnership, self).setUp()
        self.proc = os.path.join(self.home, "proc")
        os.makedirs(self.proc)
        agent.write_atomic(os.path.join(self.proc, "uptime"), "10000 0")
        self.uid_patch = mock.patch.object(agent.os, "geteuid", return_value=1000)
        self.uid_patch.start()
        self.addCleanup(self.uid_patch.stop)

    def process(self, pid, argv=None, uid=1000, home=None):
        root = os.path.join(self.proc, str(pid))
        os.makedirs(root)
        argv = argv or ["./dontstarve_dedicated_server_nullrenderer_x64", "-conf_dir", "DST_1", "-shard", "Master"]
        agent.write_atomic(os.path.join(root, "cmdline"), "\0".join(argv) + "\0")
        agent.write_atomic(os.path.join(root, "environ"), "HOME=" + (home or self.home) + "\0")
        agent.write_atomic(os.path.join(root, "status"), "Uid:\t%d\t%d\t%d\t%d\n" % (uid, uid, uid, uid))
        agent.write_atomic(os.path.join(root, "stat"), "%d (game process) S " % pid + " ".join(["0"] * 18 + ["100"]))

    def test_screen_parent_and_unrelated_command_are_not_game_processes(self):
        self.process(10, ["SCREEN", "-dmS", u"地面 1", "./dontstarve_dedicated_server_nullrenderer_x64", "-conf_dir", "DST_1", "-shard", "Master"])
        self.process(11)
        self.process(12, ["python3", "dontstarve_dedicated_server", "-conf_dir", "DST_1", "-shard", "Master"])
        self.assertEqual([p["pid"] for p in agent.shard_processes(self.proc)], [11])

    def test_other_account_with_identical_room_id_is_excluded(self):
        self.process(10, uid=0)
        self.process(11)
        self.assertEqual([p["pid"] for p in agent.shard_processes(self.proc)], [11])

    def test_root_agent_also_excludes_other_users(self):
        self.process(10, uid=0)
        self.process(11)
        with mock.patch.object(agent.os, "geteuid", return_value=0):
            self.assertEqual([p["pid"] for p in agent.shard_processes(self.proc)], [10])

    def test_same_account_different_home_is_excluded(self):
        self.process(10, home=os.path.join(self.home, "other"))
        self.assertEqual(agent.shard_processes(self.proc), [])

    def test_explicit_storage_root_and_quoted_argument_boundaries(self):
        self.process(10, ["/path with spaces/dontstarve_dedicated_server_nullrenderer", "-conf_dir", "DST_1", "-shard", "Caves", "-persistent_storage_root", agent.klei_dir()], home="/other")
        self.process(11, ["dontstarve_dedicated_server_nullrenderer_x64", "-conf_dir", "DST_1", "-shard", "Master", "-persistent_storage_root", "/other/.klei"])
        found = agent.shard_processes(self.proc)
        self.assertEqual([p["pid"] for p in found], [10])
        self.assertEqual(found[0]["shard"], "Caves")

    def test_other_cluster_and_missing_uid_are_excluded(self):
        self.process(10, ["dontstarve_dedicated_server_nullrenderer_x64", "-conf_dir", "DST_1", "-shard", "Master", "-cluster", "OtherCluster"])
        self.process(11)
        os.unlink(os.path.join(self.proc, "11", "status"))
        self.assertEqual(agent.shard_processes(self.proc), [])

    def test_foreign_room_shutdown_is_noop(self):
        self.process(10, uid=0)
        scan = agent.shard_processes
        with mock.patch.object(agent, "shard_processes", side_effect=lambda: scan(self.proc)), \
                mock.patch.object(agent, "session_exists", return_value=False), \
                mock.patch.object(agent, "run") as run, mock.patch.object(agent, "stuff") as stuff:
            result = agent.stop_shard("1", "Master", self.ctx())
        self.assertTrue(result["stopped"])
        self.assertFalse(result["wasRunning"])
        run.assert_not_called()
        stuff.assert_not_called()


class TestStopFailures(AgentTestCase):
    def setUp(self):
        super(TestStopFailures, self).setUp()
        self.proc = mock.patch.object(agent, "shard_process", return_value={"pid": 11})
        self.proc.start(); self.addCleanup(self.proc.stop)

    def test_missing_control_session_never_forces_game(self):
        with mock.patch.object(agent, "session_exists", return_value=False), \
                mock.patch.object(agent, "run") as run:
            result = agent.stop_shard("1", "Master", self.ctx())
        self.assertFalse(result["stopped"])
        self.assertIn(u"运行账号", result["message"])
        run.assert_not_called()

    def test_failed_announcement_or_save_or_shutdown_reports_original_error(self):
        for failed_at, announce in [(0, "notice"), (0, None), (1, None)]:
            replies = [(0, "")] * failed_at + [(1, "No screen session found")]
            with mock.patch.object(agent, "session_exists", return_value=True), \
                    mock.patch.object(agent, "stuff", side_effect=replies) as stuff, \
                    mock.patch.object(agent, "run") as run, mock.patch.object(agent.time, "sleep"):
                result = agent.stop_shard("1", "Master", self.ctx(), announce=announce)
            self.assertFalse(result["stopped"])
            self.assertIn("No screen session found", result["message"])
            self.assertEqual(stuff.call_count, failed_at + 1)
            run.assert_not_called()

    def test_force_kill_failure_is_not_reported_as_success(self):
        with mock.patch.object(agent, "session_exists", return_value=True), \
                mock.patch.object(agent, "stuff", return_value=(0, "")), \
                mock.patch.object(agent, "run", return_value=(1, "Operation not permitted")) as run, \
                mock.patch.object(agent.time, "sleep"), mock.patch.object(agent, "quit_session") as quit_session:
            result = agent.stop_shard("1", "Master", self.ctx(), wait=0)
        self.assertFalse(result["stopped"])
        self.assertIn("Operation not permitted", result["message"])
        run.assert_called_once_with(["kill", "-9", "11"], timeout=10)
        quit_session.assert_not_called()

    def test_graceful_stop_saves_then_exits_without_force_kill(self):
        active = [True]
        def command(name, shard, text):
            if "c_shutdown" in text:
                active[0] = False
            return 0, ""
        with mock.patch.object(agent, "shard_process", side_effect=lambda n,s: {"pid":11} if active[0] else None), \
                mock.patch.object(agent, "session_exists", side_effect=lambda n,s: active[0]), \
                mock.patch.object(agent, "stuff", side_effect=command) as stuff, \
                mock.patch.object(agent.time, "sleep"), mock.patch.object(agent, "run") as run:
            result = agent.stop_shard("1", "Master", self.ctx())
        self.assertTrue(result["stopped"])
        self.assertEqual([c.args[2] for c in stuff.call_args_list], ["c_save()", "c_shutdown(true)"])
        run.assert_not_called()

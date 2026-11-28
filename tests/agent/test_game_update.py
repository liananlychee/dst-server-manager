# -*- coding: utf-8 -*-
import os
import re
import subprocess
import threading
import unittest
from contextlib import ExitStack
from unittest import mock
from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestGameUpdate(AgentTestCase):
    def setUp(self):
        super(TestGameUpdate, self).setUp()
        self.make_cluster("1")
        self.make_cluster("2", caves=False)
        self.make_cluster("3", caves=False)
        agent.write_atomic(agent.steamcmd_binary(), "fixture")
        self.running = {("1", "Master"), ("1", "Caves"), ("2", "Master")}
        for name, shard in self.running:
            agent.write_atomic(agent.log_path(name, shard), "old logs\n")
        self.now = 0
        self.events = []
        self.notice_error = False
        self.notice_timeout = False
        self.save_error = False
        self.update_error = False
        self.start_error = False
        self.stop_error = False
        self.change_state = False

    def stuff(self, name, shard, command):
        self.events.append(("notice" if "__DSTP_NOTICE_" in command else "cancel", name, shard, self.now))
        match = re.search(r"__DSTP_NOTICE_[a-f0-9]+:", command)
        if match:
            self.now += .25
            if self.notice_error:
                return 1, "failed"
            if not self.notice_timeout:
                with open(agent.log_path(name, shard), "a") as handle:
                    handle.write('[ConsoleInput] ' + command + '\n')
                    handle.write('[00:01:02]: ' + match.group() + 'done\n')
        return 0, ""

    def sleep(self, value):
        self.now += value
        if self.change_state:
            self.running.add(("3", "Master"))

    def save(self, name, ctx):
        self.events.append(("save", name, None, self.now))
        if self.save_error:
            raise agent.AgentError("save failed")
        return {"saved": True}

    def stop(self, params, ctx):
        self.events.append(("stop", params["name"], params["shards"], self.now))
        if self.stop_error:
            self.running.discard((params["name"], params["shards"][0]))
            raise agent.AgentError("stop failed")
        for shard in params["shards"]:
            self.running.discard((params["name"], shard))
        return {"results": [{"stopped": True}]}

    def start(self, params, ctx):
        self.events.append(("start", params["name"], list(params["shards"]), self.now))
        self.assertFalse(params["options"]["restartIfRunning"])
        if self.start_error:
            return {"results": [{"state": "fail"}]}
        for shard in params["shards"]:
            self.running.add((params["name"], shard))
        return {"results": [{"state": "ok"}]}

    def update(self, params, ctx):
        self.events.append(("update", None, params, self.now))
        self.assertFalse(self.running)
        self.assertFalse(params["force"])
        return {"ok": not self.update_error, "version": "new"}

    def run_update(self, ctx=None):
        with ExitStack() as stack:
            for target, value in (("is_running", lambda n, s: (n, s) in self.running),
                                  ("stuff", self.stuff), ("save_cluster_and_wait", self.save),
                                  ("op_server_stop", self.stop), ("op_server_start", self.start),
                                  ("op_game_update", self.update),
                                  ("op_mods_download", lambda p, c: self.events.append(("mods", p["name"], None, self.now)))):
                stack.enter_context(mock.patch.object(agent, target, side_effect=value))
            stack.enter_context(mock.patch.object(agent.time, "monotonic", side_effect=lambda: self.now))
            stack.enter_context(mock.patch.object(agent.time, "sleep", side_effect=self.sleep))
            return agent.update_and_resume(ctx or self.ctx(), ["2"])

    def test_notice_waits_full_sixty_seconds_then_saves_all_before_stop_and_resumes(self):
        original = set(self.running)
        self.assertTrue(self.run_update()["ok"])
        self.assertEqual(self.running, original)
        notices = [e for e in self.events if e[0] == "notice"]
        self.assertEqual(len(notices), 3)
        saves = [e for e in self.events if e[0] == "save"]
        self.assertEqual({e[1] for e in saves}, {"1", "2"})
        self.assertGreaterEqual(min(e[3] for e in saves), max(e[3] for e in notices) + 60)
        kinds = [e[0] for e in self.events]
        self.assertLess(max(i for i, k in enumerate(kinds) if k == "save"), min(i for i, k in enumerate(kinds) if k == "stop"))
        self.assertEqual([e[1] for e in self.events if e[0] == "mods"], ["2"])
        self.assertFalse(any(e[1] == "3" for e in self.events if e[0] == "start"))

    def test_stopped_server_updates_without_notice_or_countdown(self):
        self.running.clear()
        self.run_update()
        self.assertEqual(self.now, 0)
        self.assertFalse(any(e[0] in ("notice", "save", "stop", "start") for e in self.events))

    def test_notice_failure_or_timeout_never_stops_or_updates(self):
        for setting in ("notice_error", "notice_timeout"):
            self.events.clear()
            self.notice_error = self.notice_timeout = False
            setattr(self, setting, True)
            with self.assertRaises(agent.AgentError):
                self.run_update()
            self.assertFalse(any(e[0] in ("save", "stop", "update", "start") for e in self.events))

    def test_save_failure_or_state_change_keeps_rooms_running(self):
        for setting in ("save_error", "change_state"):
            self.events.clear()
            self.save_error = self.change_state = False
            setattr(self, setting, True)
            with self.assertRaises(agent.AgentError):
                self.run_update()
            self.assertFalse(any(e[0] in ("stop", "update", "start") for e in self.events))

    def test_update_failure_restores_original_worlds(self):
        original = set(self.running)
        self.update_error = True
        with self.assertRaises(agent.AgentError):
            self.run_update()
        self.assertEqual(self.running, original)

    def test_partial_stop_failure_only_starts_missing_world(self):
        original = set(self.running)
        self.stop_error = True
        with self.assertRaises(agent.AgentError):
            self.run_update()
        self.assertEqual(self.running, original)
        self.assertEqual([e[2] for e in self.events if e[0] == "start"], [["Master"]])
        self.assertFalse(any(e[0] == "update" for e in self.events))

    def test_resume_failure_is_reported(self):
        self.start_error = True
        with self.assertRaises(agent.AgentError) as failure:
            self.run_update()
        self.assertEqual(failure.exception.code, "resume_failed")

    def test_missing_steamcmd_and_cancellation_do_not_stop(self):
        os.unlink(agent.steamcmd_binary())
        with self.assertRaises(agent.AgentError):
            self.run_update()
        self.assertEqual(self.events, [])
        agent.write_atomic(agent.steamcmd_binary(), "fixture")
        ctx = self.ctx()
        ctx.cancelled = True
        with self.assertRaises(agent.AgentError):
            self.run_update(ctx)
        self.assertFalse(any(e[0] in ("save", "stop", "update", "start") for e in self.events))

    def test_version_detection_only_updates_when_new_build_is_found(self):
        ctx = self.ctx()
        ctx.run = lambda *a, **kw: (0, '"branches" { "public" { "buildid" "123" } }')
        with mock.patch.object(agent, "installed_build_id", return_value="123"), mock.patch.object(agent, "update_and_resume") as update:
            self.assertFalse(agent.check_game_update(ctx, ["1"])["updated"])
            update.assert_not_called()
        with mock.patch.object(agent, "installed_build_id", return_value="122"), mock.patch.object(agent, "update_and_resume", return_value={"ok": True}) as update:
            self.assertTrue(agent.check_game_update(ctx, ["1"])["updated"])
            update.assert_called_once()

    @unittest.skipUnless(agent.lua_binary(), "Lua runtime required")
    def test_announcement_lua_confirms_success_after_announcing(self):
        def execute(name, shard, command):
            stub = 'function c_announce(text) assert(string.find(text,"60")) end; '
            output = subprocess.check_output([agent.lua_binary(), "-e", stub + command])
            with open(agent.log_path(name, shard), "ab") as handle:
                handle.write(output)
            return 0, ""
        with mock.patch.object(agent, "stuff", side_effect=execute):
            agent.send_update_notice(self.ctx(), {"1": ["Master", "Caves"]})

    def test_watchdog_skips_during_manual_update_without_restarting_worlds(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            with agent.disk_activity_lock():
                entered.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        entered.wait(2)
        try:
            with mock.patch.object(agent, "op_server_start") as start:
                result = agent.run_cron_action("watchdog", None, None, ["1"])
            self.assertTrue(result["ok"])
            self.assertIn("skipped", result)
            start.assert_not_called()
        finally:
            release.set()
            thread.join()

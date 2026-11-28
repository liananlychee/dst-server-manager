# -*- coding: utf-8 -*-
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import unittest
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestBackupNames(AgentTestCase):
    def setUp(self):
        super(TestBackupNames, self).setUp()
        self.make_cluster("slot_2")

    def meta(self, cycles, shard="Master", slot=1, session="WORLD", text=None):
        path = os.path.join(agent.shard_dir("slot_2", shard), "save", "session", session, "%010d.meta" % slot)
        agent.write_atomic(path, text if text is not None else 'return {clock={cycles=%d},seasons={elapseddaysinseason=3}}\x00' % cycles)
        return path

    def create(self, **params):
        return agent.op_backups_create(dict({"name": "slot_2", "mode": "saved", "fileName": "", "autoName": True}, **params), self.ctx())

    def test_default_uses_display_name_date_and_game_day(self):
        self.meta(648)
        preview = agent.op_backups_defaultName({"name": "slot_2"}, self.ctx())
        self.assertEqual(preview["day"], 649)
        self.assertEqual(preview["fileName"], u"测试房间-%s-649天" % preview["date"])
        with mock.patch.object(agent, "is_running", return_value=True), mock.patch.object(agent, "op_server_stop") as stop, mock.patch.object(agent, "save_cluster_and_wait") as save:
            result = self.create()
        self.assertEqual(result["file"], preview["fileName"] + ".tar.gz")
        stop.assert_not_called()
        save.assert_not_called()
        self.assertEqual(agent.checked_backup(result["file"])["cluster"], "slot_2")

    def test_latest_metadata_quoted_keys_and_player_files(self):
        older = self.meta(999, slot=1)
        os.utime(older, (100, 100))
        self.meta(0, slot=2, text='return {["clock"]={["cycles"]=0}}\x00')
        player = os.path.join(agent.shard_dir("slot_2", "Master"), "save", "session", "WORLD", "PLAYER", "0001.meta")
        agent.write_atomic(player, 'return {clock={cycles=9999}}')
        self.assertEqual(agent.backup_world_day("slot_2"), (1, "saved"))

    def test_unknown_new_and_caves_fallback(self):
        self.assertEqual(agent.backup_world_day("slot_2"), (None, "new"))
        self.assertIn(u"未生成", agent.default_backup_name("slot_2")["fileName"])
        self.meta(0, text='return {clock={cycles="bad"}}')
        self.assertEqual(agent.backup_world_day("slot_2"), (None, "unknown"))
        self.assertIn(u"天数未知", agent.default_backup_name("slot_2")["fileName"])
        self.meta(8, shard="Caves")
        self.assertEqual(agent.backup_world_day("slot_2"), (9, "saved"))

    def test_default_cleans_room_name_but_keeps_unicode(self):
        for name in (u'中文😀/<私服>:"x"', "CON.txt", u"长" * 120):
            agent.op_cluster_config_set({"name": "slot_2", "cluster": {"NETWORK.cluster_name": name}}, self.ctx())
            default = agent.default_backup_name("slot_2")["fileName"]
            self.assertEqual(agent.validate_backup_name(default), default)
            self.assertLessEqual(len(default.encode("utf8")), 220)

    def test_custom_filename_roundtrip_and_name_survives_slot_deletion(self):
        marker = os.path.join(agent.shard_dir("slot_2", "Master"), "marker.txt")
        agent.write_atomic(marker, "original")
        result = self.create(fileName=u"打Boss前.tar.gz", autoName=False)
        self.assertEqual(result["file"], u"打Boss前.tar.gz")
        with tarfile.open(result["path"]) as archive:
            self.assertEqual(archive.pax_headers["dst-panel.cluster"], "slot_2")
        agent.write_atomic(marker, "changed")
        with mock.patch.object(agent, "is_running", return_value=False):
            agent.op_backups_restore({"file": result["file"]}, self.ctx())
        self.assertEqual(agent.read_text(marker), "original")
        shutil.rmtree(os.path.join(agent.klei_dir(), "DST_slot_2"))
        self.assertEqual(agent.checked_backup(result["file"])["cluster"], "slot_2")

    def test_custom_legacy_looking_name_cannot_change_restore_target(self):
        result = self.create(fileName="DST_wrong_manual_20260101-010101", autoName=False)
        self.assertEqual(agent.checked_backup(result["file"])["cluster"], "slot_2")

    def test_uploaded_named_archive_uses_selected_target_not_embedded_origin(self):
        original = self.create(fileName=u"带名字的备份", autoName=False)
        self.make_cluster("other")
        upload = agent.op_backups_uploadPrepare({"name": "other", "extension": ".tar.gz", "sizeBytes": os.path.getsize(original["path"])}, self.ctx())
        shutil.copyfile(original["path"], upload["path"])
        result = agent.op_backups_uploadCommit({"ticket": upload["ticket"]}, self.ctx())
        self.assertEqual(agent.checked_backup(result["file"])["cluster"], "other")
        self.assertTrue(agent.checked_backup(result["file"])["uploaded"])

    def test_collision_preserves_old_backup_and_adds_sequence(self):
        first = self.create(fileName=u"同名", autoName=False)
        with open(first["path"], "rb") as handle:
            original = hashlib.sha256(handle.read()).hexdigest()
        second = self.create(fileName=u"同名", autoName=False)
        self.assertEqual(second["file"], u"同名 (2).tar.gz")
        with open(first["path"], "rb") as handle:
            self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), original)

    def test_new_backup_has_priority_over_same_named_legacy_file(self):
        result = self.create(fileName="DST_slot_2_manual_same", autoName=False)
        with open(os.path.join(self.home, result["file"]), "wb") as handle:
            handle.write(b"legacy file")
        self.assertEqual(agent.checked_backup(result["file"])["path"], result["path"])

    def test_corrupt_compressed_backup_does_not_break_listing(self):
        os.makedirs(agent.backups_dir())
        with open(os.path.join(agent.backups_dir(), "DST_slot_2_bad.tar.gz"), "wb") as handle:
            handle.write(bytes.fromhex("1f8b0800000000000003ff"))
        self.assertEqual(len(agent.list_backup_files()), 1)

    def test_bad_filename_fails_before_saving_or_stopping(self):
        for name in ("../outside", "bad/name", "C:\\bad", "bad?", "bad.", "CON", "x" * 221,
                     "DST_1_uploaded-aabbccdd_20260101-010101", 42):
            with mock.patch.object(agent, "save_cluster_and_wait") as save, mock.patch.object(agent, "op_server_stop") as stop:
                with self.assertRaises(agent.AgentError):
                    self.create(fileName=name, autoName=False, mode="save")
                save.assert_not_called()
                stop.assert_not_called()

    def test_auto_filename_is_refreshed_after_save_completion(self):
        self.meta(1)
        preview = agent.default_backup_name("slot_2")["fileName"]
        with mock.patch.object(agent, "save_cluster_and_wait", side_effect=lambda *args: self.meta(2)) as save:
            result = self.create(fileName=preview, mode="save")
        save.assert_called_once()
        self.assertTrue(result["file"].endswith(u"-3天.tar.gz"))

    def test_saving_failure_does_not_publish_backup(self):
        with mock.patch.object(agent, "save_cluster_and_wait", side_effect=agent.AgentError("failed")):
            with self.assertRaises(agent.AgentError):
                self.create(mode="save")
        self.assertEqual(agent.list_backup_files(), [])

    def test_hot_save_changes_do_not_publish_partial_backup(self):
        with mock.patch.object(agent, "backup_save_signature", side_effect=[[], [("changed", 1)]]):
            with self.assertRaises(agent.AgentError):
                self.create()
        self.assertEqual(os.listdir(agent.backups_dir()), [])

    def test_legacy_tag_api_still_works(self):
        result = agent.op_backups_create({"name": "slot_2", "tag": "auto", "stopFirst": False}, self.ctx())
        self.assertTrue(result["file"].startswith("DST_slot_2_auto_"))
        self.assertEqual(agent.checked_backup(result["file"])["tag"], "auto")


class TestSaveCompletion(AgentTestCase):
    def setUp(self):
        super(TestSaveCompletion, self).setUp()
        self.make_cluster()
        for shard in agent.SHARDS:
            agent.write_atomic(agent.log_path("1", shard), "old logs\n")

    def respond(self, name, shard, command):
        marker = re.search(r"__DSTP_SAVED_[a-f0-9]+:", command).group()
        self.assertIn("ShardGameIndex:SaveCurrent(function()", command)
        with open(agent.log_path(name, shard), "a") as handle:
            handle.write('[ConsoleInput] ' + command + '\n')
            handle.write('[00:01:02]: ' + marker + 'done\n')
        return 0, ""

    def test_wait_confirms_each_running_world_and_ignores_echo(self):
        with mock.patch.object(agent, "is_running", return_value=True), mock.patch.object(agent, "stuff", side_effect=self.respond) as stuff, mock.patch.object(agent, "op_server_stop") as stop:
            result = agent.op_server_save({"name": "1", "wait": True}, self.ctx())
        self.assertEqual([item["shard"] for item in result["results"]], ["Master", "Caves"])
        self.assertTrue(result["saved"])
        self.assertEqual(stuff.call_count, 2)
        stop.assert_not_called()

    @mock.patch.object(agent, "is_running", return_value=True)
    @unittest.skipUnless(agent.lua_binary(), "Lua runtime required")
    def test_save_callback_command_runs_in_lua(self, _running):
        def execute(name, shard, command):
            stub = 'TheWorld={ismastersim=true}; ShardGameIndex={SaveCurrent=function(self,cb) cb() end}; '
            result = subprocess.check_output([agent.lua_binary(), "-e", stub + command]).decode("utf8")
            with open(agent.log_path(name, shard), "a") as handle:
                handle.write(result)
            return 0, ""
        with mock.patch.object(agent, "stuff", side_effect=execute):
            self.assertTrue(agent.op_server_save({"name": "1", "wait": True}, self.ctx())["saved"])

    def test_save_failure_and_timeout_do_not_create_archives(self):
        def fail(name, shard, command):
            marker = re.search(r"__DSTP_SAVED_[a-f0-9]+:", command).group()
            with open(agent.log_path(name, shard), "a") as handle:
                handle.write(marker + 'error\n')
            return 0, ""
        for responder, timeout in ((fail, 1), (lambda *args: (0, ""), 0)):
            with mock.patch.object(agent, "is_running", return_value=True), mock.patch.object(agent, "stuff", side_effect=responder), mock.patch.object(agent, "SAVE_COMPLETION_TIMEOUT", timeout):
                with self.assertRaises(agent.AgentError):
                    agent.op_backups_create({"name": "1", "mode": "save", "fileName": "test"}, self.ctx())
            self.assertEqual(agent.list_backup_files(), [])

    def test_stopped_room_cannot_be_saved(self):
        with mock.patch.object(agent, "is_running", return_value=False), mock.patch.object(agent, "stuff") as stuff:
            with self.assertRaises(agent.AgentError):
                agent.op_server_save({"name": "1", "wait": True}, self.ctx())
            stuff.assert_not_called()

    def test_completion_waits_for_delayed_caves_and_handles_log_rotation(self):
        timers = []
        def respond(name, shard, command):
            if shard == "Master":
                return self.respond(name, shard, command)
            marker = re.search(r"__DSTP_SAVED_[a-f0-9]+:", command).group()
            path = agent.log_path(name, shard)
            def finish():
                os.rename(path, path + ".old")
                with open(path, "w") as handle:
                    handle.write('[00:01:02]: ' + marker + 'done\n')
            timer = threading.Timer(.04, finish)
            timers.append(timer)
            timer.start()
            return 0, ""
        before = time.monotonic()
        with mock.patch.object(agent, "is_running", return_value=True), mock.patch.object(agent, "stuff", side_effect=respond):
            result = agent.op_server_save({"name": "1", "wait": True}, self.ctx())
        for timer in timers:
            timer.join()
        self.assertGreaterEqual(time.monotonic() - before, .04)
        self.assertEqual(len(result["results"]), 2)

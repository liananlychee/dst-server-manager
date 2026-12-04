import io
import os
import subprocess
import sys
from unittest import mock

from tests.agent.test_agent import AgentTestCase, agent


class TestStorageSafety(AgentTestCase):
    def setUp(self):
        super(TestStorageSafety, self).setUp()
        # The root launcher uses the physical home directory on Linux.
        os.environ["DST_AGENT_HOME"] = os.path.realpath(self.home)
        self.make_cluster()

    def test_failed_stop_keeps_room(self):
        with mock.patch.object(agent, "is_running", return_value=True), \
                mock.patch.object(agent, "stop_shard", return_value={"stopped": False, "message": "still online"}):
            with self.assertRaisesRegex(agent.AgentError, "still online"):
                agent.op_clusters_delete({"name": "1", "confirm": "1"}, self.ctx())
        self.assertTrue(os.path.isfile(os.path.join(agent.cluster_dir("1"), "cluster.ini")))

    def test_failed_backup_keeps_room(self):
        with mock.patch.object(agent, "backup_cluster", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                agent.op_clusters_delete({"name": "1", "confirm": "1", "backup": True}, self.ctx())
        self.assertTrue(os.path.isdir(agent.cluster_dir("1")))

    def snapshot(self, shard, slot):
        base = os.path.join(agent.shard_dir("1", shard), "save", "session", "WORLD", "%010d" % slot)
        for suffix in ("", ".meta"):
            agent.write_atomic(base + suffix, "snapshot")
        return base

    def test_offline_rollback_validates_both_worlds_before_removal(self):
        self.snapshot("Master", 1)
        latest = self.snapshot("Master", 2)
        self.snapshot("Caves", 1)
        params = {"name": "1", "shards": ["Master", "Caves"], "count": 1}
        with self.assertRaises(agent.AgentError) as raised:
            agent.op_saves_rollback(params, self.ctx())
        self.assertEqual(raised.exception.code, "last_snapshot")
        self.assertTrue(os.path.isfile(latest))
        self.snapshot("Caves", 2)
        result = agent.op_saves_rollback(params, self.ctx())
        self.assertEqual(result["removed"], 4)
        for shard in params["shards"]:
            self.assertEqual([slot["slot"] for slot in result["remaining"][shard]], [1])

    def test_running_export_discards_archive_when_world_changes(self):
        with mock.patch.object(agent, "is_running", return_value=True), \
                mock.patch.object(agent, "backup_save_signature", side_effect=[[], [("changed", 1)]]), \
                mock.patch.object(agent, "op_server_stop") as stop:
            with self.assertRaises(agent.AgentError):
                agent.op_backups_create({"name": "1", "stopFirst": False}, self.ctx())
        stop.assert_not_called()
        self.assertEqual(agent.list_backup_files(), [])

    def test_scheduled_backup_saves_running_room_without_stopping(self):
        with mock.patch.object(agent, "is_running", return_value=True), \
                mock.patch.object(agent, "save_cluster_and_wait") as save, \
                mock.patch.object(agent, "op_server_stop") as stop:
            result = agent.run_cron_action("backup", "1", ["Master"])
        self.assertTrue(result["ok"], result)
        self.assertTrue(os.path.isfile(result["result"]["path"]))
        save.assert_called_once()
        stop.assert_not_called()

    def test_character_reset_reports_command_error_after_online_backup(self):
        with mock.patch.object(agent, "is_running", return_value=True), \
                mock.patch.object(agent, "op_backups_create") as backup, \
                mock.patch.object(agent, "stuff", return_value=(1, "closed session")):
            with self.assertRaisesRegex(agent.AgentError, "closed session"):
                agent.op_characters_resetOnline({"name": "1", "userid": "KU_test", "confirm": "KU_test"}, self.ctx())
        self.assertEqual(backup.call_args[0][0]["mode"], "save")

    def test_legacy_backup_stream_supports_both_directories(self):
        filename = "DST_1_manual_20260101-010101.tar.gz"
        for directory in (agent.home_dir(), agent.data_dir()):
            os.makedirs(directory, exist_ok=True)
            path = os.path.join(directory, filename)
            with open(path, "wb") as handle:
                handle.write(b"old archive")
            output = io.BytesIO()
            agent.stream_legacy_backup(filename, output)
            self.assertEqual(output.getvalue(), b"old archive")
            os.link(path, path + ".link")
            with self.assertRaises(agent.AgentError):
                agent.stream_legacy_backup(filename, io.BytesIO())
            os.unlink(path)
            os.symlink(path + ".link", path)
            with self.assertRaises(agent.AgentError):
                agent.stream_legacy_backup(filename, io.BytesIO())
            os.unlink(path)
            os.unlink(path + ".link")

    def test_ini_preserves_password_and_room_name(self):
        values = agent.Ini.parse("[NETWORK]\ncluster_password = 0007\ncluster_name = false\n").flat()
        self.assertEqual(values["NETWORK.cluster_password"], "0007")
        self.assertEqual(values["NETWORK.cluster_name"], "false")

    def test_separate_clients_do_not_overwrite_mod_changes(self):
        worker = """
import sys, time
import dst_agent as agent
read = agent.read_mod_entries
def slow_read(*args):
    result = read(*args)
    time.sleep(0.2)
    return result
agent.read_mod_entries = slow_read
agent.op_mods_set({"name": "1", "ids": [sys.argv[1]], "action": "add", "shards": ["Master"]},
                  agent.Ctx(lambda event: None, 0))
"""
        env = dict(os.environ, PYTHONPATH=os.path.dirname(agent.__file__))
        workers = [subprocess.Popen([sys.executable, "-c", worker, mod], env=env) for mod in ("101", "102")]
        self.assertEqual([worker.wait(timeout=10) for worker in workers], [0, 0])
        entries, error = agent.read_mod_entries("1", "Master")
        self.assertFalse(error)
        self.assertEqual(set(entries), {"101", "102"})

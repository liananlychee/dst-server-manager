# -*- coding: utf-8 -*-
import hashlib
import os
import threading
import time
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestDiskCleanup(AgentTestCase):
    def setUp(self):
        super().setUp()
        agent.DISK_PLANS.clear()
        self.process = {"open": set(), "downloadsBusy": False, "unknown": False}
        patch = mock.patch.object(agent, "cleanup_process_state", side_effect=lambda: self.process)
        patch.start()
        self.addCleanup(patch.stop)
        self.make_cluster()

    def put(self, relative, data=b"x" * 8192, days=20):
        path = os.path.join(self.home, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(data.encode("utf-8") if isinstance(data, str) else data)
        timestamp = time.time() - days * 86400
        os.utime(path, (timestamp, timestamp))
        return path

    def log(self, filename="server_log_2020-01-01-00-00-00.txt", **kwargs):
        return self.put(".klei/DST_1/Cluster_1/Master/backup/server_log/" + filename, **kwargs)

    def scan(self, days=7):
        return agent.op_disk_scan({"days": days}, self.ctx())

    def clean(self, plan, groups=None):
        return agent.op_disk_clean({"token": plan["token"], "groups": groups or ["logs", "dumps", "downloads"],
                                    "confirm": u"释放磁盘空间"}, self.ctx())

    def test_only_recognized_old_junk_is_selected_and_scan_is_readonly(self):
        old = self.log()
        self.log("server_log_2020-02-02-00-00-00.txt", days=1)
        header = bytearray(32)
        header[:4] = b"\x7fELF"
        header[5] = 1
        header[16] = 4
        core = self.put("Steam/steamapps/common/Don't Starve Together Dedicated Server/bin64/core.dontstarve.42", bytes(header))
        game = os.path.relpath(agent.dst_root(), self.home)
        dump = self.put(game + "/bin64/dumps/old.dmp", b"MDMP" + b"x" * 32)
        temp = self.put("Steam/steamapps/downloading/343050/old.part")
        self.put(game + "/bin64/core.43", b"not a crash dump")
        self.put(game + "/bin64/game.dmp", b"not a crash dump")
        protected = [
            ".klei/DST_1/Cluster_1/Master/server_log.txt",
            ".klei/DST_1/Cluster_1/Master/save/session/WORLD/00001",
            ".klei/DST_1/Cluster_1/Master/backup/server_log/notes.txt",
            ".klei/DST_1/Cluster_1/Master/backup/server_log/server_log_2020-01-01.txt.bak",
            ".klei/backups/old.tar.gz", ".dst-panel/saves-before-clear-1/old.txt",
            game + "/data/databundles/scripts.zip", game + "/mods/workshop-42/modinfo.lua",
            game + "/ugc_mods/Cluster_1/Master/content/322330/42/modmain.lua",
            "Steam/steamapps/downloading/999999/unrelated.part",
        ]
        for path in protected:
            self.put(path)
        lock = os.path.join(agent.panel_dir(), "disk-maintenance.lock")
        os.unlink(lock)  # 创建房间持有互斥锁；扫描自身仍应完全只读。
        before = os.stat(old)
        plan = self.scan()
        self.assertEqual({item["path"][2:] for item in plan["files"]}, {os.path.relpath(path, self.home) for path in (old, core, dump, temp)})
        self.assertEqual(os.stat(old).st_mtime_ns, before.st_mtime_ns)
        self.assertFalse(os.path.exists(lock))
        result = self.clean(plan)
        self.assertEqual(result["removed"], 4)
        self.assertGreater(result["bytes"], 0)
        for path in protected:
            self.assertTrue(os.path.isfile(os.path.join(self.home, path)), path)

    def test_history_nicknames_aliases_and_shards_survive_log_cleanup(self):
        self.log(data=u"Client authenticated: (KU_123) 旧昵称\n")
        cave = self.put(".klei/DST_1/Cluster_1/Caves/backup/server_chat_log/server_chat_log_2020-01-01.txt",
                        data=u"[Say] (KU_123) 新昵称: hello\n", days=19)
        before = agent.op_players_history({"name": "1"}, self.ctx())["players"]
        result = self.clean(self.scan(), ["logs"])
        self.assertEqual(result["historyArchived"], ["1"])
        self.assertFalse(os.path.exists(cave))
        self.assertEqual(agent.op_players_history({"name": "1"}, self.ctx())["players"], before)
        self.assertEqual(agent.op_players_history({"name": "1"}, self.ctx())["sources"], 0)

    def test_current_lists_configuration_and_backups_are_unchanged(self):
        self.log()
        paths = [os.path.join(agent.cluster_dir("1"), filename) for filename in ("cluster.ini", "cluster_token.txt", "adminlist.txt", "whitelist.txt", "blocklist.txt")]
        before = {path: hashlib.sha256(agent.read_text(path).encode()).hexdigest() for path in paths}
        self.clean(self.scan(), ["logs"])
        self.assertEqual({path: hashlib.sha256(agent.read_text(path).encode()).hexdigest() for path in paths}, before)

    def test_confirmation_bad_inputs_expiry_and_replay_are_rejected(self):
        path = self.log()
        for days in (0, -1, "7", True, 2):
            with self.assertRaises(agent.AgentError):
                self.scan(days)
        plan = self.scan()
        for params in ({"token": plan["token"], "groups": ["logs"]},
                       {"token": plan["token"], "groups": ["saves"], "confirm": u"释放磁盘空间"},
                       {"token": plan["token"], "groups": [{}], "confirm": u"释放磁盘空间"}):
            with self.assertRaises(agent.AgentError):
                agent.op_disk_clean(params, self.ctx())
        self.assertTrue(os.path.exists(path))
        agent.DISK_PLANS[plan["token"]]["created"] -= agent.DISK_PLAN_TTL + 1
        with self.assertRaises(agent.AgentError):
            self.clean(plan)
        self.assertTrue(os.path.exists(path))
        plan = self.scan()
        self.clean(plan)
        with self.assertRaises(agent.AgentError):
            self.clean(plan)

    def test_changed_replaced_and_new_files_are_not_deleted(self):
        changed = self.log()
        replaced = self.log("server_log_2020-02-02.txt")
        plan = self.scan()
        with open(changed, "ab") as handle:
            handle.write(b"new content")
        os.unlink(replaced)
        self.log("server_log_2020-02-02.txt", data="replacement")
        new = self.log("server_log_2020-03-03.txt")
        result = self.clean(plan)
        self.assertEqual(result["removed"], 0)
        self.assertEqual(result["skippedCount"], 2)
        for path in (changed, replaced, new):
            self.assertTrue(os.path.isfile(path))

    def test_open_files_hardlinks_and_symlinks_are_protected(self):
        opened = self.log()
        info = os.stat(opened)
        self.process["open"].add((info.st_dev, info.st_ino))
        target = self.put("important.txt")
        linked = self.log("server_log_2020-02-02.txt")
        os.unlink(linked)
        os.symlink(target, linked)
        hard = self.log("server_log_2020-03-03.txt")
        os.unlink(hard)
        os.link(target, hard)
        plan = self.scan()
        self.assertEqual(plan["count"], 0)
        self.assertEqual(plan["skipped"]["inUse"], 1)
        self.process["open"].clear()
        plan = self.scan()
        self.process["open"].add((info.st_dev, info.st_ino))
        self.assertEqual(self.clean(plan)["removed"], 0)
        self.assertTrue(os.path.isfile(target))

    def test_parent_directory_symlink_swap_is_not_followed(self):
        path = self.log()
        plan = self.scan()
        parent = os.path.dirname(path)
        os.rename(parent, parent + "-moved")
        os.symlink(parent + "-moved", parent)
        result = self.clean(plan)
        self.assertEqual(result["removed"], 0)
        self.assertEqual(result["errorCount"], 1)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.scan()["count"], 0)

    def test_download_start_after_preview_skips_cache_but_cleans_logs(self):
        self.log()
        cache = self.put("Steam/steamapps/downloading/343050/part")
        plan = self.scan()
        self.process["downloadsBusy"] = True
        result = self.clean(plan)
        self.assertEqual(result["removed"], 1)
        self.assertTrue(os.path.exists(cache))
        scan = self.scan()
        self.assertEqual(next(item for item in scan["groups"] if item["id"] == "downloads")["count"], 0)
        self.assertTrue(scan["warnings"])

    def test_incomplete_process_inspection_disables_cleanup(self):
        path = self.log()
        plan = self.scan()
        self.process["unknown"] = True
        self.assertEqual(self.scan()["count"], 0)
        with self.assertRaises(agent.AgentError):
            self.clean(plan)
        self.assertTrue(os.path.exists(path))

    def test_concurrent_update_blocks_cleanup_without_consuming_plan(self):
        self.log()
        plan = self.scan()
        acquired, release = threading.Event(), threading.Event()
        def update():
            with agent.disk_activity_lock():
                acquired.set()
                release.wait(5)
        thread = threading.Thread(target=update)
        thread.start()
        acquired.wait(2)
        try:
            with self.assertRaises(agent.AgentError):
                self.clean(plan)
            self.assertIn(plan["token"], agent.DISK_PLANS)
        finally:
            release.set()
            thread.join()
        self.assertEqual(self.clean(plan)["removed"], 1)

    def test_archive_failure_preserves_log(self):
        path = self.log()
        plan = self.scan()
        with mock.patch.object(agent, "write_atomic", side_effect=OSError("disk full")):
            result = self.clean(plan)
        self.assertEqual(result["errorCount"], 1)
        self.assertTrue(os.path.exists(path))

    def test_current_ugc_and_legacy_workshop_caches_preserve_mod_content(self):
        game = os.path.relpath(agent.dst_root(), self.home)
        temp = self.put(game + "/ugc_mods/Cluster_1/Master/temp/42/archive.zip")
        download = self.put(game + "/ugc_mods/Cluster_1/Caves/downloads/42/part")
        legacy = self.put("Steam/steamapps/workshop/downloads/322330/42/part")
        content = self.put(game + "/ugc_mods/Cluster_1/Master/content/322330/42/modmain.lua")
        manifest = self.put(game + "/ugc_mods/Cluster_1/Master/appworkshop_322330.acf")
        result = self.clean(self.scan(), ["downloads"])
        self.assertEqual(result["removed"], 3)
        for path in (temp, download, legacy):
            self.assertFalse(os.path.exists(path))
        for path in (content, manifest):
            self.assertTrue(os.path.exists(path))

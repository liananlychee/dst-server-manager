# -*- coding: utf-8 -*-
import os
import time
from unittest import mock
from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestSystemCleanup(AgentTestCase):
    def setUp(self):
        super(TestSystemCleanup, self).setUp()
        self.home = os.path.realpath(self.home)
        os.environ["DST_AGENT_HOME"] = self.home
        self.process = {"open": set(), "downloadsBusy": False, "systemBusy": False, "unknown": False}
        for target, value in (("cleanup_process_state", lambda: self.process),
                              ("cleanup_system_roots", lambda: [(os.path.join(self.home, path), group, False, None) for path, group in (("cache", "systemPackages"), ("logs", "systemLogs"), ("temp", "systemTemp"))])):
            patch = mock.patch.object(agent, target, side_effect=value)
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, path, age=20):
        path = os.path.join(self.home, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"old fixture" * 100)
        timestamp = time.time() - age * 86400
        os.utime(path, (timestamp, timestamp))
        return path

    def scan(self):
        return agent.op_disk_scan({"scope": "system", "days": 7}, self.ctx())

    def clean(self, plan, groups):
        return agent.op_disk_clean({"token": plan["token"], "groups": groups, "confirm": u"释放磁盘空间"}, self.ctx())

    def test_only_named_system_junk_is_listed_and_scopes_are_separate(self):
        expected = [self.put("cache/package.deb"), self.put("cache/package.rpm"), self.put("logs/syslog.2.gz"), self.put("logs/auth.log.1"), self.put("temp/old.tmp")]
        preserved = [self.put(p) for p in ("cache/lock", "logs/syslog", "logs/current.log", "temp/tool.py", "temp/job.sh.tmp", "temp/dst-save.tmp", "temp/data.tar.gz", "temp/folder/nested.tmp")]
        preserved.append(self.put("temp/recent.tmp", age=1))
        result = self.scan()
        self.assertEqual({f["path"] for f in result["files"]}, set(expected))
        self.assertEqual([g["id"] for g in result["groups"]], ["systemPackages", "systemLogs", "systemTemp"])
        self.assertEqual(agent.op_disk_scan({}, self.ctx())["count"], 0)
        self.assertTrue(all(os.path.exists(p) for p in expected + preserved))

    def test_only_selected_preview_files_are_deleted(self):
        cache = self.put("cache/package.deb")
        log = self.put("logs/syslog.2.gz")
        temp = self.put("temp/old.tmp")
        result = self.clean(self.scan(), ["systemPackages"])
        self.assertEqual(result["removed"], 1)
        self.assertFalse(os.path.exists(cache))
        self.assertTrue(os.path.exists(log) and os.path.exists(temp))

    def test_open_links_and_recently_accessed_temp_files_are_protected(self):
        opened = self.put("cache/open.deb")
        info = os.stat(opened)
        self.process["open"].add((info.st_dev, info.st_ino))
        target = self.put("protected")
        os.symlink(target, os.path.join(self.home, "cache", "linked.deb"))
        os.link(target, os.path.join(self.home, "cache", "hard.deb"))
        temp = self.put("temp/old.tmp")
        info = os.stat(temp)
        os.utime(temp, (time.time(), info.st_mtime))
        self.assertEqual(self.scan()["count"], 0)

    def test_package_manager_started_after_preview_skips_cache(self):
        cache = self.put("cache/package.deb")
        self.put("logs/syslog.2.gz")
        plan = self.scan()
        self.process["systemBusy"] = True
        result = self.clean(plan, ["systemPackages", "systemLogs"])
        self.assertEqual(result["removed"], 1)
        self.assertTrue(os.path.exists(cache))
        self.assertEqual(self.scan()["count"], 0)

    def test_parent_symlink_replacement_cannot_redirect_cleanup(self):
        path = self.put("cache/package.deb")
        plan = self.scan()
        folder = os.path.dirname(path)
        os.rename(folder, folder + "-moved")
        os.symlink(folder + "-moved", folder)
        self.assertEqual(self.clean(plan, ["systemPackages"])["removed"], 0)
        self.assertTrue(os.path.exists(path))

    def test_bad_scope_is_rejected(self):
        with self.assertRaises(agent.AgentError):
            agent.op_disk_scan({"scope": "/"}, self.ctx())

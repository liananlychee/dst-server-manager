# -*- coding: utf-8 -*-
import importlib.util
import os
import shutil
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("dst_root_runtime", os.path.join(os.path.dirname(__file__), "../../agent/root_runtime.py"))
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class TestRootRuntime(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="dst-root-runtime-"))
        patch = mock.patch.object(runtime, "root_home", return_value=self.home)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_deploy_validates_and_preserves_old_source(self):
        first = runtime.deploy(b"answer = 1\n")
        path = os.path.join(self.home, ".dst-panel", "dst_agent.py")
        self.assertEqual(first["home"], self.home)
        self.assertEqual(first["user"], "root")
        runtime.deploy(b"answer = 2\n")
        with open(path + ".bak", "rb") as handle:
            self.assertEqual(handle.read(), b"answer = 1\n")
        with self.assertRaises(SyntaxError):
            runtime.deploy(b"invalid python (")
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"answer = 2\n")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o700)

    def test_deploy_rejects_links_empty_and_oversized_content(self):
        with self.assertRaises(ValueError):
            runtime.deploy(b"")
        with self.assertRaises(ValueError):
            runtime.deploy(b"#" * (runtime.MAX_SOURCE + 1))
        os.symlink(self.home, os.path.join(self.home, ".dst-panel"))
        with self.assertRaises(ValueError):
            runtime.deploy(b"pass\n")

    def file(self, relative):
        path = os.path.join(self.home, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"fixture")
        return path

    def test_transfers_only_use_backup_or_prepared_upload_file(self):
        backup = self.file(".klei/backups/saved.zip")
        upload = self.file(".dst-panel/uploads/" + "a" * 32 + ".zip")
        self.assertEqual(runtime.transfer_path(backup), backup)
        self.assertEqual(runtime.transfer_path(upload, True), upload)
        for path, writing in ((backup, True), (upload, False), (self.file("private"), False),
                              (self.file(".dst-panel/uploads/wrong.zip"), True)):
            with self.assertRaises(ValueError):
                runtime.transfer_path(path, writing)

    def test_transfer_rejects_symlinks_and_hardlinks(self):
        target = self.file(".klei/backups/file.zip")
        link = os.path.join(self.home, ".klei/backups/link.zip")
        os.symlink(target, link)
        with self.assertRaises(ValueError):
            runtime.transfer_path(link)
        os.unlink(link)
        os.link(target, link)
        with self.assertRaises(ValueError):
            runtime.transfer_path(target)

    def test_environment_always_uses_root_and_clears_user_overrides(self):
        current = os.getcwd()
        self.addCleanup(os.chdir, current)
        mask = os.umask(0o022)
        self.addCleanup(os.umask, mask)
        with mock.patch.object(runtime.os, "geteuid", return_value=0), mock.patch.dict(os.environ, {"HOME": "/wrong", "USER": "muxue", "DST_AGENT_HOME": "/wrong", "PYTHONPATH": "/tmp/untrusted", "LD_PRELOAD": "/tmp/injected"}):
            runtime.prepare_environment()
            self.assertEqual(os.getcwd(), self.home)
            self.assertEqual(os.environ["HOME"], self.home)
            self.assertEqual(os.environ["USER"], "root")
            for name in ("DST_AGENT_HOME", "PYTHONPATH", "LD_PRELOAD"):
                self.assertNotIn(name, os.environ)

    def test_normal_user_cannot_run_root_entry(self):
        with mock.patch.object(runtime.os, "geteuid", return_value=1000):
            with self.assertRaises(ValueError):
                runtime.prepare_environment()

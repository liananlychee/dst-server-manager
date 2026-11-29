# -*- coding: utf-8 -*-
import io
import json
import os
import shutil
import stat
import tarfile
import zipfile
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestSaveArchives(AgentTestCase):
    def setUp(self):
        super(TestSaveArchives, self).setUp()
        agent.UPLOAD_TICKETS.clear()
        self.make_cluster()

    def package(self, entries, zipped=True):
        output = io.BytesIO()
        if zipped:
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, content in entries.items(): archive.writestr(name, content)
        else:
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                for name, content in entries.items():
                    body = content.encode("utf8")
                    info = tarfile.TarInfo(name); info.size = len(body)
                    archive.addfile(info, io.BytesIO(body))
        return output.getvalue()

    def upload(self, content, name="1", extension=".zip"):
        ticket = agent.op_backups_uploadPrepare({"name": name, "sizeBytes": len(content), "extension": extension}, self.ctx())
        with open(ticket["path"], "wb") as handle: handle.write(content)
        result = agent.op_backups_uploadCommit({"ticket": ticket["ticket"]}, self.ctx())
        return result

    def test_zip_upload_does_not_change_world_then_restore_preserves_target_settings(self):
        root = agent.cluster_dir("1")
        before = agent.read_text(os.path.join(root, "cluster.ini"))
        server = agent.read_text(os.path.join(root, "Master", "server.ini"))
        agent.write_atomic(os.path.join(root, "cluster_token.txt"), "target-token")
        agent.write_atomic(os.path.join(root, "adminlist.txt"), "KU_owner\n")
        agent.write_atomic(os.path.join(root, "Master", "save", "old"), "old-world")
        agent.write_atomic(os.path.join(root, "Caves", "save", "keep"), "keep-caves")
        content = self.package({"Desktop/User/Cluster_1/Master/save/session/new": "new-world",
                                "Desktop/User/Cluster_1/Master/server.ini": "source-port",
                                "Desktop/User/Cluster_1/cluster.ini": "source-room",
                                "Desktop/User/Cluster_1/cluster_token.txt": "source-token",
                                "Desktop/User/Cluster_1/adminlist.txt": "KU_unwanted"})
        uploaded = self.upload(content)
        self.assertEqual(agent.read_text(os.path.join(root, "Master", "save", "old")), "old-world")
        self.assertEqual(uploaded["shards"], ["Master"])
        self.assertTrue(agent.op_backups_list({}, self.ctx())["backups"][0]["uploaded"])
        result = agent.op_backups_restore({"file": uploaded["file"]}, self.ctx())
        self.assertEqual(agent.read_text(os.path.join(root, "Master", "save", "session", "new")), "new-world")
        self.assertEqual(agent.read_text(os.path.join(root, "Caves", "save", "keep")), "keep-caves")
        self.assertEqual(agent.read_text(os.path.join(root, "Master", "server.ini")), server)
        self.assertEqual(agent.read_text(os.path.join(root, "cluster.ini")), before)
        self.assertEqual(agent.read_text(os.path.join(root, "cluster_token.txt")), "target-token")
        self.assertEqual(agent.read_text(os.path.join(root, "adminlist.txt")), "KU_owner\n")
        self.assertEqual(agent.read_text(os.path.join(result["recoveryPath"], "Cluster_1", "Master", "save", "old")), "old-world")

    def test_tar_backup_and_direct_world_layout_supported(self):
        for zipped, prefix in [(False, "DST_1/Cluster_1/"), (True, ""), (True, "Cluster_1/")]:
            uploaded = self.upload(self.package({prefix + "Master/save/session/world": "saved"}, zipped), extension=".zip" if zipped else ".tar.gz")
            agent.op_backups_restore({"file": uploaded["file"]}, self.ctx())
            self.assertEqual(agent.read_text(os.path.join(agent.shard_dir("1", "Master"), "save", "session", "world")), "saved")

    def test_uploaded_backup_accepts_game_rewritten_world_header_without_reencoding(self):
        raw = 'KLEI     1 return {override_enabled=true,overrides={day="longday"}}'
        uploaded = self.upload(self.package({"Master/save/session/world": "saved-world",
                                            "Master/worldgenoverride.lua": raw}))
        agent.op_backups_restore({"file": uploaded["file"]}, self.ctx())
        path = os.path.join(agent.shard_dir("1", "Master"), "worldgenoverride.lua")
        self.assertEqual(agent.read_text(path), raw)
        self.assertEqual(agent.op_cluster_world_get({"name": "1", "shards": ["Master"]}, self.ctx())["worlds"]["Master"]["overrides"]["day"], "longday")

    def test_underscored_target_and_original_backup_compatibility(self):
        self.make_cluster("slot_2")
        uploaded = self.upload(self.package({"Master/save/world": "data"}), name="slot_2")
        self.assertEqual(agent.checked_backup(uploaded["file"])["cluster"], "slot_2")
        shutil.rmtree(os.path.join(agent.klei_dir(), "DST_slot_2"))
        self.assertEqual(agent.checked_backup(uploaded["file"])["cluster"], "slot_2")
        self.assertTrue(agent.checked_backup(uploaded["file"])["uploaded"])
        created = agent.op_backups_create({"name": "1", "stopFirst": False}, self.ctx())
        agent.op_backups_restore({"file": created["file"]}, self.ctx())
        self.assertTrue(os.path.isfile(os.path.join(agent.cluster_dir("1"), "cluster.ini")))

    def test_bad_archives_are_rejected_before_stopping_worlds(self):
        cases = [{"../outside": "bad", "Master/save/world": "data"},
                 {"/absolute": "bad", "Master/save/world": "data"},
                 {"C:\\escape": "bad", "Master/save/world": "data"},
                 {"one/Cluster_1/Master/save/world": "a", "two/Cluster_1/Master/save/world": "b"},
                 {"Master/save": "file", "Master/save/world": "conflict"}, {"README.txt": "not a save"}]
        before = agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini"))
        os.makedirs(agent.backups_dir(), exist_ok=True)
        for index, entries in enumerate(cases):
            filename = "DST_1_uploaded-bad_%d.zip" % index
            with open(os.path.join(agent.backups_dir(), filename), "wb") as handle: handle.write(self.package(entries))
            with mock.patch.object(agent, "stop_shard") as stop, self.assertRaises(agent.AgentError):
                agent.op_backups_restore({"file": filename}, self.ctx())
            stop.assert_not_called()
        self.assertEqual(agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini")), before)

    def test_symlinks_hardlinks_and_special_files_rejected(self):
        path = os.path.join(self.home, "link.zip")
        with zipfile.ZipFile(path, "w") as archive:
            link = zipfile.ZipInfo("Master/save/link"); link.create_system = 3; link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "/etc/passwd")
        with self.assertRaises(agent.AgentError):
            with agent.open_save_archive(path): pass
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE):
            with tarfile.open(path, "w:gz") as archive:
                info = tarfile.TarInfo("Master/save/link"); info.type = kind; info.linkname = "/etc/passwd"
                archive.addfile(info)
            with self.assertRaises(agent.AgentError):
                with agent.open_save_archive(path): pass

    def test_incomplete_upload_limits_and_discard(self):
        with self.assertRaises(agent.AgentError):
            agent.op_backups_uploadPrepare({"name": "1", "sizeBytes": agent.MAX_UPLOAD_BYTES + 1, "extension": ".zip"}, self.ctx())
        ticket = agent.op_backups_uploadPrepare({"name": "1", "sizeBytes": 10, "extension": ".zip"}, self.ctx())
        with self.assertRaises(agent.AgentError): agent.op_backups_uploadCommit({"ticket": ticket["ticket"]}, self.ctx())
        agent.op_backups_uploadDiscard({"ticket": ticket["ticket"]}, self.ctx())
        self.assertFalse(os.path.exists(ticket["path"]))
        with self.assertRaises(agent.AgentError): agent.op_backups_downloadInfo({"file": "../../secret"}, self.ctx())

    def test_expansion_limit_and_insufficient_disk_leave_target_untouched(self):
        uploaded = self.upload(self.package({"Master/save/world": "x" * 1000}))
        path = agent.checked_backup(uploaded["file"])["path"]
        with mock.patch.object(agent, "MAX_UNPACK_BYTES", 10), self.assertRaises(agent.AgentError):
            with agent.open_save_archive(path): pass
        with mock.patch.object(agent.shutil, "disk_usage", return_value=type("Disk", (), {"free": 0})()), \
                mock.patch.object(agent, "stop_shard") as stop, self.assertRaises(agent.AgentError):
            agent.op_backups_restore({"file": uploaded["file"]}, self.ctx())
        stop.assert_not_called()
        self.assertTrue(os.path.isdir(agent.cluster_dir("1")))

    def test_failed_atomic_install_rolls_original_back(self):
        uploaded = self.upload(self.package({"Master/save/world": "new"}))
        marker = os.path.join(agent.shard_dir("1", "Master"), "save", "old")
        agent.write_atomic(marker, "original")
        rename = os.rename
        def fail_install(source, destination):
            if os.path.basename(source).startswith(".dst-restore-"): raise OSError("simulated disk error")
            return rename(source, destination)
        with mock.patch.object(agent.os, "rename", side_effect=fail_install), self.assertRaises(OSError):
            agent.op_backups_restore({"file": uploaded["file"]}, self.ctx())
        self.assertEqual(agent.read_text(marker), "original")
        self.assertFalse(any(name.startswith(".dst-restore-") for name in os.listdir(agent.klei_dir())))

    def test_imported_lua_rejected_before_stop_when_invalid(self):
        uploaded = self.upload(self.package({"Master/save/world": "save", "Master/modoverrides.lua": "bad lua"}))
        with mock.patch.object(agent, "validate_lua", side_effect=agent.AgentError("invalid Lua")), \
                mock.patch.object(agent, "stop_shard") as stop, self.assertRaises(agent.AgentError):
            agent.op_backups_restore({"file": uploaded["file"]}, self.ctx())
        stop.assert_not_called()
        self.assertTrue(os.path.isdir(agent.cluster_dir("1")))

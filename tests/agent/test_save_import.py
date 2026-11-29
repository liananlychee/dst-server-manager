# -*- coding: utf-8 -*-
import io
import os
import shutil
import tarfile
import zipfile
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestSaveImport(AgentTestCase):
    def setUp(self):
        super(TestSaveImport, self).setUp()
        agent.UPLOAD_TICKETS.clear()

    def entries(self, caves=True):
        result = {
            "cluster.ini": agent.CLUSTER_INI_TEMPLATE.format(name=u"原来的月之森").replace("max_players = 6", "max_players = 12"),
            "cluster_token.txt": "original-token",
            "adminlist.txt": "KU_original\n",
            "whitelist.txt": "KU_friend\n",
            "blocklist.txt": "KU_blocked\n",
        }
        for shard in (agent.SHARDS if caves else ["Master"]):
            template = agent.MASTER_INI_TEMPLATE if shard == "Master" else agent.CAVES_INI_TEMPLATE
            server = agent.Ini.parse(template.format(port=10999 if shard == "Master" else 10998))
            server.apply_patch({"STEAM.master_server_port": 27016 if shard == "Master" else 27017,
                                "STEAM.authentication_port": 8766 if shard == "Master" else 8767})
            result.update({shard + "/server.ini": server.dump(),
                           shard + "/leveldataoverride.lua": 'return { id="ORIGINAL", name="Original", desc="Saved", location="%s", overrides={day="longday", autumn="verylong"} }\n' % ("forest" if shard == "Master" else "cave"),
                           shard + "/modoverrides.lua": 'return { ["workshop-123456"]={ enabled=true, configuration_options={custom="keep"} }, ["workshop-654321"]={enabled=false} }\n',
                           shard + "/save/shardindex": "KLEI 1 saved shard index " + shard,
                           shard + "/save/session/ABCDEF0123456789/0000000030": "KLEI 1 original world " + shard,
                           shard + "/save/session/ABCDEF0123456789/0000000030.meta": "original metadata",
                           shard + "/save/session/ABCDEF0123456789/PLAYER/0000000008": "original character inventory"})
        return result

    def package(self, entries, zipped=True):
        output = io.BytesIO()
        if zipped:
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, content in entries.items():
                    archive.writestr("Desktop/Cluster_1/" + name, content)
                archive.writestr("__MACOSX/._Cluster_1", "metadata")
        else:
            with tarfile.open(fileobj=output, mode="w:gz") as archive:
                for name, content in entries.items():
                    body = content.encode("utf8") if isinstance(content, str) else content
                    info = tarfile.TarInfo("DST_source/Cluster_1/" + name)
                    info.size = len(body)
                    archive.addfile(info, io.BytesIO(body))
        return output.getvalue()

    def prepare(self, entries=None, zipped=True):
        content = self.package(self.entries() if entries is None else entries, zipped)
        ticket = agent.op_backups_uploadPrepare({"createNew": True, "sourceName": u"月之森.zip", "sizeBytes": len(content),
                                                "extension": ".zip" if zipped else ".tar.gz"}, self.ctx())
        with open(ticket["path"], "wb") as handle:
            handle.write(content)
        return ticket

    def commit(self, ticket):
        return agent.op_backups_uploadCommit({"ticket": ticket["ticket"]}, self.ctx())

    def assert_clean(self):
        self.assertFalse(any(name.startswith(".dst-import-") for name in os.listdir(agent.klei_dir())))

    def test_empty_server_upload_preserves_complete_archive_without_starting(self):
        entries = self.entries()
        ticket = self.prepare(entries)
        with mock.patch.object(agent, "stop_shard") as stop, mock.patch.object(agent, "start_shard") as start:
            result = self.commit(ticket)
        stop.assert_not_called()
        start.assert_not_called()
        self.assertEqual(result["cluster"], "1")
        self.assertEqual(result["displayName"], u"原来的月之森")
        self.assertEqual(result["savedSnapshots"], {"Master": 1, "Caves": 1})
        self.assertEqual(result["portChanges"], [])
        self.assertEqual(result["warnings"], [])
        for name, content in entries.items():
            with open(os.path.join(agent.cluster_dir("1"), name), "rb") as handle:
                self.assertEqual(handle.read(), content.encode("utf8"), name)
        self.assertFalse(os.path.exists(ticket["path"]))
        self.assertNotIn(ticket["ticket"], agent.UPLOAD_TICKETS)
        self.assert_clean()

    def test_game_rewritten_world_headers_import_without_changing_saved_bytes(self):
        entries = self.entries()
        for shard in agent.SHARDS:
            entries[shard + "/leveldataoverride.lua"] = "KLEI     1 " + entries[shard + "/leveldataoverride.lua"]
            entries[shard + "/worldgenoverride.lua"] = 'KLEI     1 return {override_enabled=true,overrides={day="longday"}}'
        with mock.patch.object(agent, "start_shard") as start, mock.patch.object(agent, "stop_shard") as stop:
            result = self.commit(self.prepare(entries))
        start.assert_not_called()
        stop.assert_not_called()
        for name, original in entries.items():
            with open(os.path.join(agent.cluster_dir(result["cluster"]), name), "rb") as handle:
                self.assertEqual(handle.read(), original.encode("utf8"), name)
        worlds = agent.op_cluster_world_get({"name": result["cluster"]}, self.ctx())["worlds"]
        self.assertEqual(worlds["Master"]["overrides"]["day"], "longday")

    def test_existing_rooms_untouched_and_conflicting_ports_reassigned(self):
        self.make_cluster("1")
        before = {}
        for root, _dirs, files in os.walk(agent.cluster_dir("1")):
            for name in files:
                path = os.path.join(root, name)
                with open(path, "rb") as handle:
                    before[path] = handle.read()
        taken = agent.used_ports()
        with mock.patch.object(agent, "stop_shard") as stop:
            result = self.commit(self.prepare())
        stop.assert_not_called()
        self.assertEqual(result["cluster"], "2")
        self.assertTrue(result["portChanges"])
        for change in result["portChanges"]:
            self.assertNotIn(change["value"], taken)
            self.assertIn(change["field"], ("SHARD.master_port", "NETWORK.server_port", "STEAM.master_server_port", "STEAM.authentication_port"))
        self.assertEqual(len(agent.used_ports()), len(taken) + 7)
        for path, content in before.items():
            with open(path, "rb") as handle:
                self.assertEqual(handle.read(), content)
        ini = agent.load_ini(os.path.join(agent.cluster_dir("2"), "cluster.ini"))
        original = agent.Ini.parse(self.entries()["cluster.ini"])
        for section in ("NETWORK", "GAMEPLAY", "MISC"):
            self.assertEqual(ini.typed().get(section), original.typed().get(section))

    def test_tar_master_only_does_not_add_caves(self):
        result = self.commit(self.prepare(self.entries(caves=False), zipped=False))
        self.assertEqual(result["shards"], ["Master"])
        agent.ensure_cluster_files(result["cluster"])
        self.assertFalse(os.path.exists(agent.shard_dir(result["cluster"], "Caves")))

    def test_missing_external_world_config_does_not_insert_default_over_progress(self):
        entries = self.entries(caves=False)
        del entries["Master/leveldataoverride.lua"]
        result = self.commit(self.prepare(entries))
        self.assertTrue(result["warnings"])
        agent.ensure_cluster_files(result["cluster"])
        agent.prepare_world_settings(result["cluster"], "Master", self.ctx())
        self.assertFalse(os.path.exists(os.path.join(agent.shard_dir(result["cluster"], "Master"), "worldgenoverride.lua")))

    def test_incomplete_progress_never_creates_new_slot(self):
        for missing in ("Master/save/shardindex", "Master/save/session/ABCDEF0123456789/0000000030"):
            entries = self.entries()
            del entries[missing]
            ticket = self.prepare(entries)
            with self.assertRaises(agent.AgentError):
                self.commit(ticket)
            self.assertEqual(agent.cluster_names(), [])
            agent.op_backups_uploadDiscard({"ticket": ticket["ticket"]}, self.ctx())
        self.assert_clean()

    def test_invalid_lua_or_encoding_never_creates_room(self):
        for bad in ("not valid lua", b"\xffinvalid"):
            entries = self.entries()
            entries["Master/leveldataoverride.lua"] = bad
            ticket = self.prepare(entries)
            with self.assertRaises(agent.AgentError):
                self.commit(ticket)
            self.assertEqual(agent.cluster_names(), [])
            self.assert_clean()

    def test_old_uploaded_package_imports_new_slot_and_retains_archive(self):
        self.make_cluster()
        os.makedirs(agent.backups_dir(), exist_ok=True)
        filename = "DST_1_uploaded-aabbccdd_20261128-170000.zip"
        path = os.path.join(agent.backups_dir(), filename)
        content = self.package(self.entries())
        with open(path, "wb") as handle:
            handle.write(content)
        result = agent.op_backups_import({"file": filename}, self.ctx())
        self.assertEqual(result["cluster"], "2")
        self.assertEqual(result["sourceFile"], filename)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), content)

    def test_install_failure_cleans_reservation_and_stage(self):
        self.make_cluster()
        ticket = self.prepare()
        with mock.patch.object(agent.os, "rename", side_effect=OSError("disk error")), self.assertRaises(agent.AgentError):
            self.commit(ticket)
        self.assertEqual(agent.cluster_names(), ["1"])
        self.assert_clean()

    def test_disk_full_preserves_rooms_and_upload_for_retry(self):
        self.make_cluster()
        ticket = self.prepare()
        with mock.patch.object(agent.shutil, "disk_usage", return_value=type("Disk", (), {"free": 0})()), self.assertRaises(agent.AgentError):
            self.commit(ticket)
        self.assertTrue(os.path.exists(ticket["path"]))
        self.assertEqual(agent.cluster_names(), ["1"])
        self.assert_clean()

    def test_discard_during_import_rejected_and_double_commit_does_not_duplicate(self):
        ticket = self.prepare()
        original = agent.import_new_save
        def importing(*args, **kwargs):
            with self.assertRaises(agent.AgentError) as error:
                agent.op_backups_uploadDiscard({"ticket": ticket["ticket"]}, self.ctx())
            self.assertEqual(error.exception.code, "busy")
            return original(*args, **kwargs)
        with mock.patch.object(agent, "import_new_save", side_effect=importing):
            self.commit(ticket)
        with self.assertRaises(agent.AgentError):
            self.commit(ticket)
        self.assertEqual(agent.cluster_names(), ["1"])

    def test_occupied_numeric_slot_symlink_is_skipped(self):
        os.makedirs(agent.klei_dir(), exist_ok=True)
        os.symlink(self.home, os.path.join(agent.klei_dir(), "DST_1"))
        result = self.commit(self.prepare())
        self.assertEqual(result["cluster"], "2")

    def test_missing_target_parameter_also_uses_new_slot(self):
        content = self.package(self.entries())
        ticket = agent.op_backups_uploadPrepare({"sizeBytes": len(content), "extension": ".zip"}, self.ctx())
        with open(ticket["path"], "wb") as handle:
            handle.write(content)
        self.assertEqual(self.commit(ticket)["cluster"], "1")

    def test_recovery_copies_are_retained_without_listing_as_rooms(self):
        self.make_cluster()
        recovery = os.path.join(agent.klei_dir(), "DST_1.prerestore-20261128180114-8cf5c0")
        shutil.copytree(os.path.dirname(agent.cluster_dir("1")), recovery)
        self.assertEqual(agent.cluster_names(), ["1"])
        self.assertTrue(os.path.isfile(os.path.join(recovery, "Cluster_1", "cluster.ini")))

    def test_non_utf8_lua_option_keys_preserved_as_original_bytes(self):
        entries = self.entries()
        raw = b'return { ["workshop-123456"]={enabled=true, configuration_options={["\xc4\xbf\xa1\xc6\x81\xaf"]=0}} }\n'
        entries["Master/modoverrides.lua"] = raw
        result = self.commit(self.prepare(entries))
        with open(os.path.join(agent.shard_dir(result["cluster"], "Master"), "modoverrides.lua"), "rb") as handle:
            self.assertEqual(handle.read(), raw)

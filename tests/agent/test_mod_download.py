import io
import json
import os
import stat
import zipfile
from unittest import mock

from tests.agent.test_agent import AgentTestCase, agent


class TestModDownload(AgentTestCase):
    def setUp(self):
        super(TestModDownload, self).setUp()
        self.make_cluster(caves=False)
        agent.op_mods_set({"name": "1", "ids": ["123"], "action": "add"}, self.ctx())

    def package(self, files=None):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, data in (files or {"modinfo.lua": 'name="fixture"', "modmain.lua": "return"}).items():
                archive.writestr(name, data)
        return output.getvalue()

    def responses(self, package, **changes):
        item = {"result": 1, "publishedfileid": "123", "consumer_app_id": 322330,
                "file_size": str(len(package)), "file_url": "https://cdn.steamusercontent.com/ugc/fixture/"}
        item.update(changes)
        return [io.BytesIO(json.dumps({"response": {"publishedfiledetails": [item]}}).encode()), io.BytesIO(package)]

    def download(self, output="update complete"):
        ctx = self.ctx()
        with mock.patch.object(agent, "server_binary", return_value=(self.home, "fake-dst")), \
                mock.patch.object(ctx, "run", return_value=(0, output)):
            return agent.op_mods_download({"name": "1", "shards": ["Master"]}, ctx)

    def test_native_zero_exit_with_timeout_recovers_old_mod_from_official_file(self):
        path = os.path.join(agent.shard_dir("1", "Master"), "modoverrides.lua")
        before = agent.read_text(path)
        with mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(self.package())):
            result = self.download("[Workshop] OnDownloadPublishedFile [16] 123\nDownloadServerMods timed out")
        self.assertEqual(result["results"], [{"shard": "Master", "code": 0}])
        self.assertTrue(agent.mod_download_installed("123", "Master"))
        self.assertEqual(agent.read_text(path), before)

    def test_client_metadata_skips_unreachable_steam_api(self):
        package = self.package()
        item = json.loads(self.responses(package)[0].getvalue())["response"]["publishedfiledetails"][0]
        with mock.patch.object(agent.urllib.request, "urlopen", return_value=io.BytesIO(package)) as fetch:
            self.assertTrue(agent.download_legacy_mod("123", self.ctx(), item))
        fetch.assert_called_once_with(item["file_url"], timeout=60)

    def test_download_entry_passes_client_metadata_to_recovery(self):
        metadata = {"123": {"publishedfileid": "123"}}
        ctx = self.ctx()
        with mock.patch.object(agent, "server_binary", return_value=(self.home, "fake-dst")), \
                mock.patch.object(ctx, "run", return_value=(0, "[Workshop] OnDownloadPublishedFile [16] 123")), \
                mock.patch.object(agent, "download_legacy_mod", return_value=True) as recover:
            agent.op_mods_download({"name": "1", "shards": ["Master"], "legacyDetails": metadata}, ctx)
        recover.assert_called_once_with("123", ctx, metadata["123"])

    def test_missing_files_fail_even_when_native_claims_success(self):
        with mock.patch.object(agent, "download_legacy_mod", return_value=False):
            with self.assertRaisesRegex(agent.AgentError, "123"):
                self.download()

    def test_failed_update_is_reported_even_with_previously_installed_files(self):
        agent.write_atomic(os.path.join(agent.dst_root(), "mods", "workshop-123", "modinfo.lua"), "old")
        with mock.patch.object(agent, "download_legacy_mod", return_value=False):
            with self.assertRaisesRegex(agent.AgentError, "Steam.*123"):
                self.download("[Workshop] OnDownloadPublishedFile [16] 123")

    def test_other_worlds_copy_does_not_count_as_target_download(self):
        agent.write_atomic(os.path.join(agent.dst_root(), "ugc_mods", "Cluster_1", "Caves",
                                        "content", "322330", "123", "modinfo.lua"), "fixture")
        self.assertFalse(agent.mod_download_installed("123", "Master"))
        self.assertTrue(agent.mod_download_installed("123", "Caves"))

    def test_mod_list_reports_installation_for_each_world(self):
        self.make_cluster("2")
        agent.op_mods_set({"name": "2", "ids": ["123"], "action": "add"}, self.ctx())
        agent.write_atomic(os.path.join(agent.dst_root(), "ugc_mods", "Cluster_1", "Master",
                                        "content", "322330", "123", "modinfo.lua"), 'name="fixture"')
        worlds = agent.op_mods_list({"name": "2"}, self.ctx())["worlds"]
        self.assertTrue(worlds["Master"]["mods"][0]["installed"])
        self.assertFalse(worlds["Caves"]["mods"][0]["installed"])

    def test_repair_keeps_client_metadata(self):
        metadata = {"123": {"publishedfileid": "123"}}
        with mock.patch.object(agent, "op_mods_deleteFiles"), mock.patch.object(agent, "op_mods_download") as download:
            agent.op_mods_repair({"name": "1", "legacyDetails": metadata}, self.ctx())
        self.assertEqual(download.call_args[0][0]["legacyDetails"], metadata)

    def test_start_with_missing_enabled_mod_stops_after_download_failure(self):
        agent.op_mods_set({"name": "1", "ids": ["123"], "action": "enable"}, self.ctx())
        metadata = {"123": {"publishedfileid": "123"}}
        with mock.patch.object(agent, "is_running", return_value=False), \
                mock.patch.object(agent, "op_mods_download", side_effect=agent.AgentError("Steam timeout")) as download, \
                mock.patch.object(agent, "start_shard") as start:
            with self.assertRaisesRegex(agent.AgentError, "123"):
                agent.op_server_start({"name": "1", "options": {"downloadMods": True}, "legacyDetails": metadata}, self.ctx())
        self.assertEqual(download.call_args[0][0]["legacyDetails"], metadata)
        start.assert_not_called()

    def test_start_can_use_existing_mods_when_update_network_is_unavailable(self):
        agent.op_mods_set({"name": "1", "ids": ["123"], "action": "enable"}, self.ctx())
        agent.write_atomic(os.path.join(agent.dst_root(), "mods", "workshop-123", "modinfo.lua"), "fixture")
        with mock.patch.object(agent, "is_running", return_value=False), \
                mock.patch.object(agent, "op_mods_download", side_effect=agent.AgentError("Steam timeout")), \
                mock.patch.object(agent, "start_shard", return_value={"state": "ok", "message": "ready"}) as start, \
                mock.patch.object(agent, "cluster_info", return_value={}):
            agent.op_server_start({"name": "1", "options": {"downloadMods": True}}, self.ctx())
        start.assert_called_once()

    def test_successful_native_download_uses_no_extra_network_requests(self):
        agent.write_atomic(os.path.join(agent.dst_root(), "mods", "workshop-123", "modinfo.lua"), "fixture")
        with mock.patch.object(agent.urllib.request, "urlopen") as fetch:
            self.download()
        fetch.assert_not_called()

    def test_metadata_without_legacy_url_keeps_native_failure(self):
        with mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(b"", file_url="")):
            with self.assertRaises(agent.AgentError):
                self.download()

    def test_unsafe_or_incomplete_archive_preserves_existing_mod(self):
        target = os.path.join(agent.dst_root(), "mods", "workshop-123", "modinfo.lua")
        agent.write_atomic(target, "original")
        for files in ({"../outside.lua": "bad", "modinfo.lua": "new"},
                      {"modinfo.lua": "new", "/absolute": "bad"},
                      {"modmain.lua": "missing metadata"}):
            with self.subTest(files=files), \
                    mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(self.package(files))):
                with self.assertRaises(ValueError):
                    agent.download_legacy_mod("123", self.ctx())
            self.assertEqual(agent.read_text(target), "original")

    def test_symbolic_link_in_zip_is_rejected(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            member = zipfile.ZipInfo("modinfo.lua")
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, "../outside")
        with mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(data.getvalue())):
            with self.assertRaises(ValueError):
                agent.download_legacy_mod("123", self.ctx())

    def test_truncated_download_is_rejected(self):
        package = self.package()
        with mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(package, file_size=len(package) + 1)):
            with self.assertRaisesRegex(ValueError, "不完整"):
                agent.download_legacy_mod("123", self.ctx())

    def test_bad_metadata_or_non_steam_url_is_rejected_before_download(self):
        for changes in ({"consumer_app_id": 999}, {"publishedfileid": "456"},
                        {"file_url": "https://example.com/file.zip"}, {"file_url": "http://cdn.steamusercontent.com/file.zip"}):
            with self.subTest(changes=changes), \
                    mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(self.package(), **changes)) as fetch:
                with self.assertRaises(agent.AgentError):
                    agent.download_legacy_mod("123", self.ctx())
                self.assertEqual(fetch.call_count, 1)

    def test_failed_commit_restores_previous_mod(self):
        target = os.path.join(agent.dst_root(), "mods", "workshop-123")
        agent.write_atomic(os.path.join(target, "modinfo.lua"), "original")
        rename = os.rename
        def fail_install(source, destination):
            if os.path.basename(source) == "content":
                raise OSError("disk full")
            return rename(source, destination)
        with mock.patch.object(agent.urllib.request, "urlopen", side_effect=self.responses(self.package())), \
                mock.patch.object(agent.os, "rename", side_effect=fail_install):
            with self.assertRaisesRegex(OSError, "disk full"):
                agent.download_legacy_mod("123", self.ctx())
        self.assertEqual(agent.read_text(os.path.join(target, "modinfo.lua")), "original")

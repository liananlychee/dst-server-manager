# -*- coding: utf-8 -*-
import glob
import os
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestWorldFiles(AgentTestCase):
    def legacy(self, shard, text):
        base = agent.shard_dir("1", shard)
        user_path = os.path.join(base, "worldgenoverride.lua")
        if os.path.exists(user_path):
            os.unlink(user_path)
        path = os.path.join(base, "leveldataoverride.lua")
        agent.write_atomic(path, text)
        return path

    def test_old_preset_migration_preserves_options_original_and_other_files(self):
        self.make_cluster()
        old = 'return {preset="SURVIVAL_TOGETHER_CLASSIC", override_enabled=true, overrides={autumn="verylongseason", day="longday", flag=false, custom={x=1}}}'
        path = self.legacy("Master", old)
        cave = self.legacy("Caves", 'return {{preset="DST_CAVE",override_enabled=true}}')
        original = {p: agent.read_text(p) for p in [
            os.path.join(agent.cluster_dir("1"), "cluster.ini"),
            os.path.join(agent.cluster_dir("1"), "cluster_token.txt"),
            os.path.join(agent.shard_dir("1", "Master"), "modoverrides.lua")]}
        save = os.path.join(agent.shard_dir("1", "Master"), "save", "session", "existing", "0000000001")
        agent.write_atomic(save, "existing world must remain")
        for shard in agent.SHARDS:
            target = agent.prepare_world_settings("1", shard, self.ctx())
            self.assertTrue(target.endswith("worldgenoverride.lua"))
        data = agent.op_cluster_world_get({"name": "1"}, self.ctx())["worlds"]
        self.assertEqual(data["Master"]["preset"], "SURVIVAL_TOGETHER_CLASSIC")
        self.assertEqual(data["Master"]["overrides"]["autumn"], "verylongseason")
        self.assertIs(data["Master"]["overrides"]["flag"], False)
        self.assertEqual(data["Master"]["overrides"]["custom"], {"__raw__": "{x=1}"})
        self.assertEqual(data["Caves"]["preset"], "DST_CAVE")
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(cave))
        backups = glob.glob(path + ".preset-backup-*.bak")
        self.assertEqual(len(backups), 1)
        self.assertEqual(agent.read_text(backups[0]), old)
        self.assertEqual(agent.read_text(save), "existing world must remain")
        self.assertEqual({p: agent.read_text(p) for p in original}, original)
        with mock.patch.object(agent, "write_atomic") as write:
            agent.prepare_world_settings("1", "Master", self.ctx())
        write.assert_not_called()

    def test_conflicting_files_are_kept_and_start_is_cancelled_before_download(self):
        self.make_cluster(caves=False)
        level = self.legacy("Master", 'return {preset="SURVIVAL_TOGETHER",overrides={day="longday"}}')
        user = os.path.join(agent.shard_dir("1", "Master"), "worldgenoverride.lua")
        agent.write_atomic(user, 'return {preset="SURVIVAL_TOGETHER",overrides={day="longdusk"}}')
        before = {p: agent.read_text(p) for p in [level, user]}
        with mock.patch.object(agent, "is_running", return_value=False), \
                mock.patch.object(agent, "op_mods_download") as download, \
                mock.patch.object(agent, "start_shard") as start:
            with self.assertRaises(agent.AgentError) as caught:
                agent.op_server_start({"name": "1", "options": {"downloadMods": True}}, self.ctx())
        self.assertEqual(caught.exception.code, "world_conflict")
        download.assert_not_called()
        start.assert_not_called()
        self.assertEqual({p: agent.read_text(p) for p in before}, before)

    def test_partial_user_overrides_and_split_presets_migrate_without_loss(self):
        self.make_cluster()
        self.legacy("Master", 'return {override_enabled=true,overrides={day="longday"}}')
        self.legacy("Caves", 'return {override_enabled=true,settings_preset="DST_CAVE",worldgen_preset="DST_CAVE",overrides={}}')
        for shard in agent.SHARDS:
            path = agent.prepare_world_settings("1", shard, self.ctx())
            self.assertTrue(path.endswith("worldgenoverride.lua"))
        worlds = agent.op_cluster_world_get({"name": "1"}, self.ctx())["worlds"]
        self.assertIsNone(worlds["Master"]["preset"])
        self.assertEqual(worlds["Master"]["overrides"], {"day": "longday"})
        caves = agent.parse_level_override(worlds["Caves"]["raw"])
        self.assertEqual(caves["extra"]["settings_preset"], {"__raw__": '"DST_CAVE"'})

    def test_full_level_definition_kept_when_clearing_all_overrides(self):
        self.make_cluster(caves=False)
        path = self.legacy("Master", 'return {id="CUSTOM",name="World",desc="",location="forest",version=4,overrides={grass="rare"}}')
        agent.op_cluster_world_set({"name": "1", "resetOverrides": True}, self.ctx())
        data = agent.parse_level_override(agent.read_text(path))
        self.assertTrue(agent.complete_level_definition(data))
        self.assertEqual(data["overrides"], {})
        self.assertEqual(data["extra"]["version"], {"__raw__": "4"})
        self.assertEqual(agent.world_settings_path("1", "Master"), path)
        self.assertFalse(os.path.exists(os.path.join(agent.shard_dir("1", "Master"), "worldgenoverride.lua")))

    def test_raw_world_editor_and_form_share_the_user_file(self):
        self.make_cluster()
        raw = 'return {override_enabled=true,preset="SURVIVAL_TOGETHER_CLASSIC",overrides={autumn="verylongseason"}}'
        config = agent.op_cluster_config_set({"name": "1", "rawWorld": {"Master": raw}}, self.ctx())["config"]
        self.assertEqual(config["worldFiles"]["Master"], "worldgenoverride.lua")
        self.assertEqual(config["raw"]["Master/worldgenoverride.lua"], raw)
        self.assertIsNone(config["raw"]["Master/leveldataoverride.lua"])
        result = agent.op_cluster_world_set({"name": "1", "shards": ["Master"], "overrides": {"day": "longday"}}, self.ctx())
        self.assertEqual(result["worlds"]["Master"]["overrides"], {"autumn": "verylongseason", "day": "longday"})
        self.assertEqual(result["worlds"]["Master"]["file"], "worldgenoverride.lua")

    def test_invalid_full_definition_rejected_before_other_raw_edits(self):
        self.make_cluster(caves=False)
        path = self.legacy("Master", 'return {id="CUSTOM",name="World",desc="",location="forest",overrides={}}')
        ini = os.path.join(agent.cluster_dir("1"), "cluster.ini")
        before = {p: agent.read_text(p) for p in [ini, path]}
        with self.assertRaises(agent.AgentError):
            agent.op_cluster_config_set({"name": "1", "cluster": {"NETWORK.cluster_name": "must not change"},
                                         "rawWorld": {"Master": 'return {preset="SURVIVAL_TOGETHER"}'}}, self.ctx())
        self.assertEqual({p: agent.read_text(p) for p in before}, before)

    def test_unknown_incomplete_definition_not_silently_converted(self):
        self.make_cluster(caves=False)
        text = 'return {id="CUSTOM",preset="SURVIVAL_TOGETHER",location="forest",overrides={}}'
        path = self.legacy("Master", text)
        with self.assertRaises(agent.AgentError):
            agent.prepare_world_settings("1", "Master", self.ctx())
        self.assertEqual(agent.read_text(path), text)
        self.assertFalse(os.path.exists(os.path.join(agent.shard_dir("1", "Master"), "worldgenoverride.lua")))

    def test_world_format_error_survives_process_exit(self):
        self.make_cluster(caves=False)
        lines = '[00:00:05]: Online Server Started on port: 10999\n[00:00:06]: Level data override is invalid!\n'
        with mock.patch.object(agent, "server_binary", return_value=(self.home, "fake-server")), \
                mock.patch.object(agent, "run", return_value=(0, "")), \
                mock.patch.object(agent, "read_from", return_value=(lines, len(lines))), \
                mock.patch.object(agent, "is_running", return_value=False), \
                mock.patch.object(agent.time, "sleep"):
            result = agent.start_shard("1", "Master", self.ctx())
        self.assertEqual(result["state"], "fail")
        self.assertIn("leveldataoverride.lua", result["message"])

    def test_comment_and_string_workshop_examples_not_activated(self):
        self.make_cluster(caves=False)
        text = '''--ServerModSetup("350811795")
--[=[ ServerModSetup("111") ]=]
local example = 'ServerModSetup("222")'
local long = [[ ServerModSetup("333") ]]
ServerModSetup ( '444' )
ServerModSetup("444")
ServerModSetup("555") -- real request
'''
        agent.write_atomic(agent.setup_file(), text)
        self.assertEqual(agent.op_mods_list({"name": "1"}, self.ctx())["setup"], ["444", "555"])
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["666"]}, self.ctx())
        result = agent.op_mods_sync_setup({"name": "1", "keepOthers": True}, self.ctx())
        self.assertEqual(result["ids"], ["444", "555", "666"])
        self.assertNotIn("350811795", agent.read_text(agent.setup_file()))

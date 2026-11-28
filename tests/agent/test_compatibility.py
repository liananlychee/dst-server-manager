import os
import sys
import unittest
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestCompatibility(AgentTestCase):
    def test_ugc_modinfo_and_existing_config(self):
        self.make_cluster(caves=False)
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["42"]}, self.ctx())
        folder = os.path.join(agent.dst_root(), "ugc_mods", "Cluster_1", "Master", "content", "322330", "42")
        agent.write_atomic(os.path.join(folder, "modinfo.lua"), 'name = "UGC Mod"\nconfiguration_options = { { name="rate", label="倍率", default=1 } }')
        result = agent.op_mods_configGet({"name": "1", "id": "42"}, self.ctx())
        self.assertTrue(result["installed"])
        self.assertEqual(result["schema"][0]["key"], "rate")
        self.assertEqual(agent.op_mods_list({"name": "1"}, self.ctx())["worlds"]["Master"]["mods"][0]["name"], "UGC Mod")

    def test_all_ports_unique_across_blank_clusters(self):
        self.make_cluster("1")
        self.make_cluster("2")
        ports = []
        for name in ("1", "2"):
            config = agent.op_cluster_config_get({"name": name}, self.ctx())
            ports.append(config["cluster"]["SHARD.master_port"])
            for shard in agent.SHARDS:
                values = config["shards"][shard]["ini"]
                ports.extend(values[key] for key in ("NETWORK.server_port", "STEAM.master_server_port", "STEAM.authentication_port"))
        self.assertEqual(len(ports), len(set(ports)))

    def test_blank_world_template_is_flat(self):
        self.make_cluster()
        for shard in agent.SHARDS:
            text = agent.read_text(os.path.join(agent.shard_dir("1", shard), "worldgenoverride.lua"))
            self.assertTrue(text.startswith("return {\n"))
            self.assertNotIn("return {{", text)
            self.assertFalse(os.path.exists(os.path.join(agent.shard_dir("1", shard), "leveldataoverride.lua")))
        config = agent.op_cluster_config_get({"name": "1"}, self.ctx())
        self.assertTrue(config["cluster"]["GAMEPLAY.vote_enabled"])
        self.assertNotIn("MISC.vote_enabled", config["cluster"])

    def test_comments_and_escaped_strings_keep_mod_values(self):
        text = 'return { -- comment }\n["workshop-42"] = { enabled=true, configuration_options = { -- note\n ["custom-key"] = "a\\\"b", rate=2, nested={a="}"} } }, } -- end'
        entries = agent.parse_mod_entries(text)
        _, begin, end = agent.entry_options_span(entries["42"])
        values = dict(agent.split_lua_pairs(entries["42"][begin:end]))
        self.assertEqual(agent.parse_lua_value(values["custom-key"]), 'a"b')
        self.assertEqual(agent.parse_lua_value(values["rate"]), 2)
        with self.assertRaises(ValueError):
            agent.parse_mod_entries('return {} garbage')

    def test_string_config_roundtrip_and_reset(self):
        self.make_cluster(caves=False)
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["42"]}, self.ctx())
        agent.op_mods_configSet({"name": "1", "id": "42", "options": {"custom-key": 'a"b\\c', "rate": 3.5}}, self.ctx())
        config = agent.op_mods_configGet({"name": "1", "id": "42"}, self.ctx())
        self.assertEqual(config["current"]["custom-key"], 'a"b\\c')
        agent.op_mods_configSet({"name": "1", "id": "42", "options": {"custom-key": None, "rate": None}}, self.ctx())
        self.assertEqual(agent.op_mods_configGet({"name": "1", "id": "42"}, self.ctx())["current"], {})

    def test_cleanup_requires_confirmation_and_preserves_recovery(self):
        self.make_cluster()
        for operation in (agent.op_env_clearSaves, agent.op_env_uninstallGame, agent.op_env_swap):
            with self.assertRaises(agent.AgentError):
                operation({"enable": True}, self.ctx())
        with mock.patch.object(agent, "op_server_stop", return_value={}):
            result = agent.op_env_clearSaves({"confirm": "清空全部存档"}, self.ctx())
        self.assertFalse(os.path.exists(agent.klei_dir()))
        self.assertTrue(os.path.exists(os.path.join(result["recovery"], "DST_1", "Cluster_1", "cluster.ini")))

    def test_preset_keeps_target_ports(self):
        self.make_cluster("1")
        self.make_cluster("2")
        before = agent.op_cluster_config_get({"name": "2"}, self.ctx())["cluster"]["SHARD.master_port"]
        agent.op_cluster_config_set({"name": "1", "cluster": {"NETWORK.cluster_name": "预设房间"}}, self.ctx())
        agent.op_cluster_preset_save({"name": "1"}, self.ctx())
        result = agent.op_cluster_preset_apply({"name": "2"}, self.ctx())
        self.assertEqual(result["cluster"]["NETWORK.cluster_name"], "预设房间")
        self.assertEqual(result["cluster"]["SHARD.master_port"], before)

    def test_copy_mods_preserves_disabled_state_and_configuration(self):
        self.make_cluster()
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["42"], "shards": ["Master"]}, self.ctx())
        agent.op_mods_configSet({"name": "1", "id": "42", "options": {"rate": 3}}, self.ctx())
        agent.op_mods_set({"name": "1", "action": "disable", "ids": ["42"], "shards": ["Master"]}, self.ctx())
        agent.op_mods_copy({"name": "1", "source": "Master", "target": "Caves", "confirm": True}, self.ctx())
        result = agent.op_mods_configGet({"name": "1", "shard": "Caves", "id": "42"}, self.ctx())
        self.assertEqual(result["current"]["rate"], 3)
        entries, error = agent.read_mod_entries("1", "Caves")
        self.assertFalse(agent.mod_enabled_state(entries["42"]))

    def test_raw_batch_validation_precedes_changes(self):
        self.make_cluster(caves=False)
        before = agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini"))
        with self.assertRaises((ValueError, agent.AgentError)):
            agent.op_cluster_config_set({"name": "1", "cluster": {"NETWORK.cluster_name": "不应写入"},
                                         "rawMods": {"Master": "invalid"}}, self.ctx())
        self.assertEqual(agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini")), before)

    def test_world_reset_preserves_settings_and_recovery(self):
        self.make_cluster()
        path = os.path.join(agent.shard_dir("1", "Master"), "save", "session", "WORLD", "PLAYER")
        os.makedirs(path)
        agent.write_atomic(os.path.join(path, "0001.meta"), "character data")
        before = agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini"))
        with self.assertRaises(agent.AgentError):
            agent.op_world_reset({"name": "1"}, self.ctx())
        with mock.patch.object(agent, "op_server_stop", return_value={}):
            result = agent.op_world_reset({"name": "1", "confirm": "1"}, self.ctx())
        self.assertTrue(os.path.isfile(os.path.join(result["recovery"], "Master", "save", "session", "WORLD", "PLAYER", "0001.meta")))
        self.assertEqual(agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini")), before)

    def test_offline_character_delete_keeps_restoration_files(self):
        self.make_cluster(caves=False)
        path = os.path.join(agent.shard_dir("1", "Master"), "save", "session", "WORLD", "PLAYER")
        os.makedirs(path)
        agent.write_atomic(os.path.join(path, "0001.meta"), "character data")
        self.assertEqual(agent.op_characters_list({"name": "1"}, self.ctx())["characters"][0]["id"], "PLAYER")
        with mock.patch.object(agent, "is_running", return_value=False):
            result = agent.op_characters_delete({"name": "1", "character": "PLAYER", "confirm": "PLAYER"}, self.ctx())
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.isfile(os.path.join(result["recovery"], "Master", "PLAYER", "0001.meta")))
        self.assertTrue(os.path.isfile(os.path.join(result["recovery"], "restore.json")))

    def test_branch_build_ids_are_selected_by_branch(self):
        text = '\"branches\" { \"public\" { \"buildid\" \"100\" } \"updatebeta\" { \"buildid\" \"200\" } }'
        self.assertEqual(agent.branch_build_id(text, "public"), "100")
        self.assertEqual(agent.branch_build_id(text, "updatebeta"), "200")

    def test_watchdog_restarts_missing_caves_only(self):
        self.make_cluster()
        with mock.patch.object(agent, "is_running", side_effect=lambda name, shard: shard == "Master"), mock.patch.object(agent, "op_server_start") as start:
            result = agent.run_cron_action("watchdog", None, None, ["1"])
        self.assertTrue(result["ok"])
        self.assertEqual(start.call_args[0][0]["shards"], ["Caves"])

    def test_update_failure_still_resumes_original_shards(self):
        self.make_cluster()
        agent.write_atomic(agent.steamcmd_binary(), "fixture")
        running = {"Master"}
        with mock.patch.object(agent, "is_running", side_effect=lambda name, shard: shard in running), mock.patch.object(agent, "send_update_notice"), mock.patch.object(agent, "UPDATE_NOTICE_SECONDS", 0), mock.patch.object(agent, "save_cluster_and_wait"), mock.patch.object(agent, "op_server_stop", side_effect=lambda *args: (running.clear() or {"results": []})), mock.patch.object(agent, "op_game_update", return_value={"ok": False}), mock.patch.object(agent, "op_server_start", return_value={"results": []}) as start:
            with self.assertRaises(agent.AgentError):
                agent.update_and_resume(self.ctx(), ["1"])
        self.assertEqual(start.call_args[0][0]["shards"], ["Master"])

    def test_event_and_custom_world_settings_roundtrip(self):
        self.make_cluster(caves=False)
        result = agent.op_cluster_world_set({"name": "1", "shards": ["Master"], "overrides": {"year_of_the_dragonfly": "enabled", "custom_extension": "value"}}, self.ctx())
        self.assertEqual(result["worlds"]["Master"]["overrides"]["year_of_the_dragonfly"], "enabled")
        result = agent.op_cluster_world_set({"name": "1", "shards": ["Master"], "resetOverrides": True}, self.ctx())
        self.assertEqual(result["worlds"]["Master"]["overrides"], {})

    @unittest.skipUnless(agent.lua_binary(), "Lua runtime required")
    def test_dynamic_modinfo_configuration_options(self):
        self.make_cluster(caves=False)
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["42"]}, self.ctx())
        folder = os.path.join(agent.dst_root(), "ugc_mods", "Cluster_1", "Master", "content", "322330", "42")
        agent.write_atomic(os.path.join(folder, "modinfo.lua"), r"""
local choices = {}
for i=1,3 do choices[i] = { description=tostring(i), data=i } end
configuration_options = { { name="rate", label=ChooseTranslationTable({en="Rate",zh="倍率"}), options=choices, default=2 } }
""")
        result = agent.op_mods_configGet({"name": "1", "id": "42"}, self.ctx())
        self.assertEqual(result["schema"][0]["label"], "倍率")
        self.assertEqual([option["value"] for option in result["schema"][0]["options"]], [1, 2, 3])

    @unittest.skipUnless(agent.lua_binary(), "Lua runtime required")
    def test_invalid_lua_cannot_overwrite_existing_mods(self):
        self.make_cluster(caves=False)
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["42"]}, self.ctx())
        path = os.path.join(agent.shard_dir("1", "Master"), "modoverrides.lua")
        before = agent.read_text(path)
        with self.assertRaises(agent.AgentError):
            agent.op_mods_configSet({"name": "1", "id": "42", "rawOptions": "rate = ,"}, self.ctx())
        self.assertEqual(agent.read_text(path), before)

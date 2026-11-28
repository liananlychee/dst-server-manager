# -*- coding: utf-8 -*-
import os
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestModDefaults(AgentTestCase):
    def test_new_mods_disabled_in_both_worlds_and_readding_preserves_state(self):
        self.make_cluster()
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["111", "222"]}, self.ctx())
        for shard in agent.SHARDS:
            entries, error = agent.read_mod_entries("1", shard)
            self.assertIsNone(error)
            self.assertEqual(set(entries), {"111", "222"})
            self.assertTrue(all(agent.mod_enabled_state(entry) is False for entry in entries.values()))
        agent.op_mods_set({"name": "1", "action": "enable", "ids": ["111"], "shards": ["Master"]}, self.ctx())
        agent.op_mods_configSet({"name": "1", "id": "111", "options": {"rate": 2}}, self.ctx())
        before = agent.read_text(os.path.join(agent.shard_dir("1", "Master"), "modoverrides.lua"))
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["111", "222"]}, self.ctx())
        self.assertEqual(agent.read_text(os.path.join(agent.shard_dir("1", "Master"), "modoverrides.lua")), before)
        worlds = agent.op_mods_list({"name": "1"}, self.ctx())["worlds"]
        self.assertTrue(worlds["Master"]["mods"][0]["enabled"])
        self.assertFalse(worlds["Caves"]["mods"][0]["enabled"])

    def test_configuration_and_download_keep_new_mod_disabled(self):
        self.make_cluster()
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["111"]}, self.ctx())
        agent.op_mods_configSet({"name": "1", "id": "111", "options": {"rate": 3}}, self.ctx())
        paths = [os.path.join(agent.shard_dir("1", shard), "modoverrides.lua") for shard in agent.SHARDS]
        before = [agent.read_text(path) for path in paths]
        def downloaded(*args, **kwargs):
            agent.write_atomic(os.path.join(agent.dst_root(), "mods", "workshop-111", "modinfo.lua"), 'name="Downloaded mod"')
            return 0, "download complete"
        ctx = self.ctx()
        with mock.patch.object(agent, "server_binary", return_value=(self.home, "fake-dst")), \
                mock.patch.object(ctx, "run", side_effect=downloaded) as run:
            agent.op_mods_download({"name": "1"}, ctx)
        self.assertEqual(run.call_count, 2)
        self.assertTrue(all("-only_update_server_mods" in call[0][0] for call in run.call_args_list))
        self.assertEqual([agent.read_text(path) for path in paths], before)
        self.assertIn('ServerModSetup("111")', agent.read_text(agent.setup_file()))
        for world in agent.op_mods_list({"name": "1"}, self.ctx())["worlds"].values():
            self.assertTrue(world["mods"][0]["installed"])
            self.assertFalse(world["mods"][0]["enabled"])
        self.assertEqual(agent.op_mods_configGet({"name": "1", "id": "111"}, self.ctx())["current"]["rate"], 3)

    def test_selected_world_only_and_no_caves(self):
        self.make_cluster()
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["111"], "shards": ["Caves"]}, self.ctx())
        self.assertEqual(agent.read_mod_entries("1", "Master")[0], {})
        self.assertFalse(agent.mod_enabled_state(agent.read_mod_entries("1", "Caves")[0]["111"]))
        self.make_cluster("2", caves=False)
        agent.op_mods_set({"name": "2", "action": "add", "ids": ["222"]}, self.ctx())
        self.assertFalse(agent.op_mods_list({"name": "2"}, self.ctx())["worlds"]["Master"]["mods"][0]["enabled"])

    def test_enabled_field_uses_outer_table_and_preserves_nested_option(self):
        entry = '["workshop-111"] = { configuration_options = { enabled = true, note = "enabled = false" }, ["enabled"] = false -- outer switch\n }'
        self.assertFalse(agent.mod_enabled_state(entry))
        enabled = agent.set_mod_enabled(entry, True)
        self.assertTrue(agent.mod_enabled_state(enabled))
        self.assertIn('configuration_options = { enabled = true, note = "enabled = false" }', enabled)
        self.assertIn('-- outer switch', enabled)
        disabled = agent.set_mod_enabled(enabled, False)
        self.assertFalse(agent.mod_enabled_state(disabled))
        self.assertIn('configuration_options = { enabled = true', disabled)

    def test_missing_and_duplicate_outer_flags_are_written_consistently(self):
        entry = '["workshop-111"] = { configuration_options = { enabled = true } }'
        disabled = agent.set_mod_enabled(entry, False)
        self.assertFalse(agent.mod_enabled_state(disabled))
        self.assertIn('configuration_options = { enabled = true }', disabled)
        duplicate = '["workshop-111"] = { enabled = true, configuration_options = {}, enabled = false }'
        self.assertFalse(agent.mod_enabled_state(duplicate))
        self.assertTrue(agent.mod_enabled_state(agent.set_mod_enabled(duplicate, True)))

    def test_room_counts_enabled_mods_separately_from_configured_total(self):
        self.make_cluster()
        agent.op_mods_set({"name":"1","action":"add","ids":["111","222"]},self.ctx())
        agent.op_mods_set({"name":"1","action":"enable","ids":["111"],"shards":["Master"]},self.ctx())
        with mock.patch.object(agent,"shard_process",return_value=None), mock.patch.object(agent,"screen_sessions_cached",return_value=[]):
            master=agent.shard_info("1","Master")
            caves=agent.shard_info("1","Caves")
            self.assertEqual((master["modsEnabled"],master["mods"]),(1,2))
            self.assertEqual((caves["modsEnabled"],caves["mods"]),(0,2))
            agent.op_mods_set({"name":"1","action":"disable","ids":["111"],"shards":["Master"]},self.ctx())
            updated=agent.shard_info("1","Master")
            self.assertEqual((updated["modsEnabled"],updated["mods"]),(0,2))

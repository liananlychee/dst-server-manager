#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent 核心逻辑测试：不联网、不碰真实 ~/.klei，全部在临时目录里跑。"""

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "agent"))

import dst_agent as agent  # noqa: E402


class AgentTestCase(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="dst-agent-test-")
        os.environ["DST_AGENT_HOME"] = self.home

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def ctx(self):
        return agent.Ctx(lambda event: None, 0)

    def make_cluster(self, name="1", caves=True):
        params = {"name": name, "settings": {"caves": caves, "clusterName": u"测试房间",
                                             "maxPlayers": 8, "password": "pw"}}
        return agent.op_clusters_create(params, self.ctx())


class TestIni(AgentTestCase):
    def test_parse_and_dump_preserves_comments(self):
        text = "; 注释\n[GAMEPLAY]\ngame_mode = survival\nmax_players = 6\n\n[NETWORK]\ncluster_name = 老房间\n"
        ini = agent.Ini.parse(text)
        self.assertEqual(ini.get("GAMEPLAY", "max_players"), "6")
        dumped = ini.dump()
        self.assertIn("; 注释", dumped)
        self.assertIn("cluster_name = 老房间", dumped)

    def test_patch_adds_missing_keys(self):
        ini = agent.Ini.parse("[MISC]\nconsole_enabled = true\n")
        ini.apply_patch({"MISC.max_snapshots": 8, "NETWORK.cluster_name": u"新"})
        self.assertEqual(ini.get("MISC", "max_snapshots"), "8")
        self.assertEqual(ini.get("NETWORK", "cluster_name"), u"新")
        self.assertIn("[NETWORK]", ini.dump())

    def test_typed_values(self):
        ini = agent.Ini.parse("[G]\na = true\nb = false\nc = 12\nd = text\n")
        typed = ini.typed()["G"]
        self.assertIs(typed["a"], True)
        self.assertIs(typed["b"], False)
        self.assertEqual(typed["c"], 12)
        self.assertEqual(typed["d"], "text")


class TestWorldOverride(AgentTestCase):
    REAL = """return {
  override_enabled = true,
  preset = "SURVIVAL_TOGETHER",
  overrides = {
    task_set = "together",
    world_size = "medium",
    season_start = "autumn",
    deerclops = false,
    bearger = true,
    layout = {
        type = "Normal",
        seed = 1234,
    },
  },
}
"""

    def test_parse_real_file(self):
        data = agent.parse_level_override(self.REAL)
        self.assertTrue(data["override_enabled"])
        self.assertEqual(data["preset"], "SURVIVAL_TOGETHER")
        self.assertEqual(data["overrides"]["task_set"], "together")
        self.assertIs(data["overrides"]["deerclops"], False)
        self.assertIn("__raw__", data["overrides"]["layout"])

    def test_roundtrip_keeps_nested(self):
        data = agent.parse_level_override(self.REAL)
        data["overrides"]["world_size"] = "huge"
        text = agent.dump_level_override(data)
        again = agent.parse_level_override(text)
        self.assertEqual(again["overrides"]["world_size"], "huge")
        self.assertIn("__raw__", again["overrides"]["layout"])

    def test_empty_file_defaults(self):
        data = agent.parse_level_override("")
        self.assertTrue(data["override_enabled"])
        self.assertEqual(data["overrides"], {})


class TestMods(AgentTestCase):
    def test_parse_and_reject_bad_file(self):
        entries = agent.parse_mod_entries('return {\n  ["workshop-123"] = { enabled = true, configuration_options = { a = 1 } },\n}\n')
        self.assertIn("123", entries)
        with self.assertRaises(ValueError):
            agent.parse_mod_entries("not lua at all")

    def test_enable_toggle(self):
        entry = '["workshop-1"] = { enabled = true, configuration_options = {} }'
        toggled = agent.set_mod_enabled(entry, False)
        self.assertIn("enabled = false", toggled)
        self.assertEqual(agent.mod_enabled_state(toggled), False)

    def write_modinfo(self, mod_id):
        mod_dir = os.path.join(agent.dst_root(), "mods", "workshop-%s" % mod_id)
        if not os.path.isdir(mod_dir):
            os.makedirs(mod_dir)
        agent.write_atomic(os.path.join(mod_dir, "modinfo.lua"), u'''
name = "Test Mod"
configuration_options = {
  {
    name = "size",
    label = "大小",
    options = {
      { description = "小", data = "small" },
      { description = "大", data = "big" },
    },
    default = "small",
  },
  {
    name = "enabled_feature",
    label = "功能开关",
    default = true,
  },
  {
    name = "rate",
    label = "倍率",
    default = 1.5,
  },
}
''')

    def test_config_schema_get_set(self):
        self.make_cluster(caves=False)
        agent.op_mods_set({"name": "1", "action": "add", "ids": ["42"]}, self.ctx())
        self.write_modinfo("42")
        data = agent.op_mods_configGet({"name": "1", "shard": "Master", "id": "42"}, self.ctx())
        self.assertEqual([item["key"] for item in data["schema"]], ["size", "enabled_feature", "rate"])
        self.assertEqual(data["schema"][0]["options"][1]["value"], "big")
        self.assertTrue(data["installed"])

        agent.op_mods_configSet({"name": "1", "shard": "Master", "id": "42",
                                 "options": {"size": "big", "rate": 2}}, self.ctx())
        data = agent.op_mods_configGet({"name": "1", "shard": "Master", "id": "42"}, self.ctx())
        self.assertEqual(data["current"]["size"], "big")
        self.assertEqual(data["current"]["rate"], 2)
        self.assertNotIn("enabled_feature", data["current"])

        agent.op_mods_configSet({"name": "1", "shard": "Master", "id": "42",
                                 "options": {"size": None}}, self.ctx())
        data = agent.op_mods_configGet({"name": "1", "shard": "Master", "id": "42"}, self.ctx())
        self.assertNotIn("size", data["current"])
        self.assertEqual(data["current"]["rate"], 2)

        agent.op_mods_configSet({"name": "1", "shard": "Master", "id": "42",
                                 "rawOptions": u"\n    rate = 3,\n    extra = \"x\",\n"}, self.ctx())
        data = agent.op_mods_configGet({"name": "1", "shard": "Master", "id": "42"}, self.ctx())
        self.assertEqual(data["current"]["rate"], 3)
        self.assertEqual(data["current"]["extra"], "x")
        mods = agent.op_mods_list({"name": "1"}, self.ctx())["worlds"]["Master"]["mods"]
        self.assertEqual(mods[0]["options"], 2)


class TestClusterFlow(AgentTestCase):
    def test_create_configure_world_mods(self):
        self.make_cluster()
        config = agent.op_cluster_config_get({"name": "1"}, self.ctx())
        self.assertEqual(config["cluster"]["GAMEPLAY.max_players"], 8)
        self.assertEqual(config["cluster"]["NETWORK.cluster_password"], "pw")
        self.assertTrue(config["shards"]["Caves"]["exists"])

        agent.op_cluster_config_set({"name": "1", "cluster": {"GAMEPLAY.max_players": 12}}, self.ctx())
        again = agent.op_cluster_config_get({"name": "1"}, self.ctx())
        self.assertEqual(again["cluster"]["GAMEPLAY.max_players"], 12)

        agent.op_cluster_world_set({"name": "1", "shards": ["Master"],
                                    "preset": "SURVIVAL_TOGETHER",
                                    "overrides": {"deerclops": False, "grass": "always"}}, self.ctx())
        world = agent.op_cluster_world_get({"name": "1", "shards": ["Master"]}, self.ctx())["worlds"]["Master"]
        self.assertIs(world["overrides"]["deerclops"], False)
        self.assertEqual(world["overrides"]["grass"], "always")

        agent.op_mods_set({"name": "1", "action": "add", "ids": ["111", "222"]}, self.ctx())
        mods = agent.op_mods_list({"name": "1"}, self.ctx())["worlds"]["Master"]["mods"]
        self.assertEqual(sorted(item["id"] for item in mods), ["111", "222"])
        agent.op_mods_set({"name": "1", "action": "disable", "ids": ["111"]}, self.ctx())
        mods = agent.op_mods_list({"name": "1"}, self.ctx())["worlds"]["Master"]["mods"]
        disabled = [item for item in mods if item["id"] == "111"][0]
        self.assertFalse(disabled["enabled"])
        setup = agent.op_mods_sync_setup({"name": "1"}, self.ctx())
        self.assertEqual(setup["ids"], ["111", "222"])
        self.assertIn('ServerModSetup("111")', agent.read_text(agent.setup_file()))

        agent.op_cluster_config_set({"name": "1", "lists": {"Master": {"adminlist": ["KU_a", "KU_b"]}}}, self.ctx())
        lists = agent.op_cluster_config_get({"name": "1"}, self.ctx())["lists"]["Master"]
        self.assertEqual(lists["adminlist"], ["KU_a", "KU_b"])

    def test_delete_requires_confirm(self):
        self.make_cluster()
        with self.assertRaises(agent.AgentError):
            agent.op_clusters_delete({"name": "1", "confirm": "nope"}, self.ctx())
        agent.op_clusters_delete({"name": "1", "confirm": "1", "backup": True}, self.ctx())
        self.assertEqual(agent.cluster_names(), [])
        backups = agent.op_backups_list({}, self.ctx())["backups"]
        self.assertTrue(any(item["tag"] == "deleted" for item in backups))

    def test_delete_default_makes_no_backup(self):
        self.make_cluster()
        agent.op_clusters_delete({"name": "1", "confirm": "1"}, self.ctx())
        self.assertEqual(agent.cluster_names(), [])
        backups = agent.op_backups_list({}, self.ctx())["backups"]
        self.assertEqual([item for item in backups if item["cluster"] == "1"], [])


class TestBackupsAndRollback(AgentTestCase):
    def test_backup_restore_roundtrip(self):
        self.make_cluster(caves=False)
        marker = os.path.join(agent.shard_dir("1", "Master"), "marker.txt")
        agent.write_atomic(marker, "before")
        backup = agent.op_backups_create({"name": "1", "tag": u"测试", "stopFirst": False}, self.ctx())
        self.assertTrue(os.path.exists(backup["path"]))
        agent.write_atomic(marker, "after")
        agent.op_backups_restore({"file": backup["file"]}, self.ctx())
        self.assertEqual(agent.read_text(marker), "before")

    def test_crash_rollback_removes_newest(self):
        self.make_cluster(caves=False)
        base = os.path.join(agent.shard_dir("1", "Master"), "save", "session", "SESS")
        os.makedirs(base)
        for slot in (2, 3):
            agent.write_atomic(os.path.join(base, "%d.meta" % slot), "meta")
            agent.write_atomic(os.path.join(base, "%d.zip" % slot), "zip")
        slots = agent.snapshot_slots("1", "Master")
        self.assertEqual([item["slot"] for item in slots], [3, 2])
        result = agent.op_saves_rollback({"name": "1", "mode": "crash", "count": 1}, self.ctx())
        self.assertEqual(result["removed"], 2)
        self.assertEqual([item["slot"] for item in result["remaining"]["Master"]], [2])
        self.assertFalse(os.path.exists(os.path.join(base, "3.meta")))
        self.assertTrue(os.path.exists(os.path.join(base, "2.meta")))


class TestStartupDetection(AgentTestCase):
    def test_real_caves_ready_message_finishes_startup(self):
        state, message = agent.detect_startup(["[00:00:35]: [Shard] secondary shard LUA is now ready!", "[00:00:35]: Sim paused"])
        self.assertEqual(state, "ok")
        self.assertIn(u"就绪", message)

    def test_failure_takes_priority_over_caves_ready_and_token_is_actionable(self):
        state, message = agent.detect_startup(["[Shard] secondary shard LUA is now ready!", "No auth token could be found"])
        self.assertEqual(state, "fail")
        self.assertIn(u"房间设置", message)
        self.assertIn("cluster_token.txt", message)

    def test_markers(self):
        state, message = agent.detect_startup(["[0] Server registered via geo DNS in us"])
        self.assertEqual(state, "ok")
        state, message = agent.detect_startup(["[0] SOCKET_PORT_ALREADY_IN_USE"])
        self.assertEqual(state, "fail")
        self.assertIn(u"端口", message)
        state, _ = agent.detect_startup(["[0] Loading world"])
        self.assertEqual(state, "pending")

    def test_players_parse(self):
        players = agent.parse_player_snapshot({"count": 1, "players": [
            {"klei": "KU_bbb", "name": u"阿呆", "steam": "76561198000000002", "localPlayer": True}]})
        self.assertEqual([item["klei"] for item in players], ["KU_bbb"])
        self.assertTrue(players[0]["localPlayer"])


class TestAutomation(AgentTestCase):
    def test_cron_block_build(self):
        data = {"tasks": [{"type": "backup", "cluster": "1", "hour": 4, "minute": 30,
                           "days": "*", "enabled": True}],
                "watchdog": {"enabled": True, "clusters": ["1", "2"], "interval": 5}}
        block = agent.build_cron_block(data)
        self.assertIn(agent.AUTOMATION_MARK_BEGIN, block)
        self.assertIn("30 4 * * *", block)
        self.assertIn("cron backup --cluster 1", block)
        self.assertIn("*/5 * * * *", block)
        self.assertIn("--clusters 1,2", block)


if __name__ == "__main__":
    unittest.main()

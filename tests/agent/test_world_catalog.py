# -*- coding: utf-8 -*-
import io
import os
import zipfile

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent

SOURCE = r'''
local size_descriptions = {
  {text=STRINGS.UI.SANDBOXMENU.SMALL, data="small"},
  -- {text="hidden", data="hidden"},
  {text=STRINGS.UI.SANDBOXMENU.DEFAULT, data="default"},
}
local frequency_descriptions = {
  {text=STRINGS.UI.SANDBOXMENU.NEVER, data="never"},
  {text=STRINGS.UI.SANDBOXMENU.ALWAYS, data="always"},
}
local boolean_descriptions = {{text="on",data=true},{text="off",data=false}}
local number_descriptions = {{text="instant",data=0},{text="thirty",data=30}}
local WORLDGEN_GROUP = {misc = {order=1,text=STRINGS.UI.SANDBOXMENU.WORLD,items={
  world_size={value="default",desc=size_descriptions,world={"forest","cave"}},
  task_set={value="default",desc=tasksets.GetGenTaskLists,world={"forest","cave"}},
}}}
local WORLDSETTINGS_GROUP = {bosses = {order=1,text=STRINGS.UI.SANDBOXMENU.BOSSES,desc=frequency_descriptions,items={
  deerclops={value="default",world={"forest"}},
  flag={value=false,desc=boolean_descriptions,world={"cave"}},
  delay={value=0,desc=number_descriptions},
}}}
'''


class TestWorldCatalog(AgentTestCase):
    def fixture(self, source=SOURCE):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("scripts/map/customize.lua", source)
            archive.writestr("scripts/languages/chinese_s.po", u'''msgctxt "STRINGS.UI.CUSTOMIZATIONSCREEN.DEERCLOPS"
msgid "Deerclops"
msgstr "独眼巨鹿"

msgctxt "STRINGS.UI.SANDBOXMENU.NEVER"
msgid "Never"
msgstr "无"

msgctxt "STRINGS.UI.SANDBOXMENU.ALWAYS"
msgid "Always"
msgstr "大量"

msgctxt "STRINGS.UI.SANDBOXMENU.SLIDELONG"
msgid "Long"
msgstr "长"

msgctxt "STRINGS.UI.SANDBOXMENU.DAY"
msgid "Day"
msgstr "白天"
''')
            archive.writestr("scripts/map/tasksets/forest.lua", 'AddTaskSet("default",{name="Forest",location="forest"})')
            archive.writestr("scripts/map/tasksets/caves.lua", 'local cave_data={name="Cave",location="cave"}\nAddTaskSet("cave_default",cave_data)')
        stream.seek(0)
        return stream

    def test_complete_catalog_uses_native_types_and_ignores_commented_options(self):
        with zipfile.ZipFile(self.fixture()) as archive:
            groups = agent.parse_installed_world_catalog(archive)
        items = {item["key"]: item for group in groups for item in group["items"]}
        self.assertEqual(set(items), {"world_size", "task_set", "deerclops", "flag", "delay"})
        self.assertEqual(items["deerclops"]["label"], u"独眼巨鹿")
        self.assertEqual(items["deerclops"]["options"], [["never", u"无"], ["always", u"大量"]])
        self.assertEqual(items["world_size"]["options"], [["small", "small"], ["default", "default"]])
        self.assertIs(items["flag"]["options"][1][0], False)
        self.assertEqual(items["delay"]["options"][0][0], 0)
        self.assertEqual(items["task_set"]["shardOptions"]["caves"], [["cave_default", "Cave"]])

    def test_installed_catalog_and_empty_server_fallback(self):
        self.assertEqual(agent.get_world_catalog()["source"], "fallback")
        path = os.path.join(agent.dst_root(), "data", "databundles", "scripts.zip")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as handle:
            handle.write(self.fixture().getvalue())
        result = agent.get_world_catalog()
        self.assertEqual(result["source"], "installed")
        self.assertEqual(result["count"], 5)

    def test_concatenated_game_labels_are_translated_without_executing_lua(self):
        source = SOURCE.replace('text="instant"', 'text=STRINGS.UI.SANDBOXMENU.SLIDELONG.." "..STRINGS.UI.SANDBOXMENU.DAY')
        with zipfile.ZipFile(self.fixture(source)) as archive:
            groups = agent.parse_installed_world_catalog(archive)
        items = {item["key"]: item for group in groups for item in group["items"]}
        self.assertEqual(items["delay"]["options"][0], [0, u"长 白天"])
        unsafe = SOURCE.replace('text="instant"', 'text=os.execute("unexpected")')
        with zipfile.ZipFile(self.fixture(unsafe)) as archive:
            groups = agent.parse_installed_world_catalog(archive)
        delay = next(item for group in groups for item in group["items"] if item["key"] == "delay")
        self.assertEqual(delay["options"][0], [0, "0"])

    def test_builtin_catalog_covers_current_settings_and_native_defaults(self):
        result = agent.get_world_catalog()
        items = {item["key"]: item for group in result["catalog"] for item in group["items"]}
        for key in ("bat_boss", "rocky_boss", "cave_vent_mite", "basicresource_regrowth", "balatro"):
            self.assertIn(key, items)
            self.assertTrue(items[key]["options"])
        self.assertEqual(items["bat_boss"]["shard"], "caves")
        self.assertEqual(items["ghostenabled"]["default"], "always")
        self.assertEqual(result["defaults"]["ghostenabled"], "always")
        self.assertGreaterEqual(result["count"], 248)

    def test_world_settings_keep_boolean_number_and_explicit_default_values(self):
        self.make_cluster(caves=False)
        result = agent.op_cluster_world_set({"name": "1", "shards": ["Master"],
                                            "overrides": {"flag": False, "delay": 30, "world_size": "default"}}, self.ctx())
        overrides = result["worlds"]["Master"]["overrides"]
        self.assertIs(overrides["flag"], False)
        self.assertEqual(overrides["delay"], 30)
        self.assertEqual(overrides["world_size"], "default")
        result = agent.op_cluster_world_set({"name": "1", "shards": ["Master"], "overrides": {"flag": None}}, self.ctx())
        self.assertNotIn("flag", result["worlds"]["Master"]["overrides"])

    def test_world_save_preserves_extra_metadata_and_legacy_templates(self):
        self.make_cluster(caves=False)
        path = os.path.join(agent.shard_dir("1", "Master"), "leveldataoverride.lua")
        os.unlink(agent.world_settings_path("1", "Master"))
        agent.write_atomic(path, 'return {id="CUSTOM", name="World", desc="", location="forest", version=4, override_enabled=true, overrides={grass="rare"}}')
        agent.op_cluster_world_set({"name": "1", "shards": ["Master"], "overrides": {"grass": "always"}}, self.ctx())
        result = agent.parse_level_override(agent.read_text(path))
        self.assertEqual(result["extra"]["id"]["__raw__"], '"CUSTOM"')
        self.assertEqual(result["extra"]["version"]["__raw__"], "4")
        self.assertEqual(result["overrides"]["grass"], "always")
        legacy = agent.parse_level_override('return {{preset="DST_CAVE",override_enabled=true}}')
        self.assertEqual(legacy["preset"], "DST_CAVE")

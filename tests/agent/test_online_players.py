# -*- coding: utf-8 -*-
import json
import os
import re
import threading
import time
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestOnlinePlayers(AgentTestCase):
    def setUp(self):
        super(TestOnlinePlayers, self).setUp()
        agent.ONLINE_PLAYER_CACHE.clear()
        self.make_cluster()
        for shard in agent.SHARDS:
            agent.write_atomic(agent.log_path("1", shard), "")
        self.states = {"Master": {"pid": 101}, "Caves": {"pid": 102}}
        self.rows = {
            "Master": [{"klei": "KU_ground", "name": u"地面 / 玩家😀", "localPlayer": True, "admin": True},
                       {"klei": "KU_cave", "name": u"洞穴玩家", "localPlayer": False}],
            "Caves": [{"klei": "KU_ground", "name": u"地面 / 玩家😀", "localPlayer": False},
                      {"klei": "KU_cave", "name": u"洞穴玩家", "localPlayer": True}],
        }

    def respond(self, name, shard, command, **kwargs):
        marker = re.search(r"__DSTP_ONLINE_[a-f0-9]+:", command).group()
        rows = self.rows[shard]
        with open(agent.log_path(name, shard), "a", encoding="utf8") as handle:
            handle.write("[120:01:02]: " + marker + json.dumps({"players": rows, "count": len(rows)}, ensure_ascii=False) + "\n")
        return 0, ""

    def test_global_lists_are_not_added_or_counted_twice(self):
        with mock.patch.object(agent, "stuff", side_effect=self.respond):
            data = agent.online_players("1", self.states)
        self.assertEqual(data["playerCount"], 2)
        self.assertEqual([p["shard"] for p in data["players"]], ["Master", "Caves"])
        self.assertEqual(data["shards"]["Master"]["playerCount"], 1)
        self.assertEqual(data["shards"]["Caves"]["playerCount"], 1)
        self.assertEqual(data["players"][0]["name"], u"地面 / 玩家😀")
        self.assertTrue(data["players"][0]["admin"])

    def test_stale_secondary_list_does_not_reintroduce_departed_player(self):
        self.rows["Master"] = self.rows["Master"][:1]
        with mock.patch.object(agent, "stuff", side_effect=self.respond):
            data = agent.online_players("1", self.states)
        self.assertEqual(data["playerCount"], 1)
        self.assertNotIn("KU_cave", [p["klei"] for p in data["players"]])

    def test_only_caves_running_is_supported(self):
        with mock.patch.object(agent, "shard_process", side_effect=lambda n, s: self.states[s] if s == "Caves" else None), \
                mock.patch.object(agent, "stuff", side_effect=self.respond):
            data = agent.op_players_list({"name": "1"}, self.ctx())
        self.assertTrue(data["running"])
        self.assertEqual(data["count"], 2)

    def test_revoke_admin_updates_saved_state_while_live_snapshot_is_cached(self):
        path = os.path.join(agent.cluster_dir("1"), "adminlist.txt")
        agent.write_atomic(path, "KU_ground\n")
        agent.write_atomic(os.path.join(agent.shard_dir("1", "Master"), "adminlist.txt"), "KU_ground\n")
        with mock.patch.object(agent, "shard_process", side_effect=lambda n, s: self.states[s]), \
                mock.patch.object(agent, "stuff", side_effect=self.respond) as stuff, \
                mock.patch.object(agent, "is_running", return_value=True):
            before = agent.op_players_list({"name": "1"}, self.ctx())
            self.assertTrue(before["players"][0]["adminConfigured"])
            result = agent.op_players_setList({"name": "1", "kind": "adminlist", "klei": "KU_ground", "enabled": False}, self.ctx())
            after = agent.op_players_list({"name": "1"}, self.ctx())
            self.assertEqual(stuff.call_count, 2)
        self.assertTrue(result["restartRequired"])
        self.assertEqual(result["lists"]["adminlist"], [])
        self.assertEqual(agent.read_text(path), "")
        self.assertTrue(after["players"][0]["admin"])
        self.assertFalse(after["players"][0]["adminConfigured"])
        self.assertTrue(before["players"][0]["adminConfigured"])
        self.assertEqual(agent.read_player_lists("1")["adminlist"], [])

    def test_stopped_room_is_zero_without_query_or_old_log_scan(self):
        agent.write_atomic(agent.log_path("1", "Master"), "Client authenticated: (KU_old) old\n" + "a" * 200000)
        with mock.patch.object(agent, "stuff") as stuff:
            data = agent.online_players("1", {"Master": None, "Caves": None})
        stuff.assert_not_called()
        self.assertEqual(data["playerCount"], 0)
        self.assertTrue(data["playersAvailable"])

    def test_successful_empty_snapshot_is_zero(self):
        self.rows = {"Master": [], "Caves": []}
        with mock.patch.object(agent, "stuff", side_effect=self.respond):
            data = agent.online_players("1", self.states)
        self.assertEqual(data["playerCount"], 0)
        self.assertTrue(data["playersAvailable"])
        self.assertEqual(agent.parse_player_snapshot({"count": 0, "players": {}}), [])

    def test_timeout_is_unknown_not_zero_and_fallback_can_use_caves(self):
        with mock.patch.object(agent, "ONLINE_PLAYER_TIMEOUT", .01), mock.patch.object(agent, "stuff", return_value=(0, "")):
            data = agent.online_players("1", self.states)
        self.assertIsNone(data["playerCount"])
        self.assertFalse(data["playersAvailable"])
        agent.ONLINE_PLAYER_CACHE.clear()
        def secondary(name, shard, command, **kwargs):
            return (1, "failure") if shard == "Master" else self.respond(name, shard, command, **kwargs)
        with mock.patch.object(agent, "stuff", side_effect=secondary):
            data = agent.online_players("1", self.states)
        self.assertEqual(data["playerCount"], 2)
        self.assertFalse(data["shards"]["Master"]["playersAvailable"])

    def test_cache_shared_and_process_restart_invalidates_it(self):
        with mock.patch.object(agent, "stuff", side_effect=self.respond) as stuff:
            agent.online_players("1", self.states)
            agent.online_players("1", self.states)
            self.assertEqual(stuff.call_count, 2)
            self.states["Master"]["pid"] = 999
            agent.online_players("1", self.states)
            self.assertEqual(stuff.call_count, 4)
            self.rows = {"Master": [], "Caves": []}
            agent.ONLINE_PLAYER_CACHE[agent.cluster_dir("1")]["at"] -= 4
            data = agent.online_players("1", self.states)
        self.assertEqual(data["playerCount"], 0)

    def test_concurrent_readers_share_one_query(self):
        results = []
        with mock.patch.object(agent, "stuff", side_effect=self.respond) as stuff:
            threads = [threading.Thread(target=lambda: results.append(agent.online_players("1", self.states))) for _ in range(6)]
            for thread in threads: thread.start()
            for thread in threads: thread.join()
        self.assertEqual(stuff.call_count, 2)
        self.assertEqual([r["playerCount"] for r in results], [2] * 6)

    def test_old_markers_echoes_and_unterminated_responses_are_not_used(self):
        def partial(name, shard, command, **kwargs):
            marker = re.search(r"__DSTP_ONLINE_[a-f0-9]+:", command).group()
            with open(agent.log_path(name, shard), "a", encoding="utf8") as handle:
                handle.write(command + "\n[01:02:03]: __DSTP_ONLINE_old:{\"players\":[],\"count\":0}\n")
                handle.write(marker + '{"players":[],"count":0}')
            return 0, ""
        with mock.patch.object(agent, "ONLINE_PLAYER_TIMEOUT", .01), mock.patch.object(agent, "stuff", side_effect=partial):
            data = agent.online_players("1", self.states)
        self.assertIsNone(data["playerCount"])

    def test_migration_and_character_selection_count_once(self):
        self.rows["Master"][0]["localPlayer"] = False
        self.rows["Master"][1]["localPlayer"] = True
        with mock.patch.object(agent, "stuff", side_effect=self.respond):
            data = agent.online_players("1", self.states)
        self.assertEqual(data["playerCount"], 2)
        self.assertEqual([p["state"] for p in data["players"]], ["connecting", "migrating"])

    def test_invalid_snapshots_are_rejected(self):
        for data in [{}, {"error": "loading"}, {"count": 1, "players": []}, {"count": True, "players": [{}]},
                     {"count": 1, "players": [{"klei": "KU_bad\n"}]}, {"count": 1, "players": [{"klei": "bad"}]}]:
            with self.assertRaises(ValueError): agent.parse_player_snapshot(data)

    def test_log_rotation_and_split_utf8_response(self):
        writers = []
        def split(name, shard, command, **kwargs):
            marker = re.search(r"__DSTP_ONLINE_[a-f0-9]+:", command).group()
            path = agent.log_path(name, shard)
            os.rename(path, path + ".rotated")
            content = ("[01:02:03]: " + marker + json.dumps({"count": len(self.rows[shard]), "players": self.rows[shard]}, ensure_ascii=False) + "\n").encode("utf8")
            cut = content.index(u"地".encode("utf8")) + 1
            with open(path, "wb") as handle: handle.write(content[:cut])
            def complete():
                time.sleep(.01)
                with open(path, "ab") as handle: handle.write(content[cut:])
            writer = threading.Thread(target=complete)
            writer.start(); writers.append(writer)
            return 0, ""
        with mock.patch.object(agent, "stuff", side_effect=split):
            data = agent.online_players("1", self.states)
        for writer in writers: writer.join()
        self.assertEqual(data["playerCount"], 2)

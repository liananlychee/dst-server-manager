# -*- coding: utf-8 -*-
import os
import threading
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestPlayerHistory(AgentTestCase):
    def test_history_merges_logs_legacy_and_existing_lists(self):
        self.make_cluster()
        root = agent.cluster_dir("1")
        old = os.path.join(agent.shard_dir("1", "Caves"), "backup", "server_log", "old.txt")
        agent.write_atomic(old, u"[01:00:00]: Client authenticated: (KU_one) 旧昵称\n[01:01:00]: Client authenticated: (KU_cave) 洞穴玩家\n")
        os.utime(old, (1, 1))
        agent.write_atomic(agent.log_path("1", "Master"), u"[02:00:00]: Client authenticated: (KU_one) 新昵称\n[03:00:00]: Client authenticated: (KU_one) 新昵称\n")
        agent.write_atomic(agent.log_path("1", "Caves", True), u"[Say] (KU_chat) 聊天玩家: hello\n")
        agent.write_atomic(os.path.join(root, "name_list.txt"), u"(KU_legacy) 旧脚本玩家\n")
        agent.write_atomic(os.path.join(root, "adminlist.txt"), "KU_manual\n")
        self.make_cluster("2")
        agent.write_atomic(agent.log_path("2", "Master"), "Client authenticated: (KU_other) other cluster")
        result = agent.op_players_history({"name": "1"}, self.ctx())
        players = {item["klei"]: item for item in result["players"]}
        self.assertEqual(set(players), {"KU_one", "KU_cave", "KU_chat", "KU_legacy", "KU_manual"})
        self.assertEqual(players["KU_one"]["name"], u"新昵称")
        self.assertEqual(players["KU_one"]["aliases"], [u"旧昵称", u"新昵称"])
        self.assertEqual(players["KU_cave"]["shards"], ["Caves"])
        self.assertEqual(result["lists"]["adminlist"], ["KU_manual"])

    def test_reloading_history_sees_new_log_records(self):
        self.make_cluster(caves=False)
        path = agent.log_path("1", "Master")
        agent.write_atomic(path, u"Client authenticated: (KU_first) 甲\n")
        self.assertEqual(len(agent.op_players_history({"name": "1"}, self.ctx())["players"]), 1)
        with open(path, "a") as handle:
            handle.write("Client authenticated: (KU_second) second\n")
        self.assertEqual(len(agent.op_players_history({"name": "1"}, self.ctx())["players"]), 2)

    def test_current_server_lists_take_precedence_over_legacy_shard_files(self):
        self.make_cluster()
        agent.write_atomic(os.path.join(agent.cluster_dir("1"), "adminlist.txt"), "KU_owner\n")
        agent.write_atomic(os.path.join(agent.shard_dir("1", "Master"), "adminlist.txt"), "KU_old\n")
        result = agent.op_cluster_config_get({"name": "1"}, self.ctx())
        self.assertEqual(result["playerLists"]["adminlist"], ["KU_owner"])
        self.assertEqual(result["lists"]["Caves"]["adminlist"], ["KU_owner"])

    def test_legacy_lists_migrate_and_removal_stays_removed(self):
        self.make_cluster()
        canonical = os.path.join(agent.cluster_dir("1"), "whitelist.txt")
        os.remove(canonical)
        agent.write_atomic(os.path.join(agent.shard_dir("1", "Master"), "whitelist.txt"), "KU_one\n")
        agent.write_atomic(os.path.join(agent.shard_dir("1", "Caves"), "whitelist.txt"), "KU_two\n")
        with mock.patch.object(agent, "is_running", return_value=False):
            result = agent.op_players_setList({"name": "1", "kind": "whitelist", "klei": "KU_one", "enabled": False}, self.ctx())
        self.assertEqual(result["lists"]["whitelist"], ["KU_two"])
        self.assertEqual(agent.read_player_lists("1")["whitelist"], ["KU_two"])
        self.assertEqual(agent.read_text(canonical), "KU_two\n")

    def test_delta_updates_preserve_existing_members_and_other_lists(self):
        self.make_cluster()
        root = agent.cluster_dir("1")
        with open(os.path.join(root, "adminlist.txt"), "w") as handle:
            handle.write("KU_owner\n")
        agent.write_atomic(os.path.join(root, "blocklist.txt"), "KU_blocked\n")
        with mock.patch.object(agent, "is_running", return_value=True):
            result = agent.op_players_setList({"name": "1", "kind": "adminlist", "klei": "KU_friend", "enabled": True}, self.ctx())
        self.assertEqual(result["lists"]["adminlist"], ["KU_owner", "KU_friend"])
        self.assertEqual(result["lists"]["blocklist"], ["KU_blocked"])
        self.assertTrue(result["restartRequired"])
        self.assertEqual(agent.read_text(os.path.join(root, "adminlist.txt.bak")), "KU_owner\n")

    def test_concurrent_additions_are_merged(self):
        self.make_cluster(caves=False)
        errors = []
        def add(userid):
            try:
                agent.op_players_setList({"name": "1", "kind": "adminlist", "klei": userid, "enabled": True}, self.ctx())
            except Exception as exc:
                errors.append(exc)
        with mock.patch.object(agent, "is_running", return_value=False):
            threads = [threading.Thread(target=add, args=("KU_%d" % index,)) for index in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(set(agent.read_player_lists("1")["adminlist"]), {"KU_%d" % index for index in range(8)})

    def test_old_config_entrypoint_writes_canonical_lists(self):
        self.make_cluster()
        agent.op_cluster_config_set({"name": "1", "lists": {"Master": {"adminlist": ["KU_one", "KU_one"]}}}, self.ctx())
        self.assertEqual(agent.read_text(os.path.join(agent.cluster_dir("1"), "adminlist.txt")), "KU_one\n")
        self.assertFalse(os.path.exists(os.path.join(agent.shard_dir("1", "Master"), "adminlist.txt")))
        before = agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini"))
        with self.assertRaises(agent.AgentError):
            agent.op_cluster_config_set({"name": "1", "cluster": {"NETWORK.cluster_name": "bad"}, "lists": {"Master": {"adminlist": ["invalid"]}}}, self.ctx())
        self.assertEqual(agent.read_text(os.path.join(agent.cluster_dir("1"), "cluster.ini")), before)

    def test_announcement_names_have_no_log_prefix(self):
        item = agent.player_identity("[01:02:03]: Join announce: A / B / KU_one / 7656119 / is now connected")
        self.assertEqual(item, {"klei": "KU_one", "name": "A / B"})

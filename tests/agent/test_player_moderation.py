# -*- coding: utf-8 -*-
import json
import os
import re
import subprocess
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestPlayerModeration(AgentTestCase):
    def setUp(self):
        super(TestPlayerModeration, self).setUp()
        self.make_cluster()
        self.connected = True
        self.available = True
        self.disconnect = True
        self.receipts = True
        self.reject = False
        self.delivery_error = False
        self.unknown_after = False
        self.rewrite_bans = False
        self.commands = []
        for shard in agent.SHARDS:
            agent.write_atomic(agent.log_path("1", shard), "old log\n")
        self.patches = [
            mock.patch.object(agent, "shard_process", side_effect=lambda n, s: {"pid": 100 if s == "Master" else 101}),
            mock.patch.object(agent, "online_players", side_effect=self.snapshot),
            mock.patch.object(agent, "stuff", side_effect=self.respond),
            mock.patch.object(agent, "PLAYER_MODERATION_RECEIPT_TIMEOUT", .01),
            mock.patch.object(agent, "PLAYER_MODERATION_VERIFY_TIMEOUT", .01),
            mock.patch.object(agent.time, "sleep"),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        super(TestPlayerModeration, self).tearDown()

    def snapshot(self, *args, **kwargs):
        return {"playersAvailable": self.available and not (self.unknown_after and self.commands),
                "players": [{"klei": "KU_player", "admin": True, "shards": ["Caves"]}] if self.connected else []}

    def respond(self, name, shard, command):
        self.commands.append((shard, command))
        if self.delivery_error:
            return 1, "screen unavailable"
        marker = re.search(r"__DSTP_MODERATE_[a-f0-9]+:", command).group()
        with open(agent.log_path(name, shard), "a") as stream:
            # An echoed command is not an execution receipt.
            stream.write('[00:01:01]: RemoteCommandInput: "' + command + '"\n')
            stream.write('[00:01:01]: __DSTP_MODERATE_old:{"ok":true}\n')
            if self.receipts:
                stream.write('[00:01:02]: ' + marker + json.dumps({"ok": not self.reject, "error": "native rejected" if self.reject else None}) + '\n')
        if self.receipts and not self.reject:
            if self.disconnect:
                self.connected = False
            if self.rewrite_bans and 'TheNet:Ban(' in command:
                with open(os.path.join(agent.cluster_dir(name), "blocklist.txt"), "w") as stream:
                    stream.write("KU_player\n")
        return 0, ""

    def moderate(self, action="kick", **params):
        return agent.op_players_moderate(dict(name="1", klei="KU_player", action=action, **params), self.ctx())

    def test_kick_uses_native_api_and_confirms_departure_in_correct_world(self):
        before = agent.read_player_lists("1")
        result = self.moderate()
        self.assertEqual(result["status"], "done")
        self.assertIs(result["disconnected"], True)
        self.assertEqual(self.commands[0][0], "Caves")
        self.assertTrue(all('TheNet:Kick("KU_player")' in c and 'c_kick(' not in c for s, c in self.commands))
        self.assertEqual(agent.read_player_lists("1"), before)

    def test_ban_uses_native_api_preserves_other_bans_and_privileges(self):
        agent.write_player_lists("1", {"blocklist": ["KU_old"], "adminlist": ["KU_admin"], "whitelist": ["KU_allowed"]})
        self.rewrite_bans = True
        result = self.moderate("ban")
        self.assertEqual(result["status"], "done")
        self.assertTrue(all('TheNet:Ban("KU_player")' in c for s, c in self.commands))
        lists = agent.read_player_lists("1")
        self.assertEqual(lists["blocklist"], ["KU_old", "KU_player"])
        self.assertEqual(lists["adminlist"], ["KU_admin"])
        self.assertEqual(lists["whitelist"], ["KU_allowed"])

    def test_queued_but_unexecuted_command_is_not_success(self):
        self.receipts = False
        with self.assertRaises(agent.AgentError) as caught:
            self.moderate()
        self.assertEqual(caught.exception.code, "moderation_failed")
        self.assertIn(u"游戏未确认", caught.exception.message)

    def test_native_failure_does_not_silently_create_persistent_ban(self):
        self.reject = True
        with self.assertRaises(agent.AgentError):
            self.moderate("ban")
        self.assertEqual(agent.read_player_lists("1")["blocklist"], [])

    def test_screen_delivery_failure_is_reported(self):
        self.delivery_error = True
        with self.assertRaises(agent.AgentError) as caught:
            self.moderate()
        self.assertIn(u"发送失败", caught.exception.message)

    def test_persistent_ban_write_failure_is_reported_as_partial_action(self):
        with mock.patch.object(agent, "persist_player_ban", side_effect=OSError("disk full")):
            with self.assertRaises(agent.AgentError) as caught:
                self.moderate("ban")
        self.assertEqual(caught.exception.code, "ban_persist_failed")
        self.assertIn(u"游戏已收到", caught.exception.message)

    def test_still_online_is_unconfirmed_not_success(self):
        self.disconnect = False
        result = self.moderate()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIs(result["disconnected"], False)
        self.assertIn(u"仍在线", result["message"])

    def test_snapshot_failure_after_ack_does_not_claim_departure(self):
        self.unknown_after = True
        result = self.moderate("ban")
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIsNone(result["disconnected"])
        self.assertIn("KU_player", agent.read_player_lists("1")["blocklist"])

    def test_unavailable_initial_snapshot_cancels_kick(self):
        self.available = False
        with self.assertRaises(agent.AgentError) as caught:
            self.moderate()
        self.assertEqual(caught.exception.code, "players_unavailable")
        self.assertEqual(self.commands, [])

    def test_stopped_room_and_already_offline_handled_without_live_commands(self):
        self.connected = False
        self.assertEqual(self.moderate()["status"], "done")
        self.assertEqual(self.commands, [])
        with mock.patch.object(agent, "shard_process", return_value=None):
            result = self.moderate("ban")
        self.assertIn("KU_player", agent.read_player_lists("1")["blocklist"])
        self.assertEqual(result["status"], "done")
        self.assertEqual(self.commands, [])

    def test_invalid_id_or_action_rejected_before_any_command(self):
        for params in [{"klei": 'KU_player");c_shutdown()--', "action": "kick"}, {"klei": "KU_player", "action": "delete"}]:
            with self.assertRaises(agent.AgentError):
                agent.op_players_moderate(dict(name="1", **params), self.ctx())
        self.assertEqual(self.commands, [])

    def test_duplicate_operation_rejected_without_queuing(self):
        self.assertTrue(agent.PLAYER_MODERATION_LOCK.acquire(False))
        try:
            with self.assertRaises(agent.AgentError) as caught:
                self.moderate()
            self.assertEqual(caught.exception.code, "busy")
        finally:
            agent.PLAYER_MODERATION_LOCK.release()
        self.assertEqual(self.commands, [])

    def test_generated_lua_accepts_nil_return_from_native_api(self):
        binary = agent.lua_binary()
        if not binary:
            self.skipTest("Lua is not installed")
        for action, method in [("kick", "Kick"), ("ban", "Ban")]:
            agent.moderate_player_in_world("1", "Master", "KU_player", action)
            command = self.commands[-1][1]
            stub = ('TheNet={%s=function(self,id) assert(id=="KU_player"); return nil end}; '
                    'require=function() return {encode=function(t) assert(t.ok==true);return "receipt-ok" end} end; ' % method)
            result = subprocess.run([binary, "-e", stub + command], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"receipt-ok", result.stdout)

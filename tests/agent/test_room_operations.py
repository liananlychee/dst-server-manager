# -*- coding: utf-8 -*-
import os
import threading
from unittest import mock
from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestRoomOperations(AgentTestCase):
    def setUp(self):
        super(TestRoomOperations, self).setUp()
        with mock.patch.object(agent, "shard_process", return_value=None):
            self.make_cluster()
        self.events = []
        self.context = agent.Ctx(self.events.append, 1)

    def test_start_progress_is_correlated_and_includes_both_worlds(self):
        with mock.patch.object(agent, "is_running", return_value=False), \
                mock.patch.object(agent, "op_mods_download") as download, \
                mock.patch.object(agent, "start_shard", side_effect=lambda n,s,c,wait: {"shard":s,"state":"ok","message":"ready"}), \
                mock.patch.object(agent, "cluster_info", return_value={"running":True}):
            result = agent.op_server_start({"name":"1","requestId":"request-one","options":{"downloadMods":True}},self.context)
        self.assertEqual(len(result["results"]),2)
        download.assert_called_once()
        progress=[e for e in self.events if e["event"]=="server.progress"]
        self.assertTrue(all(e["name"]=="1" and e["requestId"]=="request-one" for e in progress))
        self.assertIn("mods",[e["stage"] for e in progress])
        self.assertEqual([e["shard"] for e in progress if e["stage"]=="starting"],["Master","Caves"])
        self.assertEqual(progress[-1]["stage"],"ready")

    def test_repeated_start_does_not_restart_or_update_running_worlds(self):
        with mock.patch.object(agent, "is_running", return_value=True), \
                mock.patch.object(agent, "start_shard") as start, \
                mock.patch.object(agent, "stop_shard") as stop, \
                mock.patch.object(agent, "op_mods_download") as download, \
                mock.patch.object(agent, "cluster_info", return_value={"running":True}):
            result=agent.op_server_start({"name":"1","options":{"downloadMods":True}},self.context)
        start.assert_not_called()
        stop.assert_not_called()
        download.assert_not_called()
        self.assertTrue(all(item["state"]=="ok" for item in result["results"]))

    def test_caves_ready_finishes_without_waiting_for_registration_timeout(self):
        with mock.patch.object(agent, "server_binary", return_value=(self.home, "fake-game")), \
                mock.patch.object(agent, "run", return_value=(0, "")), \
                mock.patch.object(agent, "time") as clock, \
                mock.patch.object(agent, "read_from", return_value=("[00:00:35]: [Shard] secondary shard LUA is now ready!\n", 100)) as read, \
                mock.patch.object(agent, "is_running", return_value=True):
            clock.time.side_effect = [0, 0, 2]
            result = agent.start_shard("1", "Caves", self.context, wait=1)
        self.assertEqual(result["state"], "ok")
        self.assertEqual(result["message"], u"从世界已就绪")
        read.assert_called_once()

    def test_concurrent_start_rejected_without_queuing_second_restart(self):
        entered=threading.Event()
        release=threading.Event()
        failures=[]
        def starting(name,shard,ctx,wait):
            entered.set()
            self.assertTrue(release.wait(3))
            return {"shard":shard,"state":"ok","message":"ready"}
        def first():
            try:agent.op_server_start({"name":"1","shards":["Master"]},self.context)
            except Exception as error:failures.append(error)
        with mock.patch.object(agent,"is_running",return_value=False), \
                mock.patch.object(agent,"start_shard",side_effect=starting) as start, \
                mock.patch.object(agent,"cluster_info",return_value={}):
            thread=threading.Thread(target=first)
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(agent.AgentError) as caught:
                    agent.op_server_start({"name":"1","shards":["Master"]},self.ctx())
                self.assertEqual(caught.exception.code,"busy")
            finally:
                release.set()
                thread.join(4)
        self.assertFalse(failures)
        self.assertEqual(start.call_count,1)

    def test_mod_validation_does_not_write_files_and_fails_before_restart(self):
        paths=[os.path.join(agent.shard_dir("1",s),"modoverrides.lua") for s in agent.SHARDS]
        before=[agent.read_text(p) for p in paths]
        with mock.patch.object(agent,"validate_lua",side_effect=agent.AgentError("invalid Lua")):
            with self.assertRaises(agent.AgentError):
                agent.op_mods_validate({"name":"1"},self.ctx())
        self.assertEqual([agent.read_text(p) for p in paths],before)


    def test_restart_aborts_if_a_world_could_not_stop(self):
        with mock.patch.object(agent,"op_server_stop",return_value={"results":[{"stopped":False}]}), \
                mock.patch.object(agent,"op_server_start") as start:
            with self.assertRaises(agent.AgentError) as caught:
                agent.op_server_restart({"name":"1"},self.context)
        self.assertEqual(caught.exception.code,"stop_failed")
        start.assert_not_called()

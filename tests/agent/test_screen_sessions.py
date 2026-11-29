# -*- coding: utf-8 -*-
import os
from unittest import mock
from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestScreenSessions(AgentTestCase):
    DATED = ("There are screens on:\n"
             "\t21336.洞穴 1\t(11/29/26 12:48:27)\t(Detached)\n"
             "\t21301.地面 1\t(11/29/26 12:47:51)\t(Detached)\n"
             "2 Sockets in /run/screen/S-root.\n")

    def setUp(self):
        super(TestScreenSessions, self).setUp()
        agent.invalidate_sessions()

    def parse(self, output):
        with mock.patch.object(agent, "run", return_value=(0, output)):
            return agent.screen_sessions()

    def test_real_screen_49_timestamp_is_not_part_of_room_name(self):
        sessions = self.parse(self.DATED)
        self.assertEqual(sessions, [{"pid":21336,"name":u"洞穴 1","state":"Detached"},
                                    {"pid":21301,"name":u"地面 1","state":"Detached"}])
        self.assertTrue(agent.session_exists("1", "Master", sessions))
        self.assertTrue(agent.session_exists("1", "Caves", sessions))
        self.assertFalse(agent.session_exists("10", "Master", sessions))

    def test_older_output_without_timestamp_still_works(self):
        self.assertEqual(self.parse("\t234.地面 1\t(Detached)\n"),
                         [{"pid":234,"name":u"地面 1","state":"Detached"}])

    def test_status_variants_and_date_formats(self):
        for state in ["Detached", "Attached", "Dead ???", "Multiple"]:
            for timestamp in ["11/29/26 12:48:27", "2026-11-29 12:48:27"]:
                line = "234.地面 1\t(%s)\t(%s)\n" % (timestamp, state)
                self.assertEqual(self.parse(line), [{"pid":234,"name":u"地面 1","state":state}])

    def test_literal_parentheses_and_spaces_in_name_are_preserved(self):
        self.assertEqual(self.parse("234.地面 east (test)\t(11/29/26 12:48:27)\t(Attached)\n"),
                         [{"pid":234,"name":u"地面 east (test)","state":"Attached"}])

    def test_headers_errors_and_malformed_rows_are_not_sessions(self):
        self.assertEqual(self.parse("No Sockets found in /run/screen/S-root.\nThere are screens on:\nabc.地面 1 (Detached)\n234.地面 1 (Unknown)\n"), [])

    def test_c_locale_preserves_existing_environment(self):
        with mock.patch.dict(os.environ, {"HOME":"/fixture/home", "SCREENDIR":"/fixture/screen"}), \
                mock.patch.object(agent, "run", return_value=(1, "No Sockets found")) as run:
            self.assertEqual(agent.screen_sessions(), [])
        options = run.call_args[1]
        self.assertEqual(options["env"]["LC_ALL"], "C")
        self.assertEqual(options["env"]["HOME"], "/fixture/home")
        self.assertEqual(options["env"]["SCREENDIR"], "/fixture/screen")

    def test_dated_session_can_save_and_shutdown_without_kill(self):
        active = [True]
        calls = []
        def execute(command, **options):
            calls.append(command)
            if command == ["screen", "-ls"]:
                return 0, self.DATED if active[0] else "No Sockets found"
            if command[:2] == ["screen", "-S"] and command[-1] == "c_shutdown(true)\n":
                active[0] = False
            return 0, ""
        with mock.patch.object(agent, "run", side_effect=execute), \
                mock.patch.object(agent, "shard_process", side_effect=lambda n,s: {"pid":21302} if active[0] else None), \
                mock.patch.object(agent, "screen_sessions_cached", side_effect=lambda: agent.screen_sessions()), \
                mock.patch.object(agent.time, "sleep"):
            result = agent.stop_shard("1", "Master", self.ctx(), announce=None)
        self.assertTrue(result["stopped"])
        self.assertIn(["screen","-S",u"地面 1","-p","0","-X","stuff","c_save()\n"], calls)
        self.assertIn(["screen","-S",u"地面 1","-p","0","-X","stuff","c_shutdown(true)\n"], calls)
        self.assertFalse(any(command[0] == "kill" for command in calls))

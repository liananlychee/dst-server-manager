# -*- coding: utf-8 -*-
import os
import sys
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


class TestCommandOutput(AgentTestCase):
    def test_invalid_log_bytes_do_not_abort_stream_or_lose_following_lines(self):
        lines = []
        code, output = agent.run([sys.executable, "-c", "import os; os.write(1,b'before\\noption:\\x83\\nSUCCESS: complete\\n')"],
                                 stream=lines.append, timeout=5)
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["before", "option:\ufffd", "SUCCESS: complete"])
        self.assertEqual(output, "\n".join(lines))

    def test_nonzero_exit_and_invalid_stderr_still_report_failure(self):
        code, output = agent.run([sys.executable, "-c", "import os; os.write(2,b'error:\\x83\\n'); raise SystemExit(7)"], timeout=5)
        self.assertEqual(code, 7)
        self.assertIn("error:", output)

    def test_utf8_output_across_writes_preserves_chinese(self):
        code, output = agent.run([sys.executable, "-c", "import os; data='模组下载完成'.encode('utf8'); [os.write(1,bytes([n])) for n in data]"], timeout=5)
        self.assertEqual(code, 0)
        self.assertEqual(output, u"模组下载完成")

    def test_utf8_input_and_output_independent_of_process_locale(self):
        code, output = agent.run([sys.executable, "-c", "import os,sys; os.write(1,sys.stdin.buffer.read())"],
                                 input_text=u"世界设置：长秋季\n", env={"LC_ALL": "C"}, timeout=5)
        self.assertEqual(code, 0)
        self.assertEqual(output, u"世界设置：长秋季")

    def test_mod_download_uses_return_code_despite_binary_option_log(self):
        self.make_cluster(caves=False)
        binary = os.path.join(self.home, "fake-game")
        with open(binary, "w") as handle:
            handle.write('#!%s\nimport os\nos.write(1,b"SUCCESS: Loaded modoverrides.lua\\nkey:\\x83\\nUpdate complete\\n")\n' % sys.executable)
        os.chmod(binary, 0o700)
        events = []
        with mock.patch.object(agent, "server_binary", return_value=(self.home, binary)), \
                mock.patch.object(agent, "op_mods_sync_setup"):
            result = agent.op_mods_download({"name": "1", "shards": ["Master"]}, agent.Ctx(events.append, 1))
        self.assertEqual(result["results"], [{"shard": "Master", "code": 0}])
        self.assertTrue(any("Update complete" in item.get("text", "") for item in events))

# -*- coding: utf-8 -*-
import copy
import io
import json
import os
import tarfile
from types import SimpleNamespace
from unittest import mock

from tests.agent.test_agent import AgentTestCase
import dst_agent as agent


def health(packages=True, steam=True, game=True, can_deploy=True):
    checks = [{"id": key, "label": key, "ok": value, "required": True, "group": group, "fixable": True, "detail": key}
              for key, value, group in (("screen", packages, "packages"), ("steamcmd", steam, "steamcmd"), ("game", game, "game"), ("game.version", game, "game"))]
    return {"ready": packages and steam and game, "checks": checks,
            "deployment": {"canDeploy": can_deploy, "blockers": [] if can_deploy else ["架构不支持"], "needsPackages": not packages, "needsPrivilege": not packages, "methods": ["auto", "su"]}, "system": {}}


class TestEnvironmentChecks(AgentTestCase):
    def info(self):
        return {"arch": "x86_64", "os": "Debian test", "cpuCores": 2, "cpuModel": "test",
                "tools": {"screen": True, "curl": True, "wget": True, "tar": True, "root": False, "sudo": False, "crontab": True, "packageManager": "apt-get"},
                "steamcmd": True, "gameInstalled": True, "gameVersion": "12345", "disk": {"free": 10 * 1024 ** 3}, "mem": {"total": 6 * 1024 ** 3, "free": 5 * 1024 ** 3}}

    def check(self, info, binary=None, network=False):
        with mock.patch.object(agent, "op_system_info", return_value=info), \
                mock.patch.object(agent, "which", return_value="/usr/bin/tool"), \
                mock.patch.object(agent.os.path, "isfile", return_value=True), \
                mock.patch.object(agent, "environment_32bit_runtime", return_value={"loader": True, "libstdcpp": True}), \
                mock.patch.object(agent, "environment_binary", return_value=binary or {"ok": True, "missing": [], "detail": "ok"}), \
                mock.patch.object(agent, "environment_network", return_value=[{"id": "network.steam", "label": "网络", "ok": False, "required": False, "group": "network", "detail": "timeout", "fixable": False}]):
            return agent.op_env_check({"network": network}, self.ctx())

    def test_non_root_with_complete_dependencies_is_runtime_ready(self):
        result = self.check(self.info(), network=True)
        self.assertTrue(result["ready"])
        self.assertFalse(result["deployment"]["needsPrivilege"])
        self.assertFalse(next(item for item in result["checks"] if item["id"] == "privilege")["ok"])
        self.assertFalse(result["checks"][-1]["ok"])

    def test_missing_version_or_libraries_cannot_be_ready(self):
        info = self.info()
        info["gameVersion"] = ""
        self.assertFalse(self.check(info)["ready"])
        result = self.check(self.info(), {"ok": False, "missing": ["libcurl-gnutls.so.4"], "detail": "missing"})
        self.assertFalse(result["ready"])
        self.assertTrue(result["deployment"]["needsPackages"])
        self.assertTrue(result["deployment"]["needsPrivilege"])

    def test_hardware_and_disk_block_before_installation(self):
        for key in ("arch", "disk", "mem"):
            info = self.info()
            if key == "arch":
                info[key] = "aarch64"
            elif key == "disk":
                info[key]["free"] = 1024
            else:
                info[key]["total"] = 512 * 1024 ** 2
            self.assertFalse(self.check(info)["deployment"]["canDeploy"])
        info=self.info()
        info.update(gameInstalled=False,gameVersion="")
        info["disk"]["free"]=6*1024**3
        self.assertFalse(self.check(info)["deployment"]["canDeploy"])

    def test_existing_binary_with_missing_dynamic_library_fails(self):
        with mock.patch.object(agent.os.path, "isfile", return_value=True), \
                mock.patch.object(agent.os, "access", return_value=True), \
                mock.patch.object(agent, "which", return_value="ldd"), \
                mock.patch.object(agent, "run", return_value=(0, "libcurl-gnutls.so.4 => not found\nlibc.so.6 => /lib/libc.so.6")):
            result = agent.environment_binary("/test/game")
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing"], ["libcurl-gnutls.so.4"])

    def test_fresh_public_uses_default_branch_and_existing_install_can_reset_beta(self):
        agent.write_atomic(agent.steamcmd_binary(), "fixture")
        context=self.ctx()
        context.run=mock.Mock(return_value=(0,"Success!"))
        agent.op_game_update({"beta":""},context)
        self.assertNotIn("-beta",context.run.call_args[0][0])
        agent.write_atomic(os.path.join(agent.dst_root(),"version.txt"),"old-beta")
        agent.op_game_update({"beta":""},context)
        self.assertIn("-beta public",context.run.call_args[0][0])


class TestEnvironmentDeploy(AgentTestCase):
    def setUp(self):
        super(TestEnvironmentDeploy, self).setUp()
        self.events = []
        self.context = agent.Ctx(self.events.append, 1)
        self.context.run = mock.Mock(return_value=(0, "ok"))
        self.current = {"packages": False, "steam": False, "game": False}
        patch = mock.patch.object(agent, "op_env_check", side_effect=lambda *args, **kwargs: health(**self.current))
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(agent, "cluster_names", return_value=[])
        patch.start()
        self.addCleanup(patch.stop)

    def install(self, params, ctx):
        for step in params["steps"]:
            self.current["steam" if step == "steamcmd" else step] = True
        return health(**self.current)

    def test_blank_deploy_all_stages_and_no_secret_persistence(self):
        with mock.patch.object(agent, "op_env_install", side_effect=self.install) as install, \
                mock.patch.object(agent, "privileged_run", return_value=(0, "")) as root:
            result = agent.op_env_deploy({"auth": {"method": "su", "password": "fixture-secret"}}, self.context)
        self.assertTrue(result["ok"])
        self.assertEqual([call[0][0]["steps"] for call in install.call_args_list], [["packages"], ["steamcmd"], ["game"]])
        root.assert_called_once()
        self.assertEqual([step["status"] for step in result["deployment"]["steps"]], ["done"] * 5)
        self.assertNotIn("fixture-secret", agent.read_text(os.path.join(agent.panel_dir(), "deployment.json")))
        self.assertNotIn("fixture-secret", json.dumps(self.events))
        self.assertEqual(self.context.secrets, [])

    def test_ready_server_is_idempotent_and_does_not_touch_running_rooms(self):
        self.current = {"packages": True, "steam": True, "game": True}
        with mock.patch.object(agent, "op_env_install") as install, \
                mock.patch.object(agent, "privileged_run") as root, \
                mock.patch.object(agent, "cluster_names", return_value=["1"]), \
                mock.patch.object(agent, "default_shards", return_value=["Master"]), \
                mock.patch.object(agent, "is_running", return_value=True):
            result = agent.op_env_deploy({}, self.context)
        self.assertTrue(result["ok"])
        self.assertEqual([row["status"] for row in result["deployment"]["steps"]][1:4], ["skipped"] * 3)
        install.assert_not_called()
        root.assert_not_called()
        self.context.run.assert_not_called()

    def test_failure_retains_stage_and_retry_resumes_missing_game(self):
        def partial(params, ctx):
            if params["steps"] == ["game"]:
                raise agent.AgentError("Steam network failed")
            return self.install(params, ctx)
        with mock.patch.object(agent, "op_env_install", side_effect=partial), mock.patch.object(agent, "privileged_run", return_value=(0, "")):
            result = agent.op_env_deploy({}, self.context)
        self.assertFalse(result["ok"])
        self.assertEqual(result["deployment"]["stage"], "game")
        self.assertEqual(self.current, {"packages": True, "steam": True, "game": False})
        with mock.patch.object(agent, "op_env_install", side_effect=self.install) as install:
            result = agent.op_env_deploy({}, self.context)
        self.assertTrue(result["ok"])
        self.assertEqual([call[0][0]["steps"] for call in install.call_args_list], [["game"]])

    def test_authentication_error_prevents_install_and_is_redacted(self):
        with mock.patch.object(agent, "privileged_run", side_effect=agent.AgentError("bad fixture-secret")), mock.patch.object(agent, "op_env_install") as install:
            result = agent.op_env_deploy({"auth": {"method": "su", "password": "fixture-secret"}}, self.context)
        self.assertFalse(result["ok"])
        self.assertEqual(result["deployment"]["stage"], "packages")
        self.assertNotIn("fixture-secret", json.dumps(result))
        install.assert_not_called()

    def test_hardware_and_running_rooms_prevent_changes(self):
        for blocked in (True, False):
            with mock.patch.object(agent, "op_env_check", return_value=health(False, False, False, not blocked)), \
                    mock.patch.object(agent, "cluster_names", return_value=["1"]), \
                    mock.patch.object(agent, "default_shards", return_value=["Master"]), \
                    mock.patch.object(agent, "is_running", return_value=True), \
                    mock.patch.object(agent, "op_env_install") as install:
                self.assertFalse(agent.op_env_deploy({}, self.context)["ok"])
                install.assert_not_called()

    def test_dead_process_marks_old_job_interrupted(self):
        agent.write_atomic(os.path.join(agent.panel_dir(), "deployment.json"), json.dumps({"status": "running", "pid": 99999999, "processStart": 1}))
        self.assertEqual(agent.environment_deployment_status()["status"], "interrupted")

    def test_invalid_auth_and_request_rejected(self):
        for auth in ({"method": "unknown"}, {"method": "su", "password": "x\ny"}, {"method": "su"}, []):
            with self.assertRaises(agent.AgentError):
                agent.op_env_deploy({"auth": auth, "jobId": "bad id"}, self.context)
        with self.assertRaises(agent.AgentError):
            agent.installation_auth({"auth": []})

    def test_rpc_request_secret_is_cleared_after_response(self):
        request={"id":1,"method":"env.deploy","params":{"auth":{"method":"su","password":"fixture-secret"}}}
        with mock.patch.object(agent,"op_env_deploy",return_value={"ok":True}):
            agent.Agent(lambda event:None).handle(request)
        self.assertEqual(request["params"]["auth"]["password"],"")


class TestSteamcmdArchive(AgentTestCase):
    def install(self, unsafe=None):
        ctx = self.ctx()
        def download(command, **kwargs):
            path = command[command.index("-o") + 1]
            with tarfile.open(path, "w:gz") as archive:
                for name in ("steamcmd.sh", "linux32/steamcmd", unsafe):
                    if not name:
                        continue
                    item = tarfile.TarInfo(name)
                    item.size = 4
                    archive.addfile(item, io.BytesIO(b"test"))
            return 0, "downloaded"
        ctx.run = mock.Mock(side_effect=download)
        with mock.patch.object(agent, "which", return_value="curl"):
            agent.install_steamcmd(ctx)

    def test_complete_archive_is_installed_and_old_copy_preserved(self):
        agent.write_atomic(agent.steamcmd_binary(), "old")
        self.install()
        self.assertEqual(agent.read_text(agent.steamcmd_binary()), "test")
        backups = [name for name in os.listdir(self.home) if name.startswith("steamcmd.preinstall-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(agent.read_text(os.path.join(self.home, backups[0], "steamcmd.sh")), "old")
        self.assertTrue(os.access(agent.steamcmd_binary(), os.X_OK))

    def test_path_escape_keeps_old_install_and_leaves_no_staging_files(self):
        agent.write_atomic(agent.steamcmd_binary(), "old")
        with self.assertRaises(agent.AgentError):
            self.install("../escaped-file")
        self.assertEqual(agent.read_text(agent.steamcmd_binary()), "old")
        self.assertFalse(os.path.exists(os.path.join(self.home, "escaped-file")))
        self.assertFalse(any(name.startswith(".dst-steamcmd-") for name in os.listdir(self.home)))


class TestInstallationAuthentication(AgentTestCase):
    def test_auto_without_sudo_requires_explicit_privilege(self):
        with mock.patch.object(agent.os, "geteuid", return_value=1000), mock.patch.object(agent, "sudo_prefix", return_value=[]), mock.patch.object(agent.pty, "fork") as fork:
            with self.assertRaises(agent.AgentError):
                agent.privileged_run(["true"], {"method": "auto", "password": ""}, self.ctx())
            fork.assert_not_called()

    def test_password_prompt_and_split_output_never_expose_secret(self):
        chunks = [b"Pass", b"word: ", b"__DSTP_PRIV_test__\nfixt", b"ure-secret\nlast", b" line\n", b""]
        events = []
        ctx = agent.Ctx(events.append, 1)
        with mock.patch.object(agent.os, "geteuid", return_value=1000), \
                mock.patch.object(agent, "which", return_value="/bin/su"), \
                mock.patch.object(agent.uuid, "uuid4", return_value=SimpleNamespace(hex="test")), \
                mock.patch.object(agent.pty, "fork", return_value=(12345, 123)), \
                mock.patch.object(agent.select, "select", return_value=([123], [], [])), \
                mock.patch.object(agent.os, "read", side_effect=chunks), \
                mock.patch.object(agent.os, "write") as write, \
                mock.patch.object(agent.os, "waitpid", side_effect=[(0, 0), (0, 0), (12345, 0)]), \
                mock.patch.object(agent.os, "close"):
            code, output = agent.privileged_run(["true"], {"method": "su", "password": "fixture-secret"}, ctx)
        self.assertEqual(code, 0)
        write.assert_called_once_with(123, b"fixture-secret\n")
        self.assertNotIn("fixture-secret", output)
        self.assertNotIn("fixture-secret", json.dumps(events))
        self.assertIn("last line", output)

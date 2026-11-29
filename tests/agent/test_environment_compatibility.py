# -*- coding: utf-8 -*-
import os
from unittest import mock

from tests.agent.test_agent import AgentTestCase
from tests.agent import test_environment_deploy as fixtures
import dst_agent as agent


class TestSystemCompatibility(AgentTestCase):
    def test_os_release_is_parsed_as_data_without_shell_evaluation(self):
        text = 'ID=rocky\nID_LIKE="rhel centos fedora"\nVERSION_ID="10.1"\nPRETTY_NAME="Rocky Linux 10.1"\nIGNORED=value\n'
        with mock.patch.object(agent, "read_text", return_value=text):
            release = agent.os_release_info()
        self.assertEqual(release, {"id": "rocky", "idLike": ["rhel", "centos", "fedora"], "version": "10.1", "name": "Rocky Linux 10.1", "platformId": ""})
        with mock.patch.object(agent, "read_text", return_value='ID="unfinished\nVERSION_ID="$(touch should-not-run)"'):
            release = agent.os_release_info()
        self.assertEqual(release["id"], "")
        self.assertFalse(agent.rpm_without_multilib(release))
        self.assertFalse(os.path.exists("should-not-run"))

    def test_el10_families_are_detected_without_misclassifying_fedora_or_el9(self):
        for name in ("rocky", "almalinux", "rhel", "centos", "ol"):
            with self.subTest(name=name):
                self.assertTrue(agent.rpm_without_multilib({"id": name, "version": "10.1"}))
                self.assertFalse(agent.rpm_without_multilib({"id": name, "version": "9.6"}))
        self.assertTrue(agent.rpm_without_multilib({"id": "custom", "idLike": ["rhel", "fedora"], "version": "2023", "platformId": "platform:el10"}))
        self.assertFalse(agent.rpm_without_multilib({"id": "custom", "idLike": ["rhel", "fedora"], "version": "2023"}))
        self.assertFalse(agent.rpm_without_multilib({"id": "custom", "version": "23", "platformId": "platform:el9"}))
        for name, version in (("fedora", "43"), ("ubuntu", "24.04"), ("debian", "13"), ("deepin", "25")):
            self.assertFalse(agent.rpm_without_multilib({"id": name, "version": version}))

    def test_32bit_checks_reject_64bit_libraries_and_non_elf_files(self):
        path = os.path.join(self.home, "library")
        for header, expected in ((b"\x7fELF\x01\x01" + b"\0" * 12 + b"\x03\0", True),
                                 (b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\0", False),
                                 (b"\x7fELF\x01\x01" + b"\0" * 12 + b"\x28\0", False),
                                 (b"not an ELF", False)):
            with open(path, "wb") as output:
                output.write(header)
            self.assertEqual(agent.is_x86_elf32(path), expected)
        self.assertFalse(agent.is_x86_elf32(path + "-missing"))

    def test_preinstalled_32bit_environment_can_be_preserved_on_el10(self):
        release = {"id": "rocky", "version": "10"}
        self.assertTrue(agent.environment_compatibility(release, {"loader": True, "libstdcpp": True})["ok"])
        for runtime in ({}, {"loader": True, "libstdcpp": False}, {"loader": False, "libstdcpp": True}):
            result = agent.environment_compatibility(release, runtime)
            self.assertFalse(result["ok"])
            self.assertIn("SteamCMD", result["detail"])
            self.assertIn("i686", result["detail"])
            self.assertIn("64 位", result["detail"])

    def test_health_check_blocks_el10_before_any_install_or_room_operation(self):
        info = fixtures.TestEnvironmentChecks.info(self)
        info["distribution"] = {"id": "almalinux", "version": "10.1", "name": "AlmaLinux 10.1"}
        context = self.ctx()
        context.run = mock.Mock()
        with mock.patch.object(agent, "op_system_info", return_value=info), \
                mock.patch.object(agent, "environment_32bit_runtime", return_value={"loader": False, "libstdcpp": False}), \
                mock.patch.object(agent, "environment_binary", return_value={"ok": True, "missing": [], "detail": "ok"}), \
                mock.patch.object(agent, "environment_network", return_value=[]), \
                mock.patch.object(agent, "environment_download_active", return_value=False), \
                mock.patch.object(agent, "which", return_value="/usr/bin/tool"), \
                mock.patch.object(agent, "privileged_run") as privileged, \
                mock.patch.object(agent, "op_env_install") as install, \
                mock.patch.object(agent, "cluster_names") as rooms:
            check = agent.op_env_check({}, context)
            self.assertFalse(check["ready"])
            self.assertFalse(check["deployment"]["canDeploy"])
            self.assertEqual(len(check["deployment"]["blockers"]), 1)
            self.assertIn("AlmaLinux 10.1", check["deployment"]["blockers"][0])
            item = next(row for row in check["checks"] if row["id"] == "os.compatibility")
            self.assertFalse(item["ok"])
            self.assertFalse(item["fixable"])
            result = agent.op_env_deploy({}, context)
        self.assertFalse(result["ok"])
        self.assertEqual(result["deployment"]["stage"], "preflight")
        privileged.assert_not_called()
        install.assert_not_called()
        rooms.assert_not_called()
        context.run.assert_not_called()


class TestPackageCompatibility(AgentTestCase):
    def setUp(self):
        super(TestPackageCompatibility, self).setUp()
        for name, value in (("package_manager", "dnf"), ("os_release_info", {"id": "rocky", "version": "10"}),
                            ("environment_32bit_runtime", {"loader": False, "libstdcpp": False}), ("op_env_check", {"ready": False})):
            patch = mock.patch.object(agent, name, return_value=value)
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)
        self.auth = {"method": "auto", "password": ""}
        self.context = self.ctx()
        self.context.run = mock.Mock()

    def test_advanced_install_cannot_bypass_el10_preflight(self):
        with mock.patch.object(agent, "privileged_run") as privileged, mock.patch.object(agent, "install_steamcmd") as download:
            for step in ("packages", "steamcmd", "game"):
                with self.subTest(step=step), self.assertRaises(agent.AgentError) as error:
                    agent.install_environment({"steps": [step]}, self.context, self.auth)
                self.assertEqual(error.exception.code, "unsupported_os")
        privileged.assert_not_called()
        download.assert_not_called()
        self.context.run.assert_not_called()

    def test_lua_only_install_remains_available_on_el10(self):
        with mock.patch.object(agent, "privileged_run", return_value=(0, "ok")) as privileged:
            agent.install_environment({"steps": ["lua"]}, self.context, self.auth)
        self.assertEqual(privileged.call_args[0][0], ["dnf", "install", "-y", "lua"])

    def test_el9_keeps_required_32bit_packages(self):
        self.os_release_info.return_value = {"id": "rocky", "version": "9.6"}
        with mock.patch.object(agent, "privileged_run", return_value=(0, "ok")) as privileged:
            agent.install_environment({"steps": ["packages"]}, self.context, self.auth)
        command = privileged.call_args[0][0]
        for name in ("screen", "glibc.i686", "libstdc++.i686", "libcurl.i686", "libcurl"):
            self.assertIn(name, command)
        self.assertNotIn("--skip-broken", command)

    def test_el10_with_existing_32bit_runtime_does_not_request_removed_packages(self):
        self.environment_32bit_runtime.return_value = {"loader": True, "libstdcpp": True}
        with mock.patch.object(agent, "privileged_run", return_value=(0, "ok")) as privileged:
            agent.install_environment({"steps": ["packages"]}, self.context, self.auth)
        command = privileged.call_args[0][0]
        self.assertIn("screen", command)
        self.assertIn("libcurl", command)
        self.assertFalse(any(value.endswith(".i686") for value in command))

    def test_missing_screen_error_mentions_epel_and_remains_a_failure(self):
        self.os_release_info.return_value = {"id": "rocky", "version": "9"}
        with mock.patch.object(agent, "privileged_run", return_value=(1, "No match for argument: screen\nError: Unable to find a match: screen")):
            with self.assertRaises(agent.AgentError) as error:
                agent.install_environment({"steps": ["packages"]}, self.context, self.auth)
        self.assertIn("EPEL", str(error.exception))
        self.assertEqual(error.exception.code, "install")

    def test_captured_el10_error_is_explained_when_os_release_is_unavailable(self):
        self.os_release_info.return_value = {}
        output = "Package curl-8.12.1-4.el10.x86_64 is already installed.\nNo match for argument: screen\nNo match for argument: glibc.i686\nError: Unable to find a match: screen glibc.i686 libstdc++.i686 libcurl.i686"
        with mock.patch.object(agent, "privileged_run", return_value=(1, output)):
            with self.assertRaises(agent.AgentError) as error:
                agent.install_environment({"steps": ["packages"]}, self.context, self.auth)
        self.assertEqual(error.exception.code, "unsupported_os")
        self.assertIn("32 位", str(error.exception))

    def test_network_errors_on_el10_are_not_mislabeled_as_missing_runtime(self):
        self.environment_32bit_runtime.return_value = {"loader": True, "libstdcpp": True}
        with mock.patch.object(agent, "privileged_run", return_value=(1, "Package curl-8.el10.x86_64 is already installed.\nCannot download repomd.xml: network timeout")):
            with self.assertRaises(agent.AgentError) as error:
                agent.install_environment({"steps": ["packages"]}, self.context, self.auth)
        self.assertEqual(error.exception.code, "install")
        self.assertIn("network timeout", str(error.exception))

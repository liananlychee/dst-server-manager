#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""饥荒联机版专用服务器管理 Agent。

由 Windows 客户端通过 SSH 上传到 ~/.dst-panel/dst_agent.py 并启动，只依赖
Python 3 标准库。通信使用行分隔 JSON：

    请求  {"id": 1, "method": "clusters.list", "params": {}}
    响应  {"id": 1, "ok": true, "data": {...}}
    事件  {"event": "log", "op": 1, "text": "..."}

存档布局与 z.sh 完全一致：~/.klei/DST_<存档位>/Cluster_1/{Master,Caves}，
screen 会话名沿用 “地面 <存档位>” / “洞穴 <存档位>”，因此可以直接接管
老脚本开出来的房间。

调试用法：
    python3 dst_agent.py call '{"method": "system.info"}'
    python3 dst_agent.py serve
"""

import glob
import gzip
import fcntl
import math
import json
import io
import zipfile
import zlib
import os
import platform
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import threading
import tempfile
import time
import stat
import uuid
import pty
import select
import termios
import signal
import urllib.request
import urllib.error
import urllib.parse
from functools import wraps
from datetime import datetime
from contextlib import contextmanager

CONFIG_WRITE_LOCK = threading.RLock()

AGENT_VERSION = "0.1.28"
PREFIX = "DST_"
SHARDS = ("Master", "Caves")
SCREEN_LABEL = {"Master": u"地面", "Caves": u"洞穴"}
DST_APP_ID = "343050"
STEAMCMD_URL = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz"
AUTOMATION_MARK_BEGIN = "# BEGIN DST-PANEL"
AUTOMATION_MARK_END = "# END DST-PANEL"

OK_MARKERS = [
    "Server registered via geo DNS in",
    "Registering secondary shard in",
    "seco LUA is now ready",
]
FAIL_MARKERS = [
    ("Server failed to start!", u"服务端启动失败"),
    ("SOCKET_PORT_ALREADY_IN_USE", u"端口被占用"),
    ("No auth token could be found", u"缺少集群令牌 cluster_token.txt；请到房间设置填写 Klei 集群令牌，本地存档包通常不包含此文件"),
    ("Master Server Broadcast Error: E_INVALID_INPUT", u"主从广播错误，检查主从 IP 与互连端口"),
    ("Game mode misnatch", u"地面与洞穴的游戏模式不一致"),
    ("Failed to load modoverrides.lua", u"模组配置文件错误，启动已中止"),
    ("Level data override is invalid!", u"leveldataoverride.lua 缺少完整世界定义，请修复世界设置文件"),
    ("error while loading shared libraries", u"缺少运行库（32/64 位依赖）"),
]


# --------------------------------------------------------------------------
# 路径
# --------------------------------------------------------------------------
def home_dir():
    return os.environ.get("DST_AGENT_HOME") or os.path.expanduser("~")


def klei_dir():
    return os.path.join(home_dir(), ".klei")


def data_dir():
    return os.path.join(klei_dir(), "data")


def cluster_dir(name):
    return os.path.join(klei_dir(), PREFIX + name, "Cluster_1")


def shard_dir(name, shard):
    return os.path.join(cluster_dir(name), shard)


def dst_root():
    return os.path.join(home_dir(), "Steam", "steamapps", "common",
                        "Don't Starve Together Dedicated Server")


def steamcmd_dir():
    return os.path.join(home_dir(), "steamcmd")


def panel_dir():
    return os.path.join(home_dir(), ".dst-panel")


def backups_dir():
    return os.path.join(klei_dir(), "backups")


def server_binary():
    """返回 (工作目录, 启动文件)，优先 64 位。"""
    bits = load_settings().get("bits", 64)
    if bits == 64:
        x64 = os.path.join(dst_root(), "bin64", "dontstarve_dedicated_server_nullrenderer_x64")
        if os.path.exists(x64):
            return os.path.dirname(x64), "./dontstarve_dedicated_server_nullrenderer_x64"
    x32 = os.path.join(dst_root(), "bin", "dontstarve_dedicated_server_nullrenderer")
    if os.path.exists(x32):
        return os.path.dirname(x32), "./dontstarve_dedicated_server_nullrenderer"
    x64 = os.path.join(dst_root(), "bin64", "dontstarve_dedicated_server_nullrenderer_x64")
    return os.path.dirname(x64), "./dontstarve_dedicated_server_nullrenderer_x64"


def settings_file():
    return os.path.join(panel_dir(), "settings.json")


def load_settings():
    try:
        data = json.loads(read_text(settings_file()) or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def save_settings(data):
    if not os.path.isdir(panel_dir()):
        os.makedirs(panel_dir())
    write_atomic(settings_file(), json.dumps(data, ensure_ascii=False, indent=2))


def steamcmd_binary():
    return os.path.join(steamcmd_dir(), "steamcmd.sh")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def read_text(path, default=""):
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8", "replace")
    except (IOError, OSError):
        return default


def write_atomic(path, text):
    path = os.path.abspath(path)
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    backup = path + ".bak"
    if os.path.exists(path) and not os.path.exists(backup):
        try:
            shutil.copy2(path, backup)
        except (IOError, OSError):
            pass
    descriptor, tmp = tempfile.mkstemp(prefix=".dst-panel-", dir=parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(text.encode("utf-8"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def human_size(num):
    num = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return ("%.0f" % num) + unit if unit == "B" else ("%.1f" % num) + unit
        num /= 1024.0


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


# 目录大小与 screen 会话列表都比较贵，做短缓存避免轮询/切页时反复扫描
_SIZE_CACHE = {}
_SESSIONS_CACHE = {"ts": 0.0, "value": None}


def dir_size_cached(path, ttl=300):
    now = time.time()
    entry = _SIZE_CACHE.get(path)
    marker = mtime(path)
    if entry and now - entry[2] < ttl and entry[0] == marker:
        return entry[1]
    size = dir_size(path)
    _SIZE_CACHE[path] = [marker, size, now]
    return size


def invalidate_sessions():
    _SESSIONS_CACHE["value"] = None


def screen_sessions_cached(ttl=5):
    now = time.time()
    if _SESSIONS_CACHE["value"] is not None and now - _SESSIONS_CACHE["ts"] < ttl:
        return _SESSIONS_CACHE["value"]
    value = screen_sessions()
    _SESSIONS_CACHE["ts"] = now
    _SESSIONS_CACHE["value"] = value
    return value


def mtime(path):
    try:
        return int(os.path.getmtime(path))
    except OSError:
        return 0


def ts(value=None):
    return datetime.fromtimestamp(value or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def run(cmd, cwd=None, stream=None, timeout=None, input_text=None, env=None):
    """执行命令，返回 (退出码, 输出文本)。stream(line) 用于实时推送。"""
    if isinstance(cmd, (list, tuple)):
        shell, args = False, list(cmd)
    else:
        shell, args = True, cmd
    merged = dict(os.environ)
    merged["LC_ALL"] = merged.get("LC_ALL") or "C.UTF-8"
    if env:
        merged.update(env)
    try:
        proc = subprocess.Popen(
            args, cwd=cwd, shell=shell, env=merged,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE if input_text is not None else None,
            universal_newlines=True, encoding="utf-8", errors="replace", bufsize=1)
    except OSError as exc:
        return 127, u"无法执行命令：%s" % exc
    if input_text is not None:
        try:
            proc.stdin.write(input_text)
            proc.stdin.close()
        except (IOError, OSError):
            pass
    timer = None
    if timeout:
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
    lines = []
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            lines.append(line)
            if stream:
                stream(line)
    except (IOError, OSError):
        pass
    code = proc.wait()
    proc.stdout.close()
    if timer:
        timer.cancel()
    return code, "\n".join(lines)


def which(name):
    return shutil.which(name) if hasattr(shutil, "which") else None


def sudo_prefix():
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return []
    code, _ = run(["sudo", "-n", "true"], timeout=10)
    return ["sudo", "-n"] if code == 0 else []


def package_manager():
    for name in ("apt-get", "dnf", "yum", "zypper", "pacman", "apk"):
        path = "/usr/bin/%s" % name if os.path.exists("/usr/bin/%s" % name) else which(name)
        if path:
            return name
    return None


def os_release_info():
    values = {}
    for line in read_text("/etc/os-release").splitlines():
        key, separator, value = line.partition("=")
        if not separator or key not in ("ID", "ID_LIKE", "VERSION_ID", "PRETTY_NAME", "PLATFORM_ID"):
            continue
        try:
            parts = shlex.split(value, comments=True)
        except ValueError:
            continue
        if len(parts) == 1:
            values[key] = parts[0]
    return {"id": values.get("ID", "").lower(), "idLike": values.get("ID_LIKE", "").lower().split(),
            "version": values.get("VERSION_ID", ""), "name": values.get("PRETTY_NAME", ""),
            "platformId": values.get("PLATFORM_ID", "")}


def rpm_without_multilib(distribution):
    base = re.match(r"^platform:el(\d+)$", distribution.get("platformId", ""))
    if base:
        return int(base.group(1)) >= 10
    # 衍生系统可能使用自有版本号（如 2023），不能直接当作 EL 大版本。
    major = re.match(r"^(\d+)(?:\.|$)", distribution.get("version", ""))
    return bool(distribution.get("id", "") in ("rhel", "centos", "rocky", "almalinux", "ol")
                and major and int(major.group(1)) >= 10)


def is_x86_elf32(path):
    try:
        with open(path, "rb") as source:
            header = source.read(20)
        return len(header) == 20 and header[:6] == b"\x7fELF\x01\x01" and header[18:20] == b"\x03\x00"
    except OSError:
        return False


def environment_32bit_runtime():
    return {
        "loader": any(is_x86_elf32(path) for path in (
            "/lib/ld-linux.so.2", "/lib32/ld-linux.so.2", "/lib/i386-linux-gnu/ld-linux.so.2")),
        "libstdcpp": any(is_x86_elf32(path) for path in (
            "/usr/lib32/libstdc++.so.6", "/usr/lib/i386-linux-gnu/libstdc++.so.6",
            "/lib/i386-linux-gnu/libstdc++.so.6", "/usr/lib/libstdc++.so.6", "/lib/libstdc++.so.6")),
    }


def environment_compatibility(distribution, runtime32):
    no_multilib = rpm_without_multilib(distribution)
    compatible = not no_multilib or all(runtime32.get(key) for key in ("loader", "libstdcpp"))
    name = distribution.get("name") or u"EL 10 系列系统"
    detail = (u"%s 的系统软件源已移除 i686（32 位）运行库，SteamCMD 仍需要这些库。"
              u"面板无法在此系统自动补齐开服环境；请使用 Ubuntu 24.04 LTS、Debian 12/13，"
              u"或提供 32 位运行库的 EL 9 系统。切换游戏为 64 位不能解决 SteamCMD 的依赖。" % name
              if not compatible else u"检测到已有 32 位兼容运行库；系统源不再提供这些库，保留现有环境"
              if no_multilib else u"按下方体检项目检查 SteamCMD 所需的 32 位运行库")
    return {"ok": compatible, "noMultilib": no_multilib, "detail": detail}


def installation_auth(params):
    auth = params.get("auth", {})
    if auth is None:
        auth = {}
    if not isinstance(auth, dict) or auth.get("method", "auto") not in ("auto", "sudo", "su"):
        raise AgentError(u"请选择有效的安装权限方式", code="bad_params")
    method = auth.get("method", "auto")
    password = auth.get("password", "")
    if not isinstance(password, str) or any(char in password for char in ("\n", "\r", "\0")):
        raise AgentError(u"权限密码格式无效", code="bad_params")
    if method != "auto" and not password:
        raise AgentError(u"请输入本次安装所需的管理员密码", code="permission")
    return {"method": method, "password": password}


def privileged_run(command, auth, ctx, timeout=600):
    """密码只经伪终端交给 PAM，不放入命令、环境、文件或日志。"""
    if os.geteuid() == 0:
        return ctx.run(command, timeout=timeout, env={"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"})
    if auth["method"] == "auto":
        prefix = sudo_prefix()
        if not prefix:
            raise AgentError(u"安装系统依赖需要 root、免密 sudo，或选择本次 sudo／root 密码安装", code="permission")
        return ctx.run(prefix + ["env", "DEBIAN_FRONTEND=noninteractive", "LC_ALL=C"] + command, timeout=timeout)
    method, password = auth["method"], auth["password"]
    def safe(text):
        return ctx.redact(text.replace(password, u"[已隐藏]"))
    executable = which(method)
    if not executable:
        raise AgentError(u"服务器未安装 %s，请选择其他安装权限方式" % method, code="permission")
    marker = "__DSTP_PRIV_" + uuid.uuid4().hex + "__"
    script = "PATH=/usr/sbin:/usr/bin:/sbin:/bin; export PATH; export LC_ALL=C DEBIAN_FRONTEND=noninteractive; " \
             "[ \"$(id -u)\" = 0 ] || exit 126; printf '%s\\n'; exec %s" % (marker, " ".join(shlex.quote(arg) for arg in command))
    args = [executable, "-", "root", "-c", script] if method == "su" else [executable, "-k", "-S", "-p", "Password: ", "--", "/bin/sh", "-c", script]
    env = {key: value for key, value in os.environ.items() if not key.startswith(("LD_", "PYTHON")) and key not in ("ENV", "BASH_ENV")}
    env["LC_ALL"] = "C"
    pid, descriptor = pty.fork()
    if pid == 0:
        try:
            flags = termios.tcgetattr(0)
            flags[3] &= ~termios.ECHO
            termios.tcsetattr(0, termios.TCSANOW, flags)
            os.execve(executable, args, env)
        except BaseException:
            os._exit(127)
    started = time.monotonic()
    pending, lines = "", []
    sent, authenticated, reaped, eof = False, False, False, False
    status = None
    try:
        while True:
            elapsed = time.monotonic() - started
            if ctx.cancelled or elapsed > timeout or (not authenticated and elapsed > 15):
                raise AgentError(u"安装已取消或权限验证／命令执行超时", code="cancelled" if ctx.cancelled else "timeout")
            readable = select.select([descriptor], [], [], 0.2)[0] if not eof else []
            if eof:
                time.sleep(.05)
            if readable:
                try:
                    chunk = os.read(descriptor, 16384)
                except OSError:
                    chunk = b""
                if chunk:
                    pending += chunk.decode("utf-8", "replace").replace("\r", "")
                    if not authenticated:
                        if marker in pending:
                            pending = pending.split(marker, 1)[1].lstrip("\n")
                            authenticated = True
                        elif re.search(r"(?:password|密码)\s*[:：]", pending, re.I):
                            if sent:
                                raise AgentError(u"管理员认证失败，请检查密码与 sudo／su 权限", code="permission")
                            os.write(descriptor, (password + "\n").encode("utf-8"))
                            sent = True
                            pending = ""
                    if authenticated:
                        while "\n" in pending:
                            line, pending = pending.split("\n", 1)
                            line = safe(line)
                            lines.append(line)
                            ctx.log(line)
                else:
                    eof = True
            if not reaped:
                ended, status = os.waitpid(pid, os.WNOHANG)
                reaped = bool(ended)
            if reaped and eof:
                break
        if not authenticated:
            raise AgentError(u"管理员认证失败，请检查密码与 sudo／su 权限", code="permission")
        if pending:
            lines.append(safe(pending))
            ctx.log(safe(pending))
        return (os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)), "\n".join(lines)
    finally:
        os.close(descriptor)
        if not reaped:
            try:
                os.kill(pid, signal.SIGTERM)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if os.waitpid(pid, os.WNOHANG)[0]:
                        reaped = True
                        break
                    time.sleep(.05)
                if not reaped:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
            except (OSError, ChildProcessError):
                pass


# --------------------------------------------------------------------------
# INI 读写（保留注释与顺序）
# --------------------------------------------------------------------------
INI_TEXT_FIELDS = {"network.cluster_password", "network.cluster_name", "network.cluster_description", "shard.cluster_key"}


class Ini(object):
    def __init__(self):
        self.sections = []  # [{"name": str, "lines": [("raw", text) | ("kv", key, value)]}]

    @classmethod
    def parse(cls, text):
        ini = cls()
        current = None
        for raw in (text or "").splitlines():
            stripped = raw.strip()
            if stripped.startswith("[") and stripped.endswith("]") and len(stripped) > 2:
                current = {"name": stripped[1:-1].strip(), "lines": []}
                ini.sections.append(current)
                continue
            if current is None:
                if stripped:
                    current = {"name": "", "lines": []}
                    ini.sections.append(current)
                else:
                    continue
            match = re.match(r"^([A-Za-z0-9_\-\.]+)\s*=\s*(.*)$", stripped)
            if match and not stripped.startswith((";", "#")):
                current["lines"].append(("kv", match.group(1), match.group(2).strip()))
            else:
                current["lines"].append(("raw", raw))
        return ini

    def dump(self):
        out = []
        for index, section in enumerate(self.sections):
            if index:
                out.append("")
            if section["name"]:
                out.append("[%s]" % section["name"])
            for item in section["lines"]:
                if item[0] == "raw":
                    if item[1].strip():
                        out.append(item[1])
                else:
                    out.append("%s = %s" % (item[1], item[2]))
        return "\n".join(out).rstrip("\n") + "\n"

    def section(self, name, create=True):
        for section in self.sections:
            if section["name"].lower() == name.lower():
                return section
        if create:
            section = {"name": name, "lines": []}
            self.sections.append(section)
            return section
        return None

    def get(self, section, key, default=None):
        target = self.section(section, create=False)
        if not target:
            return default
        for item in target["lines"]:
            if item[0] == "kv" and item[1].lower() == key.lower():
                return item[2]
        return default

    def set(self, section, key, value):
        target = self.section(section)
        text = format_ini_value(value)
        for index, item in enumerate(target["lines"]):
            if item[0] == "kv" and item[1].lower() == key.lower():
                target["lines"][index] = ("kv", item[1], text)
                return
        target["lines"].append(("kv", key, text))

    def apply_patch(self, patch):
        for key, value in (patch or {}).items():
            if "." not in key:
                continue
            section, name = key.split(".", 1)
            if value is None:
                target = self.section(section, create=False)
                if target:
                    target["lines"] = [i for i in target["lines"]
                                       if not (i[0] == "kv" and i[1].lower() == name.lower())]
            else:
                self.set(section, name, value)

    def typed(self):
        result = {}
        for section in self.sections:
            if not section["name"]:
                continue
            bucket = result.setdefault(section["name"], {})
            for item in section["lines"]:
                if item[0] == "kv":
                    bucket[item[1]] = parse_ini_value(item[2])
        return result

    def flat(self):
        result = {}
        for section in self.sections:
            for item in section["lines"]:
                if item[0] == "kv":
                    key = "%s.%s" % (section["name"], item[1])
                    result[key] = item[2] if key.lower() in INI_TEXT_FIELDS else parse_ini_value(item[2])
        return result


def parse_ini_value(text):
    low = str(text).strip().lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if re.match(r"^-?\d+$", low):
        return int(low)
    return text.strip()


def format_ini_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def load_ini(path):
    return Ini.parse(read_text(path))


def save_ini(path, ini):
    write_atomic(path, ini.dump())


# --------------------------------------------------------------------------
# 默认模板
# --------------------------------------------------------------------------
CLUSTER_INI_TEMPLATE = """[GAMEPLAY]
game_mode = survival
max_players = 6
pvp = false
pause_when_empty = true
vote_enabled = true

[NETWORK]
cluster_name = {name}
cluster_description = 由 DST 开服面板管理
cluster_password =
cluster_intention = cooperative
lan_only_cluster = false
offline_cluster = false
cluster_language = zh

[SHARD]
shard_enabled = true
master_port = 10888
bind_ip = 0.0.0.0
master_ip = 127.0.0.1
cluster_key = dst-panel

[MISC]
console_enabled = true
max_snapshots = 5
"""

MASTER_INI_TEMPLATE = """[NETWORK]
server_port = {port}

[SHARD]
is_master = true

[ACCOUNT]
encode_user_path = true
"""

CAVES_INI_TEMPLATE = """[NETWORK]
server_port = {port}

[SHARD]
is_master = false
name = Caves
id = 2

[ACCOUNT]
encode_user_path = true

[STEAM]
master_server_port = 27017
authentication_port = 8767
"""

FOREST_OVERRIDE_TEMPLATE = """return {
    override_enabled = true,
    preset = "SURVIVAL_TOGETHER",
    overrides = {},
}
"""

CAVES_OVERRIDE_TEMPLATE = """return {
    override_enabled = true,
    preset = "DST_CAVE",
    overrides = {},
}
"""


# --------------------------------------------------------------------------
# 世界设置目录（供客户端渲染中文表单）
# --------------------------------------------------------------------------
# Built-in settings and Chinese labels extracted from DST Steam build 27462381.
WORLD_CATALOG = [{'group': '全局',
  'phase': 'worldsettings',
  'order': 0,
  'items': [{'key': 'specialevent',
             'label': '活动',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '无'], ['default', '自动']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'autumn',
             'label': '秋',
             'type': 'select',
             'shard': 'master',
             'options': [['noseason', '无'],
                         ['veryshortseason', '极短'],
                         ['shortseason', '短'],
                         ['default', '默认'],
                         ['longseason', '长'],
                         ['verylongseason', '极长'],
                         ['random', '随机']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'winter',
             'label': '冬',
             'type': 'select',
             'shard': 'master',
             'options': [['noseason', '无'],
                         ['veryshortseason', '极短'],
                         ['shortseason', '短'],
                         ['default', '默认'],
                         ['longseason', '长'],
                         ['verylongseason', '极长'],
                         ['random', '随机']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spring',
             'label': '春',
             'type': 'select',
             'shard': 'master',
             'options': [['noseason', '无'],
                         ['veryshortseason', '极短'],
                         ['shortseason', '短'],
                         ['default', '默认'],
                         ['longseason', '长'],
                         ['verylongseason', '极长'],
                         ['random', '随机']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'summer',
             'label': '夏',
             'type': 'select',
             'shard': 'master',
             'options': [['noseason', '无'],
                         ['veryshortseason', '极短'],
                         ['shortseason', '短'],
                         ['default', '默认'],
                         ['longseason', '长'],
                         ['verylongseason', '极长'],
                         ['random', '随机']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'day',
             'label': '昼夜选项',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'],
                         ['longday', '长 白天'],
                         ['longdusk', '长 黄昏'],
                         ['longnight', '长 夜晚'],
                         ['noday', '无 白天'],
                         ['nodusk', '无 黄昏'],
                         ['nonight', '无 夜晚'],
                         ['onlyday', '仅 白天'],
                         ['onlydusk', '仅 黄昏'],
                         ['onlynight', '仅 夜晚']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spawnmode',
             'label': '出生模式',
             'type': 'select',
             'shard': 'master',
             'options': [['fixed', '绚丽之门'], ['scatter', '随机']],
             'phase': 'worldsettings',
             'default': 'fixed'},
            {'key': 'ghostenabled',
             'label': '冒险家死亡',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '更改冒险家'], ['always', '变鬼魂']],
             'phase': 'worldsettings',
             'default': 'always'},
            {'key': 'portalresurection',
             'label': '在绚丽之门复活',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '禁用'], ['always', '启用']],
             'phase': 'worldsettings',
             'default': 'none'},
            {'key': 'ghostsanitydrain',
             'label': '鬼魂理智值惩罚',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '禁用'], ['always', '启用']],
             'phase': 'worldsettings',
             'default': 'always'},
            {'key': 'resettime',
             'label': '死亡重置倒计时',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '禁用'], ['slow', '慢'], ['default', '默认'], ['fast', '快'], ['always', '立刻']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'beefaloheat',
             'label': '皮弗娄牛交配频率',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'krampus',
             'label': '坎普斯',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '活动',
  'phase': 'worldsettings',
  'order': 1,
  'items': [{'key': 'crow_carnival',
             'label': '盛夏鸦年华',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'hallowed_nights',
             'label': '万圣夜',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'winters_feast',
             'label': '冬季盛宴',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_gobbler',
             'label': '火鸡之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_varg',
             'label': '座狼之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_pig',
             'label': '猪王之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_carrat',
             'label': '胡萝卜鼠之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_beefalo',
             'label': '皮弗娄牛之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_catcoon',
             'label': '浣猫之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_bunnyman',
             'label': '兔人之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_dragonfly',
             'label': '龙蝇之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_snake',
             'label': '洞穴蠕虫之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'year_of_the_knight',
             'label': '发条骑士之年',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['enabled', '总是']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '冒险家',
  'phase': 'worldsettings',
  'order': 2,
  'items': [{'key': 'extrastartingitems',
             'label': '额外起始资源',
             'type': 'select',
             'shard': 'master',
             'options': [['0', '总是'],
                         ['5', '第5天后'],
                         ['default', '第10天后'],
                         ['15', '第15天后'],
                         ['20', '第20天后'],
                         ['none', '从不']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'seasonalstartingitems',
             'label': '季节起始物品',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spawnprotection',
             'label': '防骚扰出生保护',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '自动检测'], ['always', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'dropeverythingondespawn',
             'label': '离开游戏后物品掉落',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '默认'], ['always', '所有']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'healthpenalty',
             'label': '生命值上限惩罚',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '禁用'], ['always', '启用']],
             'phase': 'worldsettings',
             'default': 'always'},
            {'key': 'lessdamagetaken',
             'label': '受到的伤害',
             'type': 'select',
             'shard': 'master',
             'options': [['always', '较少'], ['none', '默认'], ['more', '较多']],
             'phase': 'worldsettings',
             'default': 'none'},
            {'key': 'temperaturedamage',
             'label': '温度伤害',
             'type': 'select',
             'shard': 'master',
             'options': [['nonlethal', '非致命'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'hunger',
             'label': '饥饿伤害',
             'type': 'select',
             'shard': 'master',
             'options': [['nonlethal', '非致命'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'darkness',
             'label': '黑暗伤害',
             'type': 'select',
             'shard': 'master',
             'options': [['nonlethal', '非致命'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'shadowcreatures',
             'label': '理智怪兽',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'brightmarecreatures',
             'label': '启蒙怪兽',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '世界',
  'phase': 'worldsettings',
  'order': 3,
  'items': [{'key': 'hounds',
             'label': '猎犬袭击',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'winterhounds',
             'label': '寒冰猎犬群',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'summerhounds',
             'label': '火焰猎犬群',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lightning',
             'label': '闪电',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'frograin',
             'label': '青蛙雨',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'wildfires',
             'label': '野火',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'petrification',
             'label': '森林石化',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '无'], ['few', '慢'], ['default', '默认'], ['many', '快'], ['max', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'meteorshowers',
             'label': '流星频率',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'hunt',
             'label': '狩猎',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'alternatehunt',
             'label': '狩猎惊喜',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'wanderingtrader_enabled',
             'label': '流浪商人',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '禁用'], ['always', '启用']],
             'phase': 'worldsettings',
             'default': 'always'},
            {'key': 'rifts_enabled',
             'label': '荒野裂隙',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '自动检测'], ['always', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'rifts_frequency',
             'label': '荒野裂隙频率',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lunarhail_frequency',
             'label': '月雹',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lunarthrall_plants',
             'label': '致命亮茄群袭',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'weather',
             'label': '雨',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'wormattacks',
             'label': '洞穴蠕虫袭击',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'wormattacks_boss',
             'label': '大蠕虫',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '从不'],
                         ['rare', '稀有'],
                         ['default', '默认'],
                         ['often', '常见'],
                         ['always', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'earthquakes',
             'label': '地震',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'atriumgate',
             'label': '远古大门',
             'type': 'select',
             'shard': 'caves',
             'options': [['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'rifts_enabled_cave',
             'label': '荒野裂隙',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'], ['default', '自动检测'], ['always', '总是']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'rifts_frequency_cave',
             'label': '荒野裂隙频率',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'acidrain_enabled',
             'label': '酸雨',
             'type': 'select',
             'shard': 'caves',
             'options': [['none', '禁用'], ['always', '启用']],
             'phase': 'worldsettings',
             'default': 'always'},
            {'key': 'ink_blights',
             'label': '墨荒事件',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '资源再生',
  'phase': 'worldsettings',
  'order': 4,
  'items': [{'key': 'regrowth',
             'label': '再生速度',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'evergreen_regrowth',
             'label': '常青树',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'deciduoustree_regrowth',
             'label': '桦栗树',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'twiggytrees_regrowth',
             'label': '多枝树',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'moon_tree_regrowth',
             'label': '月树',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'flowers_regrowth',
             'label': '花',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'carrots_regrowth',
             'label': '胡萝卜',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'reeds_regrowth',
             'label': '芦苇',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'cactus_regrowth',
             'label': '仙人掌',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'saltstack_regrowth',
             'label': '盐堆',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'palmconetree_regrowth',
             'label': '棕榈松果树',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'flower_cave_regrowth',
             'label': '荧光花',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lightflier_flower_regrowth',
             'label': '光虫花',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mushtree_regrowth',
             'label': '蘑菇树',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mushtree_moon_regrowth',
             'label': '月亮蘑菇树',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'tree_rock_regrowth',
             'label': '巨石枝',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'basicresource_regrowth',
             'label': '基础资源',
             'type': 'select',
             'shard': 'master',
             'options': [['none', '禁用'], ['always', '启用']],
             'phase': 'worldsettings',
             'default': 'none'}]},
 {'group': '生物',
  'phase': 'worldsettings',
  'order': 5,
  'items': [{'key': 'butterfly',
             'label': '蝴蝶',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'birds',
             'label': '鸟',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'perd',
             'label': '火鸡',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'penguins',
             'label': '企鸥',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'bees_setting',
             'label': '蜜蜂',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'catcoons',
             'label': '浣猫',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'wobsters',
             'label': '龙虾',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'gnarwail',
             'label': '一角鲸',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'fishschools',
             'label': '鱼群',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'otters_setting',
             'label': '水獭掠夺者',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lightninggoat_setting',
             'label': '伏特羊',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'buzzard_setting',
             'label': '秃鹫',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'pigs_setting',
             'label': '猪',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'bunnymen_setting',
             'label': '兔人',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'moles_setting',
             'label': '鼹鼠',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'grassgekkos',
             'label': '草壁虎转化',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'rabbits_setting',
             'label': '兔子',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'slurtles_setting',
             'label': '蛞蝓龟',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'snurtles',
             'label': '蜗牛龟',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'rocky_setting',
             'label': '石虾',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'monkey_setting',
             'label': '穴居猴',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'dustmoths',
             'label': '尘蛾',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lightfliers',
             'label': '球状光虫',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mushgnome',
             'label': '蘑菇地精',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'shadowthrall_centipede',
             'label': '巨荒蜈',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '敌对生物',
  'phase': 'worldsettings',
  'order': 6,
  'items': [{'key': 'lureplants',
             'label': '食人花',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'hound_mounds',
             'label': '猎犬',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mosquitos',
             'label': '蚊子',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'sharks',
             'label': '鲨鱼',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'squid',
             'label': '鱿鱼',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'wasps',
             'label': '杀人蜂',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'frogs',
             'label': '青蛙',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'walrus_setting',
             'label': '海象',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'cookiecutters',
             'label': '饼干切割机',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'pirateraids',
             'label': '月亮码头海盗',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'merms',
             'label': '鱼人',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spiders_setting',
             'label': '蜘蛛',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spider_warriors',
             'label': '蜘蛛战士',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'bats_setting',
             'label': '蝙蝠',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'ghosts',
             'label': '幽灵',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'tallbirds_setting',
             'label': '高脚鸟',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'bat_boss',
             'label': '猎犬蝙蝠',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'rocky_boss',
             'label': '岩石大师',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'nightmarecreatures',
             'label': '遗迹梦魇',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spider_hider',
             'label': '洞穴蜘蛛',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spider_spitter',
             'label': '喷射蜘蛛',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spider_dropper',
             'label': '穴居悬蛛',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'molebats',
             'label': '裸鼹蝠',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'itemmimics',
             'label': '拟态蠕虫',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'chest_mimics',
             'label': '暴躁箱子',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'cave_vent_mite',
             'label': '地热螨',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'shadowthrall_parasites',
             'label': '虚空面具',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'gelblobs',
             'label': '恶液',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '巨兽',
  'phase': 'worldsettings',
  'order': 7,
  'items': [{'key': 'liefs',
             'label': '树精守卫',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'deciduousmonster',
             'label': '毒桦栗树',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'bearger',
             'label': '熊獾',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'deerclops',
             'label': '独眼巨鹿',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'goosemoose',
             'label': '麋鹿鹅',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'dragonfly',
             'label': '龙蝇',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'antliontribute',
             'label': '蚁狮贡品',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'crabking',
             'label': '帝王蟹',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'beequeen',
             'label': '蜂王',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'toadstool',
             'label': '毒菌蟾蜍',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'malbatross',
             'label': '邪天翁',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'fruitfly',
             'label': '果蝇王',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'klaus',
             'label': '克劳斯',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'spiderqueen',
             'label': '蜘蛛女王',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'eyeofterror',
             'label': '恐怖之眼',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'daywalker',
             'label': '梦魇疯猪',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'daywalker2',
             'label': '拾荒疯猪',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'sharkboi',
             'label': '大霜鲨',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '月亮变异',
  'phase': 'worldsettings',
  'order': 8,
  'items': [{'key': 'mutated_hounds',
             'label': '恐怖猎犬',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'penguins_moon',
             'label': '永冻企鸥',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'moon_spider',
             'label': '破碎蜘蛛',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_birds',
             'label': '变异的鸟',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_merm',
             'label': '变异鱼人',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_spiderqueen',
             'label': '破碎蜘蛛洞',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_bird_gestalt',
             'label': '亮喙鸟',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_buzzard_gestalt',
             'label': '水晶冠秃鹫',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_deerclops',
             'label': '晶体独眼巨鹿',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_bearger',
             'label': '装甲熊獾',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'mutated_warg',
             'label': '附身座狼',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '非自然传送门资源',
  'phase': 'worldsettings',
  'order': 9,
  'items': [{'key': 'portal_spawnrate',
             'label': '传送频率',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'bananabush_portalrate',
             'label': '香蕉丛',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'lightcrab_portalrate',
             'label': '发光蟹',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'monkeytail_portalrate',
             'label': '猴尾草',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'palmcone_seed_portalrate',
             'label': '棕榈松果树芽',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'},
            {'key': 'powder_monkey_portalrate',
             'label': '火药猴',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['always', '大量']],
             'phase': 'worldsettings',
             'default': 'default'}]},
 {'group': '全局',
  'phase': 'worldgen',
  'order': 1,
  'items': [{'key': 'season_start',
             'label': '起始季节',
             'type': 'select',
             'shard': 'master',
             'options': [['default', '秋'],
                         ['winter', '冬'],
                         ['spring', '春'],
                         ['summer', '夏'],
                         ['autumn|spring', '春或秋'],
                         ['winter|summer', '冬季或夏季'],
                         ['autumn|winter|spring|summer', '随机']],
             'phase': 'worldgen',
             'default': 'default'}]},
 {'group': '世界',
  'phase': 'worldgen',
  'order': 2,
  'items': [{'key': 'task_set',
             'label': '生物群落',
             'type': 'select',
             'shard': 'both',
             'options': [['default', '联机版'], ['classic', '经典']],
             'phase': 'worldgen',
             'default': 'default',
             'shardOptions': {'master': [['default', '联机版'], ['classic', '经典']],
                              'caves': [['cave_default', '地下']]}},
            {'key': 'start_location',
             'label': '出生点',
             'type': 'select',
             'shard': 'both',
             'options': [['default', '默认'], ['plus', '额外资源'], ['darkness', '黑暗']],
             'phase': 'worldgen',
             'default': 'default',
             'shardOptions': {'master': [['default', '默认'], ['plus', '额外资源'], ['darkness', '黑暗']],
                              'caves': [['caves', '洞穴']]}},
            {'key': 'world_size',
             'label': '世界大小',
             'type': 'select',
             'shard': 'both',
             'options': [['small', '小'], ['medium', '中'], ['default', '大'], ['huge', '巨大']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'branching',
             'label': '分支',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '从不'],
                         ['least', '最少'],
                         ['default', '默认'],
                         ['most', '最多'],
                         ['random', '随机']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'loop',
             'label': '环形',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '从不'], ['default', '默认'], ['always', '总是']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'roads',
             'label': '道路',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'touchstone',
             'label': '试金石',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'boons',
             'label': '失败的冒险家',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'cavelight',
             'label': '洞穴光照',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['veryslow', '极慢'],
                         ['slow', '慢'],
                         ['default', '默认'],
                         ['fast', '快'],
                         ['veryfast', '极快']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'prefabswaps_start',
             'label': '开始资源多样化',
             'type': 'select',
             'shard': 'both',
             'options': [['classic', '经典'], ['default', '默认'], ['highly random', '非常随机']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_fissure',
             'label': '天体裂缝',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'terrariumchest',
             'label': '盒中泰拉',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'stageplays',
             'label': '舞台剧',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'junkyard',
             'label': '垃圾场',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'balatro',
             'label': '小丑',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'], ['default', '默认']],
             'phase': 'worldgen',
             'default': 'default'}]},
 {'group': '资源',
  'phase': 'worldgen',
  'order': 3,
  'items': [{'key': 'flowers',
             'label': '花，邪恶花',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'grass',
             'label': '草',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'sapling',
             'label': '树苗',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'marshbush',
             'label': '尖刺灌木',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'tumbleweed',
             'label': '风滚草',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'reeds',
             'label': '芦苇',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'trees',
             'label': '树（所有）',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'flint',
             'label': '燧石',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'rock',
             'label': '巨石',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'rock_ice',
             'label': '迷你冰川',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'meteorspawner',
             'label': '流星区域',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'mushtree',
             'label': '蘑菇树',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'fern',
             'label': '洞穴蕨类',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'flower_cave',
             'label': '荧光花',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'wormlights',
             'label': '发光浆果',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'tree_rock',
             'label': '巨石枝',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'berrybush',
             'label': '浆果丛',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'carrot',
             'label': '胡萝卜',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'mushroom',
             'label': '蘑菇',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'cactus',
             'label': '仙人掌',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'banana',
             'label': '香蕉',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'lichen',
             'label': '苔藓',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_tree',
             'label': '月树',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_sapling',
             'label': '月亮树苗',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_berrybush',
             'label': '石果灌木丛',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_rock',
             'label': '月亮石',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_hotspring',
             'label': '温泉',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_starfish',
             'label': '海星',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_bullkelp',
             'label': '海岸公牛海带',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ponds',
             'label': '池塘',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'cave_ponds',
             'label': '池塘',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ocean_bullkelp',
             'label': '公牛海带',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ocean_seastack',
             'label': '海蚀柱',
             'type': 'select',
             'shard': 'master',
             'options': [['ocean_never', '无'],
                         ['ocean_rare', '很少'],
                         ['ocean_uncommon', '较少'],
                         ['ocean_default', '默认'],
                         ['ocean_often', '较多'],
                         ['ocean_mostly', '很多'],
                         ['ocean_always', '大量'],
                         ['ocean_insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'ocean_default'},
            {'key': 'palmconetree',
             'label': '棕榈松果树',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'}]},
 {'group': '生物以及刷新点',
  'phase': 'worldgen',
  'order': 4,
  'items': [{'key': 'rabbits',
             'label': '兔洞',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moles',
             'label': '鼹鼠丘',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'buzzard',
             'label': '秃鹫',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'catcoon',
             'label': '空心树桩',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'pigs',
             'label': '猪屋',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'lightninggoat',
             'label': '伏特羊',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'beefalo',
             'label': '皮弗娄牛',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'bees',
             'label': '蜜蜂蜂窝',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'slurper',
             'label': '啜食者',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'bunnymen',
             'label': '兔屋',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'slurtles',
             'label': '蛞蝓龟窝',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'rocky',
             'label': '石虾',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'monkey',
             'label': '穴居猴桶',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_carrot',
             'label': '胡萝卜鼠',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_fruitdragon',
             'label': '沙拉蝾螈',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ocean_shoal',
             'label': '鱼群',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ocean_wobsterden',
             'label': '龙虾窝',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ocean_otterdens',
             'label': '水獭掠夺者窝点',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'}]},
 {'group': '敌对生物以及刷新点',
  'phase': 'worldgen',
  'order': 5,
  'items': [{'key': 'spiders',
             'label': '蜘蛛巢',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'cave_spiders',
             'label': '蛛网岩',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'houndmound',
             'label': '猎犬丘',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'merm',
             'label': '漏雨的小屋',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'tentacles',
             'label': '触手',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'chess',
             'label': '发条装置',
             'type': 'select',
             'shard': 'both',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'walrus',
             'label': '海象营地',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'bats',
             'label': '蝙蝠',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'fissure',
             'label': '梦魇裂缝',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'worms',
             'label': '洞穴蠕虫',
             'type': 'select',
             'shard': 'caves',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'moon_spiders',
             'label': '破碎蜘蛛洞',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'ocean_waterplant',
             'label': '海草',
             'type': 'select',
             'shard': 'master',
             'options': [['ocean_never', '无'],
                         ['ocean_rare', '很少'],
                         ['ocean_uncommon', '较少'],
                         ['ocean_default', '默认'],
                         ['ocean_often', '较多'],
                         ['ocean_mostly', '很多'],
                         ['ocean_always', '大量'],
                         ['ocean_insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'ocean_default'},
            {'key': 'angrybees',
             'label': '杀人蜂蜂窝',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'},
            {'key': 'tallbirds',
             'label': '高脚鸟',
             'type': 'select',
             'shard': 'master',
             'options': [['never', '无'],
                         ['rare', '很少'],
                         ['uncommon', '较少'],
                         ['default', '默认'],
                         ['often', '较多'],
                         ['mostly', '很多'],
                         ['always', '大量'],
                         ['insane', '疯狂']],
             'phase': 'worldgen',
             'default': 'default'}]}]

WORLD_DEFAULTS = {item["key"]: item["default"] for group in WORLD_CATALOG for item in group["items"]}


WORLD_PRESETS = [
    ("SURVIVAL_TOGETHER", u"默认（联机生存）"),
    ("SURVIVAL_TOGETHER_CLASSIC", u"经典"),
    ("SURVIVAL_WILDERNESS", u"荒野"),
    ("SURVIVAL_ENDLESS", u"无尽"),
    ("DST_CAVE", u"洞穴"),
]


def flatten_catalog():
    items = {}
    for group in WORLD_CATALOG:
        for item in group["items"]:
            items[item["key"]] = item
    return items


# --------------------------------------------------------------------------
# worldgenoverride.lua 与完整 leveldataoverride.lua 解析与生成
# --------------------------------------------------------------------------
LUA_SCALAR = re.compile(r'^("([^"]*)"|\'([^\']*)\'|true|false|-?\d+(?:\.\d+)?)$')


def lua_token_end(text, index):
    # 跳过字符串和注释，避免其中的逗号/括号影响结构解析。
    if text.startswith("--", index):
        start = index + 2
        long = re.match(r"\[(=*)\[", text[start:])
        if long:
            end = text.find("]" + long.group(1) + "]", start + long.end())
            if end < 0:
                raise ValueError(u"Lua 长注释未结束")
            return end + len(long.group(1)) + 2
        end = text.find("\n", start)
        return len(text) if end < 0 else end + 1
    if text[index] in "\"'":
        quote = text[index]
        cursor = index + 1
        while cursor < len(text):
            if text[cursor] == "\\":
                cursor += 2
                continue
            if text[cursor] == quote:
                return cursor + 1
            cursor += 1
        raise ValueError(u"Lua 字符串未结束")
    long = re.match(r"\[(=*)\[", text[index:])
    if long:
        end = text.find("]" + long.group(1) + "]", index + long.end())
        if end < 0:
            raise ValueError(u"Lua 长字符串未结束")
        return end + len(long.group(1)) + 2
    return index


def skip_lua_space(text, index, separators=True):
    while index < len(text):
        if text[index].isspace() or (separators and text[index] in ",;"):
            index += 1
        elif text.startswith("--", index):
            index = lua_token_end(text, index)
        else:
            break
    return index


def _match_brace(text, start):
    depth = 0
    index = start
    while index < len(text):
        end = lua_token_end(text, index)
        if end != index:
            index = end
            continue
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def parse_lua_value(text):
    text = text.strip()
    if text in ("true", "false"):
        return text == "true"
    if re.match(r"^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$", text):
        return float(text) if any(c in text for c in ".eE") else int(text)
    if text.startswith(('"', "'")) and text[-1:] == text[:1]:
        value = []
        cursor = 1
        escapes = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
        while cursor < len(text) - 1:
            char = text[cursor]
            if char == "\\" and cursor + 1 < len(text) - 1:
                cursor += 1
                number = re.match(r"\d{1,3}", text[cursor:])
                if number:
                    value.append(chr(int(number.group())))
                    cursor += len(number.group())
                    continue
                char = escapes.get(text[cursor], text[cursor])
            value.append(char)
            cursor += 1
        return "".join(value)
    return {"__raw__": text}


def format_lua_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(u"配置数值必须是有限数字")
        return repr(value) if isinstance(value, float) else str(value)
    if isinstance(value, dict) and "__raw__" in value:
        return value["__raw__"]
    if isinstance(value, dict):
        return "{ " + ", ".join("[%s] = %s" % (format_lua_value(str(k)), format_lua_value(v))
                                 for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "{ " + ", ".join(format_lua_value(v) for v in value) + " }"
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    text = re.sub(r"[\x00-\x1f]", lambda match: "\\%03d" % ord(match.group()), text)
    return '"%s"' % text


def world_override_source(text):
    """游戏回写的明文持久化文件含 KLEI 版本头；只处理已知明文格式。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    header = re.match(r"^KLEI[ \t]+1[ \t]+", text)
    if header:
        text = text[header.end():]
    return text


def parse_level_override(text):
    result = {"override_enabled": True, "preset": None, "overrides": {}, "extra": {}, "hasOverrides": False}
    if not text or not text.strip():
        return result
    text = world_override_source(text)
    start = skip_lua_space(text, 0)
    match = re.match(r"return\b", text[start:])
    if not match:
        raise ValueError(u"世界设置必须返回 Lua 配置表")
    opening = skip_lua_space(text, start + match.end(), separators=False)
    if text[opening:opening + 1] != "{":
        raise ValueError(u"世界设置必须返回 Lua 配置表")
    end = _match_brace(text, opening)
    if end < 0:
        raise ValueError(u"世界设置配置表未结束")
    body = text[opening + 1:end].strip()
    # 兼容早期客户端生成的双层括号模板。
    if body.startswith("{") and _match_brace(body, 0) == len(body) - 1:
        body = body[1:-1]
    for key, raw in split_lua_pairs(body):
        if key == "override_enabled":
            result[key] = parse_lua_value(raw)
        elif key == "preset":
            result[key] = parse_lua_value(raw)
        elif key == "overrides":
            if not raw.startswith("{") or _match_brace(raw, 0) != len(raw) - 1:
                raise ValueError(u"overrides 必须是 Lua 配置表")
            result[key] = {name: parse_lua_value(value) for name, value in split_lua_pairs(raw[1:-1])}
            result["hasOverrides"] = True
        else:
            result["extra"][key] = {"__raw__": raw}
    return result


def split_lua_pairs(body, with_spans=False):
    pairs = []
    index = 0
    key_pattern = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*|\[\s*([\"'])(.*?)\2\s*\]\s*=\s*", re.DOTALL)
    while True:
        index = skip_lua_space(body, index)
        if index >= len(body):
            return pairs
        match = key_pattern.match(body, index)
        if not match:
            raise ValueError(u"无法解析的配置项：%s" % body[index:index + 40])
        key = match.group(1) or match.group(3)
        start = match.end()
        cursor = start
        while cursor < len(body):
            end = lua_token_end(body, cursor)
            if end != cursor:
                cursor = end
                continue
            if body[cursor] == "{":
                end = _match_brace(body, cursor)
                if end < 0:
                    raise ValueError(u"Lua 配置表未结束")
                cursor = end + 1
                continue
            if body[cursor] in ",;":
                break
            cursor += 1
        value = body[start:cursor].strip()
        if not value:
            raise ValueError(u"配置项缺少值：%s" % key)
        pairs.append((key, value, start, cursor) if with_spans else (key, value))
        index = cursor + 1


def dump_level_override(data):
    lines = ["return {"]
    for key, value in sorted((data.get("extra") or {}).items()):
        field = key if re.match(r"^[A-Za-z_]\w*$", key) else "[%s]" % format_lua_value(key)
        lines.append("    %s = %s," % (field, format_lua_value(value)))
    lines.append("    override_enabled = %s," % ("true" if data.get("override_enabled", True) else "false"))
    if data.get("preset"):
        lines.append("    preset = %s," % format_lua_value(data["preset"]))
    overrides = data.get("overrides") or {}
    lines.append("    overrides = {")
    for key in sorted(overrides):
        lines.append("        %s = %s," % (key, format_lua_value(overrides[key])))
    lines.append("    },")
    lines.append("}")
    return "\n".join(lines) + "\n"


def world_settings_path(name, shard, base=None):
    """用户覆盖优先；兼容从游戏客户端导入的完整关卡定义。"""
    base = base or shard_dir(name, shard)
    user_path = os.path.join(base, "worldgenoverride.lua")
    level_path = os.path.join(base, "leveldataoverride.lua")
    return user_path if os.path.exists(user_path) or not os.path.exists(level_path) else level_path


def complete_level_definition(data):
    extra = data.get("extra") or {}
    return data.get("hasOverrides") and all(
        key in extra and extra[key].get("__raw__", "").strip() != "nil"
        for key in ("id", "name", "desc", "location"))


def preset_world_definition(data):
    return ((data.get("preset") is None or isinstance(data["preset"], str)) and
            set(data.get("extra") or {}) <= {"settings_preset", "worldgen_preset"})


def validate_world_override(text, filename, compile_lua=False):
    try:
        data = parse_level_override(text)
        if filename == "leveldataoverride.lua" and not complete_level_definition(data):
            raise ValueError(u"leveldataoverride.lua 必须包含 id、name、desc、location 和 overrides；预设配置应使用 worldgenoverride.lua")
        if compile_lua:
            validate_lua(world_override_source(text))
        return data
    except (ValueError, AgentError) as exc:
        raise AgentError(u"世界配置校验失败：%s" % str(exc), code="parse")


def prepare_world_settings(name, shard, ctx=None, base=None):
    """迁移旧面板写错文件名的预设表，完整关卡定义和未知格式不覆盖。"""
    with CONFIG_WRITE_LOCK:
        base = base or shard_dir(name, shard)
        level_path = os.path.join(base, "leveldataoverride.lua")
        user_path = os.path.join(base, "worldgenoverride.lua")
        compile_lua = bool(lua_binary())
        if os.path.exists(level_path):
            old_text = read_text(level_path)
            try:
                old_data = parse_level_override(old_text)
            except ValueError as exc:
                raise AgentError(u"%s leveldataoverride.lua 无法解析：%s" % (SCREEN_LABEL[shard], str(exc)), code="parse")
            if not complete_level_definition(old_data):
                if not preset_world_definition(old_data):
                    validate_world_override(old_text, "leveldataoverride.lua", compile_lua)
                text = dump_level_override(old_data)
                validate_world_override(text, "worldgenoverride.lua", compile_lua)
                if os.path.exists(user_path):
                    existing = parse_level_override(read_text(user_path))
                    if dump_level_override(existing) != text:
                        raise AgentError(u"%s 同时存在内容不同的 leveldataoverride.lua 与 worldgenoverride.lua，已保留两份文件，请先核对世界设置" % SCREEN_LABEL[shard], code="world_conflict")
                backup = level_path + ".preset-backup-" + uuid.uuid4().hex[:10] + ".bak"
                shutil.copy2(level_path, backup)
                write_atomic(user_path, text)
                if read_text(level_path) != old_text:
                    raise AgentError(u"迁移期间世界配置发生变化，已保留原文件和恢复副本", code="changed")
                os.unlink(level_path)
                if ctx:
                    ctx.log(u"%s 世界预设已迁移至 worldgenoverride.lua，原文件保存在 %s" % (SCREEN_LABEL[shard], os.path.basename(backup)))
            else:
                validate_world_override(old_text, "leveldataoverride.lua", compile_lua)
        target = world_settings_path(name, shard, base)
        validate_world_override(read_text(target), os.path.basename(target), compile_lua)
        return target


# --------------------------------------------------------------------------
# modoverrides.lua（沿用 mod_manager.py 的解析策略）
# --------------------------------------------------------------------------
MOD_KEY = re.compile(r'^\s*\[\s*["\']workshop-(\d+)["\']\s*\]\s*=')


def parse_mod_entries(text):
    if not text or not text.strip():
        return {}
    start_index = skip_lua_space(text, 0)
    start = re.match(r"return\s*\{", text[start_index:])
    if not start:
        raise ValueError(u"modoverrides.lua 格式不正确，无法安全解析")
    index = start_index + start.end()
    result = {}
    while True:
        index = skip_lua_space(text, index)
        if index >= len(text):
            raise ValueError(u"modoverrides.lua 缺少顶层结束括号")
        if text[index] == "}":
            if skip_lua_space(text, index + 1) != len(text):
                raise ValueError(u"modoverrides.lua 结束后存在多余内容")
            return result
        match = MOD_KEY.match(text[index:])
        if not match:
            raise ValueError(u"modoverrides.lua 存在无法识别的模组条目")
        mod_id = match.group(1)
        begin = index
        opening = skip_lua_space(text, index + match.end())
        if opening >= len(text) or text[opening] != "{":
            raise ValueError(u"模组条目必须是 Lua 表")
        end = _match_brace(text, opening)
        if end < 0:
            raise ValueError(u"模组条目未正确结束：%s" % mod_id)
        if mod_id in result:
            raise ValueError(u"重复的模组 ID：%s" % mod_id)
        result[mod_id] = text[begin:end + 1].strip()
        index = end + 1


def dump_mod_entries(entries):
    body = ",\n".join("    " + value for value in entries.values())
    return "return {\n" + body + ("\n" if body else "") + "}\n"


def mod_enabled_state(entry):
    opening = entry.find("{")
    if opening < 0:
        return None
    end = _match_brace(entry, opening)
    try:
        fields = split_lua_pairs(entry[opening + 1:end])
    except ValueError:
        return None
    for key, value in reversed(fields):
        if key == "enabled":
            start = skip_lua_space(value, 0)
            match = re.match(r"(true|false)\b", value[start:])
            if match and skip_lua_space(value, start + match.end()) == len(value):
                return match.group(1) == "true"
            return None
    return None


def set_mod_enabled(entry, enabled):
    opening = entry.find("{")
    if opening < 0:
        raise ValueError(u"模组配置不是 Lua 表")
    closing = _match_brace(entry, opening)
    fields = split_lua_pairs(entry[opening + 1:closing], with_spans=True)
    matches = [(start + opening + 1, end + opening + 1) for key, _value, start, end in fields if key == "enabled"]
    value = "true" if enabled else "false"
    for start, end in reversed(matches):
        begin = skip_lua_space(entry, start)
        literal = re.match(r"(?:true|false)\b", entry[begin:end])
        if literal and skip_lua_space(entry[begin:end], literal.end()) == end - begin:
            end = begin + literal.end()
            start = begin
        entry = entry[:start] + value + entry[end:]
    return entry if matches else entry[:opening + 1] + " enabled = " + value + "," + entry[opening + 1:]


def mod_option_count(entry):
    match = re.search(r"configuration_options\s*=\s*\{", entry)
    if not match:
        return 0
    end = _match_brace(entry, match.end() - 1)
    if end < 0:
        return 0
    body = entry[match.end():end].strip()
    return len([p for p in split_lua_pairs(body)])


def split_lua_tables(body):
    tables = []
    index = 0
    while index < len(body):
        token_end = lua_token_end(body, index)
        if token_end != index:
            index = token_end
            continue
        if body[index] != "{":
            index += 1
            continue
        end = _match_brace(body, index)
        if end < 0:
            raise ValueError(u"Lua 配置表未正确结束")
        tables.append(body[index + 1:end])
        index = end + 1
    return tables


def modinfo_paths(mod_id, shard=None):
    # 新版 DST 将模组按集群/分片下载到 ugc_mods，旧版使用 mods/workshop-ID。
    paths = []
    if shard:
        paths.extend(glob.glob(os.path.join(dst_root(), "ugc_mods", "*", shard,
                                            "content", "322330", mod_id, "modinfo.lua")))
    paths.extend(glob.glob(os.path.join(dst_root(), "ugc_mods", "*", "*",
                                        "content", "322330", mod_id, "modinfo.lua")))
    paths.extend([
        os.path.join(dst_root(), "mods", "workshop-" + mod_id, "modinfo.lua"),
        os.path.join(home_dir(), "Steam", "steamapps", "workshop", "content", "322330", mod_id, "modinfo.lua"),
        os.path.join(steamcmd_dir(), "steamapps", "workshop", "content", "322330", mod_id, "modinfo.lua"),
    ])
    return sorted(set(p for p in paths if os.path.isfile(p)),
                  key=lambda path: (0 if shard and (os.sep + shard + os.sep) in path else 1, -os.path.getmtime(path)))


def modinfo_path(mod_id, shard=None):
    return next(iter(modinfo_paths(mod_id, shard)), None)


def lua_binary():
    for command in ("lua5.1", "luajit", "lua", "lua5.4", "lua5.3"):
        found = which(command)
        if found:
            return found
    return None


LUA_SCHEMA_READER = r"""
local path = arg[1]
local env = {
  locale = "zh", folder_name = path:match("([^/]+)/modinfo.lua$") or "",
  ipairs = ipairs, pairs = pairs, next = next, tonumber = tonumber, tostring = tostring,
  type = type, select = select, unpack = unpack or table.unpack,
  math = math, string = string, table = table, assert = assert, error = error,
  print = function() end,
  ChooseTranslationTable = function(t) return t.zh or t.zht or t.en or t[1] or "" end,
}
env._G = env
env.modname = env.folder_name
local chunk, err
if setfenv then
  chunk, err = loadfile(path)
  if chunk then setfenv(chunk, env) end
else
  chunk, err = loadfile(path, "t", env)
end
if not chunk then error(err) end
local ticks = 0
debug.sethook(function()
  ticks = ticks + 1
  if ticks > 1000 then error("modinfo instruction limit") end
end, "", 10000)
local ok, failure = pcall(chunk)
debug.sethook()
if not ok then error(failure) end
local function quote(s)
  return '"' .. tostring(s):gsub('[%z\1-\31\\"]', function(c)
    if c == '\\' then return '\\\\' end
    if c == '"' then return '\\"' end
    return string.format('\\u%04x', string.byte(c))
  end) .. '"'
end
local function encode(v, depth)
  if depth > 20 then error("table depth limit") end
  local t = type(v)
  if t == "nil" then return "null" end
  if t == "boolean" then return tostring(v) end
  if t == "number" then
    if v ~= v or v == math.huge or v == -math.huge then return "null" end
    return tostring(v)
  end
  if t == "string" then return quote(v) end
  if t ~= "table" then return "null" end
  local parts = {}
  local n = #v
  if n > 0 then
    for i = 1, n do parts[#parts + 1] = encode(v[i], depth + 1) end
    return '[' .. table.concat(parts, ',') .. ']'
  end
  for k, value in pairs(v) do
    parts[#parts + 1] = quote(k) .. ':' .. encode(value, depth + 1)
  end
  return '{' .. table.concat(parts, ',') .. '}'
end
local schema = {}
for _, item in ipairs(env.configuration_options or {}) do
  if type(item) == "table" and type(item.name) == "string" and item.name ~= "" then
    local options = {}
    for _, opt in ipairs(item.options or {}) do
      if opt.data ~= nil then
        options[#options + 1] = { label = tostring(opt.description or opt.data), value = opt.data, hover = opt.hover }
      end
    end
    schema[#schema + 1] = { key = item.name, label = tostring(item.label or item.name), default = item.default, options = options }
  end
end
io.write(encode({ schema = schema, name = type(env.name) == "string" and env.name or nil }, 0))
"""


MODINFO_CACHE = {}


def evaluated_mod_schema(path):
    binary = lua_binary()
    if not binary:
        return None
    stat = os.stat(path)
    key = (path, stat.st_mtime_ns, stat.st_size, binary)
    if key in MODINFO_CACHE:
        return MODINFO_CACHE[key].get("schema")
    try:
        result = subprocess.run([binary, "-", path], input=LUA_SCHEMA_READER.encode("utf-8"),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        if result.returncode == 0:
            metadata = json.loads(result.stdout.decode("utf-8"))
            schema = metadata.get("schema") or []
            for item in schema:
                if not isinstance(item.get("options"), list):
                    item["options"] = []
            metadata["schema"] = schema
            if len(MODINFO_CACHE) > 512:
                MODINFO_CACHE.clear()
            MODINFO_CACHE[key] = metadata
            return schema
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    MODINFO_CACHE[key] = {}
    return None


def parse_modinfo_schema(mod_id, shard=None):
    """解析服务器上已下载模组的 modinfo.lua，取出配置项定义。返回 None 表示模组未下载。"""
    path = modinfo_path(mod_id, shard)
    if not path:
        return None
    evaluated = evaluated_mod_schema(path)
    if evaluated is not None:
        return evaluated
    text = read_text(path)
    if not text:
        return None
    match = re.search(r"configuration_options\s*=\s*\{", text)
    if not match:
        return []
    end = _match_brace(text, match.end() - 1)
    body = text[match.end():end] if end > 0 else ""
    schema = []
    for item_body in split_lua_tables(body):
        pairs = dict(split_lua_pairs(item_body))
        key = parse_lua_value(pairs.get("name", '""'))
        if not isinstance(key, str) or not key:
            continue
        label = parse_lua_value(pairs.get("label") or pairs.get("name") or '""')
        default = parse_lua_value(pairs["default"]) if "default" in pairs else None
        options = []
        options_match = re.search(r"options\s*=\s*\{", item_body)
        if options_match:
            options_end = _match_brace(item_body, options_match.end() - 1)
            options_body = item_body[options_match.end():options_end] if options_end > 0 else ""
            for opt_body in split_lua_tables(options_body):
                opt = dict(split_lua_pairs(opt_body))
                if "data" not in opt:
                    continue
                description = parse_lua_value(opt.get("description", '""'))
                hover = parse_lua_value(opt.get("hover", '""'))
                options.append({
                    "label": description if isinstance(description, str) else str(description),
                    "value": parse_lua_value(opt["data"]),
                    "hover": hover if isinstance(hover, str) else "",
                })
        schema.append({
            "key": key,
            "label": label if isinstance(label, str) else key,
            "default": default,
            "options": options,
        })
    return schema


def entry_options_span(entry):
    """返回 (configuration_options 起始, 表体起始, 结束大括号位置)，没有则 (None, None, None)。"""
    match = re.search(r"configuration_options\s*=\s*\{", entry)
    if not match:
        return None, None, None
    end = _match_brace(entry, match.end() - 1)
    if end < 0:
        return None, None, None
    return match.start(), match.end(), end


def local_mod_name(mod_id):
    info = modinfo_path(mod_id)
    if info:
        evaluated_mod_schema(info)
        stat = os.stat(info)
        metadata = MODINFO_CACHE.get((info, stat.st_mtime_ns, stat.st_size, lua_binary()), {})
        if metadata.get("name"):
            return metadata["name"]
    text = read_text(info) if info else ""
    match = re.search(r'^\s*name\s*=\s*(\[\[[\s\S]*?\]\]|"[^"\n]+"|\'[^\'\n]+\')', text, re.MULTILINE)
    if not match:
        return None
    value = match.group(1)
    if value.startswith("[["):
        value = value[2:-2]
    return value.strip().strip('"').strip("'")


def installed_mods():
    paths = glob.glob(os.path.join(dst_root(), "mods", "workshop-*", "modinfo.lua"))
    paths += glob.glob(os.path.join(dst_root(), "ugc_mods", "*", "*", "content", "322330", "*", "modinfo.lua"))
    for root in (os.path.join(home_dir(), "Steam"), steamcmd_dir()):
        paths += glob.glob(os.path.join(root, "steamapps", "workshop", "content", "322330", "*", "modinfo.lua"))
    ids = set(os.path.basename(os.path.dirname(p)).replace("workshop-", "") for p in paths)
    return {mod_id: local_mod_name(mod_id) for mod_id in ids if mod_id.isdigit()}


# --------------------------------------------------------------------------
# screen / 进程
# --------------------------------------------------------------------------
def screen_sessions():
    code, output = run(["screen", "-ls"], timeout=15, env=dict(os.environ, LC_ALL="C"))
    sessions = []
    for line in output.splitlines():
        line = line.strip()
        # screen 4.9 会在名称与状态之间输出创建时间，不能将其并入名称。
        match = re.match(r"^(\d+)\.(.+?)\s+(?:\(\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}\s+\d{1,2}:\d{2}:\d{2}\)\s+)?\((Detached|Attached|Dead \?\?\?|Multiple)\)\s*$", line)
        if match:
            sessions.append({"pid": int(match.group(1)), "name": match.group(2).strip(),
                             "state": match.group(3)})
    return sessions


def session_name(name, shard):
    return u"%s %s" % (SCREEN_LABEL[shard], name)


def session_exists(name, shard, sessions=None):
    target = session_name(name, shard)
    if sessions is None:
        sessions = screen_sessions_cached()
    return any(item["name"] == target for item in sessions)


def shard_processes(proc_root="/proc"):
    """只识别当前运行账号、存档目录中的游戏本体，排除 screen 等外层进程。"""
    result = []
    if not os.path.isdir(proc_root):
        return result
    try:
        boot = float(read_text(os.path.join(proc_root, "uptime")).split()[0])
    except (ValueError, IndexError):
        boot = 0
    tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    for entry in os.listdir(proc_root):
        if not entry.isdigit():
            continue
        base = os.path.join(proc_root, entry)
        argv = read_text(os.path.join(base, "cmdline")).rstrip("\x00").split("\x00")
        if not argv or not re.fullmatch(r"dontstarve_dedicated_server(?:_nullrenderer)?(?:_x64)?", os.path.basename(argv[0])):
            continue
        uid = re.search(r"^Uid:\s+\d+\s+(\d+)", read_text(os.path.join(base, "status")), re.MULTILINE)
        if not uid or int(uid.group(1)) != os.geteuid():
            continue
        def option(key, default=None):
            try:
                return argv[argv.index(key) + 1]
            except (ValueError, IndexError):
                return default
        conf, shard = option("-conf_dir"), option("-shard")
        if not conf or shard not in SHARDS or option("-cluster", "Cluster_1") != "Cluster_1":
            continue
        storage = option("-persistent_storage_root")
        if not storage:
            environment = read_text(os.path.join(base, "environ")).split("\x00")
            process_home = next((item[5:] for item in environment if item.startswith("HOME=")), None)
            if not process_home:
                try:
                    process_home = pwd.getpwuid(int(uid.group(1))).pw_dir
                except KeyError:
                    continue
            storage = os.path.join(process_home, ".klei")
        if not os.path.isabs(storage) or os.path.realpath(storage) != os.path.realpath(klei_dir()):
            continue
        started = 0
        stat = read_text(os.path.join(base, "stat"))
        parts = stat.rsplit(")", 1)
        if len(parts) == 2:
            fields = parts[1].split()
            if len(fields) > 19 and boot:
                try:
                    started = boot - (int(fields[19]) / float(tick))
                except (ValueError, IndexError):
                    started = 0
        result.append({
            "pid": int(entry),
            "conf": conf,
            "shard": shard,
            "uptime": int(max(started, 0)),
        })
    return result


def shard_process(name, shard):
    target = PREFIX + name
    for proc in shard_processes():
        if proc["conf"] == target and proc["shard"] == shard:
            return proc
    return None


def is_running(name, shard):
    return shard_process(name, shard) is not None


# --------------------------------------------------------------------------
# 日志与玩家
# --------------------------------------------------------------------------
def log_path(name, shard, chat=False):
    return os.path.join(shard_dir(name, shard), "server_chat_log.txt" if chat else "server_log.txt")


def tail_lines(path, count=400):
    try:
        size = os.path.getsize(path)
    except OSError:
        return []
    with open(path, "rb") as handle:
        block = 8192
        data = b""
        while size > 0 and data.count(b"\n") <= count:
            read_size = min(block, size)
            size -= read_size
            handle.seek(size)
            data = handle.read(read_size) + data
    lines = data.decode("utf-8", "replace").splitlines()
    return lines[-count:]


PLAYER_LIST_KINDS = ("adminlist", "whitelist", "blocklist")
PLAYER_ID_RE = re.compile(r"^(?:KU|OU)_[A-Za-z0-9_-]{1,64}$")
PLAYER_HISTORY_CACHE = {}


def read_player_lists(name):
    lists = {}
    for kind in PLAYER_LIST_KINDS:
        canonical = os.path.join(cluster_dir(name), kind + ".txt")
        paths = [canonical] if os.path.exists(canonical) else [
            os.path.join(shard_dir(name, shard), kind + ".txt") for shard in SHARDS]
        ids = []
        for path in paths:
            for line in read_text(path).splitlines():
                value = line.strip().lstrip("\ufeff")
                if value and not value.startswith("#") and value not in ids:
                    ids.append(value)
        lists[kind] = ids
    return lists


def normalize_player_ids(entries):
    if not isinstance(entries, list):
        raise AgentError(u"名单必须为玩家 ID 列表", code="bad_list")
    ids = []
    for entry in entries:
        value = str(entry).strip().lstrip("\ufeff")
        if not PLAYER_ID_RE.match(value):
            raise AgentError(u"玩家 ID 格式不正确：%s" % value, code="bad_player")
        if value not in ids:
            ids.append(value)
    return ids


@contextmanager
def player_lists_lock(name):
    folder = os.path.join(panel_dir(), "list-locks")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name + ".lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def mod_config_lock():
    os.makedirs(panel_dir(), exist_ok=True)
    with CONFIG_WRITE_LOCK, open(os.path.join(panel_dir(), "mod-config.lock"), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write_player_lists(name, patch):
    for kind, ids in patch.items():
        text = "\n".join(ids)
        write_atomic(os.path.join(cluster_dir(name), kind + ".txt"), text + ("\n" if text else ""))


def player_identity(line):
    auth = re.search(r"Client authenticated:\s*\(((?:KU|OU)_[A-Za-z0-9_-]+)\)\s*(.*)$", line)
    if auth:
        return {"klei": auth.group(1), "name": auth.group(2).strip()}
    announcement = re.search(r"((?:KU|OU)_[A-Za-z0-9_-]+)\s*/", line)
    if announcement:
        prefix = line[:announcement.start()].rstrip(" /\t")
        prefix = re.sub(r"^\s*\[[^\]]*\]:?\s*", "", prefix)
        prefix = re.sub(r"^(?:Join|Leave)\s+announce(?:ment)?:\s*", "", prefix, flags=re.I)
        return {"klei": announcement.group(1), "name": prefix}
    chat = re.search(r"\[Say\]\s*\(((?:KU|OU)_[A-Za-z0-9_-]+)\)\s*(.*?)\s*:\s*", line)
    if chat:
        return {"klei": chat.group(1), "name": chat.group(2).strip()}
    return None


def player_history_sources(name):
    sources = []
    for shard in SHARDS:
        base = shard_dir(name, shard)
        paths = glob.glob(os.path.join(base, "server*_log*.txt"))
        for kind in ("server_log", "server_chat_log"):
            paths += glob.glob(os.path.join(base, "backup", kind, "*"))
        for path in set(paths):
            if os.path.isfile(path) and not os.path.islink(path):
                sources.append((path, shard))
    return sorted(sources, key=lambda item: mtime(item[0]))


def read_player_history_file(path):
    stat = os.stat(path)
    signature = (stat.st_mtime_ns, stat.st_size)
    cached = PLAYER_HISTORY_CACHE.get(path)
    if cached and cached["signature"] == signature:
        return cached["players"]
    players = {}
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            item = player_identity(line)
            if not item or not PLAYER_ID_RE.match(item["klei"]):
                continue
            existing = players.setdefault(item["klei"], {"klei": item["klei"], "name": "", "aliases": []})
            nickname = item["name"]
            if nickname:
                existing["name"] = nickname
                if nickname not in existing["aliases"]:
                    existing["aliases"].append(nickname)
    if len(PLAYER_HISTORY_CACHE) >= 512:
        PLAYER_HISTORY_CACHE.clear()
    PLAYER_HISTORY_CACHE[path] = {"signature": signature, "players": list(players.values())}
    return PLAYER_HISTORY_CACHE[path]["players"]


def op_players_history(params, ctx):
    name = require_cluster(params)
    players = {}

    def remember(item, shard=None):
        entry = players.setdefault(item["klei"], {"klei": item["klei"], "name": "", "aliases": [], "shards": []})
        if item.get("name"):
            entry["name"] = item["name"]
        for nickname in item.get("aliases") or [item.get("name")]:
            if nickname and nickname not in entry["aliases"]:
                entry["aliases"].append(nickname)
        if shard and shard not in entry["shards"]:
            entry["shards"].append(shard)
        for saved_shard in item.get("shards", []):
            if saved_shard in SHARDS and saved_shard not in entry["shards"]:
                entry["shards"].append(saved_shard)

    for item in load_player_history_archive(name):
        remember(item)
    # 兼容旧脚本保存的历史玩家文件。
    for line in read_text(os.path.join(cluster_dir(name), "name_list.txt")).splitlines():
        match = re.search(r"((?:KU|OU)_[A-Za-z0-9_-]+)\)?\s*(.*)$", line)
        if match:
            remember({"klei": match.group(1), "name": match.group(2).strip()})
    sources = player_history_sources(name)
    for path, shard in sources:
        try:
            for item in read_player_history_file(path):
                remember(item, shard)
        except OSError:
            continue  # 日志轮转期间重新读取即可。
    lists = read_player_lists(name)
    for ids in lists.values():
        for userid in ids:
            if userid not in players:
                remember({"klei": userid, "name": ""})
    return {"name": name, "players": sorted(players.values(), key=lambda item: ((item["name"] or item["klei"]).casefold(), item["klei"])),
            "lists": lists, "sources": len(sources)}


def player_history_archive_path(name):
    return os.path.join(cluster_dir(name), ".dst-panel-player-history.json")


def load_player_history_archive(name):
    try:
        data = json.loads(read_text(player_history_archive_path(name)) or "{}")
        return [item for item in data.get("players", []) if isinstance(item, dict)
                and PLAYER_ID_RE.match(str(item.get("klei") or ""))]
    except (ValueError, AttributeError, TypeError):
        return []


def op_players_setList(params, ctx):
    name = require_cluster(params)
    kind = params.get("kind")
    userid = str(params.get("klei") or "").strip()
    if kind not in PLAYER_LIST_KINDS or not PLAYER_ID_RE.match(userid):
        raise AgentError(u"名单类型或玩家 ID 不正确", code="bad_player")
    if not isinstance(params.get("enabled"), bool):
        raise AgentError(u"请指定加入或移出名单", code="bad_list")
    with CONFIG_WRITE_LOCK, player_lists_lock(name):
        lists = read_player_lists(name)
        ids = list(lists[kind])
        if params["enabled"] and userid not in ids:
            ids.append(userid)
        if not params["enabled"]:
            ids = [item for item in ids if item != userid]
        if ids != lists[kind]:
            write_player_lists(name, {kind: ids})
        lists[kind] = ids
    ctx.log(u"%s：%s %s" % (kind, u"加入" if params["enabled"] else u"移出", userid))
    return {"lists": lists, "restartRequired": any(is_running(name, shard) for shard in default_shards(name))}


ONLINE_PLAYER_CACHE = {}
ONLINE_PLAYER_LOCK = threading.RLock()
ONLINE_PLAYER_TIMEOUT = 2.5
ONLINE_LOG_PREFIX = re.compile(r"^\[\d+:\d+:\d+(?:\.\d+)?\]:\s*")


def parse_player_snapshot(data):
    """校验一次有完成标记的游戏快照，空列表与查询失败必须区分。"""
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError(u"游戏暂未提供玩家列表")
    rows = data.get("players")
    if rows == {} and data.get("count") == 0:
        rows = []  # 游戏 json 模块将空 Lua 表编码为 {}。
    if not isinstance(rows, list) or len(rows) > 1024 or type(data.get("count")) is not int or data["count"] != len(rows):
        raise ValueError(u"玩家快照不完整")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not PLAYER_ID_RE.fullmatch(str(row.get("klei") or "")):
            raise ValueError(u"玩家快照包含无效 ID")
        userid = row["klei"]
        result[userid] = {"klei": userid, "name": str(row.get("name") or userid)[:512],
                          "steam": str(row["steam"]) if row.get("steam") else None,
                          "prefab": str(row.get("prefab") or ""), "admin": row.get("admin") is True,
                          "localPlayer": row.get("localPlayer") is True}
    return list(result.values())


def query_player_snapshots(name, running):
    """从当前日志偏移处接收只读控制台响应，不扫描历史日志或假定历史玩家仍在线。"""
    requests, snapshots, errors = {}, {}, {}
    for shard in running:
        marker = "__DSTP_ONLINE_" + uuid.uuid4().hex + ":"
        path = log_path(name, shard)
        try:
            info = os.stat(path)
            requests[shard] = {"path": path, "inode": (info.st_dev, info.st_ino), "offset": info.st_size,
                               "buffer": b"", "marker": marker}
            # GetClientTable 与游戏内玩家面板一致，包含各世界及选角玩家。
            # 专用服务器的 performance 行是虚拟主机，可能与真实玩家使用相同 userid。
            command = ('local ok,e=pcall(function() local t=TheNet:GetClientTable() '
                       'if t==nil then error("client table unavailable") end local a={} '
                       'for _,p in ipairs(AllPlayers or {}) do if p.userid then a[p.userid]=true end end '
                       'local r={} for _,v in ipairs(t) do if TheNet:GetServerIsClientHosted() or v.performance==nil then '
                       'r[#r+1]={klei=v.userid,name=v.name,steam=v.netid,prefab=v.prefab,admin=v.admin or false,localPlayer=a[v.userid] or false} end end '
                       'print(%s..require("json").encode({players=r,count=#r})) end) '
                       'if not ok then print(%s..require("json").encode({error=tostring(e)})) end') % (lua_string(marker), lua_string(marker))
            code, _output = stuff(name, shard, command, timeout=2)
            if code != 0:
                raise ValueError(u"无法访问游戏控制台")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            errors[shard] = u"无法读取游戏控制台，请检查 screen 与控制台设置"
            requests.pop(shard, None)
    deadline = time.monotonic() + ONLINE_PLAYER_TIMEOUT
    while requests and time.monotonic() < deadline:
        for shard, request in list(requests.items()):
            try:
                info = os.stat(request["path"])
                identity = (info.st_dev, info.st_ino)
                if identity != request["inode"] or info.st_size < request["offset"]:
                    request.update(inode=identity, offset=0, buffer=b"")
                with open(request["path"], "rb") as handle:
                    handle.seek(request["offset"])
                    chunk = handle.read(131072)
                request["offset"] += len(chunk)
                parts = (request["buffer"] + chunk).split(b"\n")
                request["buffer"] = parts.pop()[-131072:]
                for raw in parts:
                    text = ONLINE_LOG_PREFIX.sub("", raw.decode("utf-8", "replace").strip())
                    if not text.startswith(request["marker"]):
                        continue
                    snapshots[shard] = parse_player_snapshot(json.loads(text[len(request["marker"]):]))
                    del requests[shard]
                    break
            except (OSError, ValueError, TypeError):
                errors[shard] = u"游戏玩家快照暂不可用"
                requests.pop(shard, None)
        if requests:
            time.sleep(.05)
    for shard in requests:
        errors[shard] = u"读取在线玩家超时，游戏可能正在加载或控制台未启用"
    return snapshots, errors


def online_players(name, states=None, force=False):
    states = states or {shard: shard_process(name, shard) for shard in default_shards(name)}
    running = [shard for shard in SHARDS if states.get(shard)]
    signature = tuple((shard, states[shard].get("pid")) for shard in running)
    key = cluster_dir(name)
    with ONLINE_PLAYER_LOCK:
        cached = ONLINE_PLAYER_CACHE.get(key)
        if cached and cached["signature"] == signature and time.monotonic() - cached["at"] < (0.5 if force else 3):
            return cached["data"]
        snapshots, errors = query_player_snapshots(name, running) if running else ({}, {})
        # 各分片的 GetClientTable 都是房间全局列表；选用一份完整快照，避免相加或合并旧副本。
        source = next((shard for shard in SHARDS if shard in snapshots), None)
        available = not running or source is not None
        players = []
        for player in snapshots.get(source, []):
            locations = [shard for shard in running if any(row["klei"] == player["klei"] and row["localPlayer"] for row in snapshots.get(shard, []))]
            item = {key: value for key, value in player.items() if key != "localPlayer"}
            item.update(shards=locations, shard=locations[0] if len(locations) == 1 else None,
                        state="world" if len(locations) == 1 else "migrating" if locations else "connecting")
            players.append(item)
        shard_data = {}
        for shard in SHARDS:
            local = [player for player in players if shard in player["shards"]]
            known = shard not in running or shard in snapshots
            shard_data[shard] = {"players": local, "playerCount": len(local) if known else None,
                                 "playersAvailable": known, "playersError": errors.get(shard)}
        data = {"players": players, "playerCount": len(players) if available else None,
                "playersAvailable": available, "playersCheckedAt": ts(), "playersSource": "live",
                "playersError": None if available else u"暂时无法读取在线玩家，请稍后刷新",
                "shards": shard_data}
        ONLINE_PLAYER_CACHE[key] = {"signature": signature, "at": time.monotonic(), "data": data}
        return data


def detect_startup(lines):
    """返回 (状态, 说明)。状态：ok / fail / pending"""
    joined = "\n".join(lines)
    for marker, message in FAIL_MARKERS:
        if marker in joined:
            return "fail", message
    if "[Shard] secondary shard LUA is now ready!" in joined:
        return "ok", u"从世界已就绪"
    for marker in OK_MARKERS:
        if marker in joined:
            return "ok", u"世界已注册到 Steam"
    if "Generating world with these parameters" in joined:
        return "pending", u"正在生成世界"
    if "Loading world" in joined or "Registering prefabs" in joined:
        return "pending", u"正在加载世界"
    return "pending", u"启动中"


# --------------------------------------------------------------------------
# 存档位（集群）
# --------------------------------------------------------------------------
def valid_name(name):
    return bool(re.match(r"^[A-Za-z0-9_\u4e00-\u9fa5\-\.]{1,32}$", str(name or "")))


def cluster_names():
    root = klei_dir()
    if not os.path.isdir(root):
        return []
    names = []
    for entry in sorted(os.listdir(root)):
        if not entry.startswith(PREFIX):
            continue
        name = entry[len(PREFIX):]
        if (not valid_name(name) or re.search(r"\.prerestore-\d{14}(?:-[a-f0-9]+)?$", name)
                or os.path.islink(os.path.join(root, entry))):
            continue
        if os.path.isdir(os.path.join(root, entry, "Cluster_1")):
            names.append(name)
    return names


def shard_info(name, shard, sessions=None):
    path = shard_dir(name, shard)
    exists = os.path.isdir(path)
    proc = shard_process(name, shard) if exists else None
    if sessions is None:
        sessions = screen_sessions_cached()
    save_dir = os.path.join(path, "save")
    info = {
        "shard": shard,
        "label": SCREEN_LABEL[shard],
        "exists": exists,
        "running": bool(proc),
        "pid": proc["pid"] if proc else None,
        "uptime": proc["uptime"] if proc else 0,
        "session": session_exists(name, shard, sessions) if exists else False,
        "hasSave": os.path.isdir(save_dir) and bool(os.listdir(save_dir)) if os.path.isdir(save_dir) else False,
        "lastSave": mtime(save_dir) if os.path.isdir(save_dir) else 0,
        "port": None,
        "mods": 0,
        "modsEnabled": 0,
        "sizeBytes": dir_size_cached(path) if exists else 0,
    }
    if exists:
        ini = load_ini(os.path.join(path, "server.ini"))
        info["port"] = ini.get("NETWORK", "server_port")
        try:
            entries = parse_mod_entries(read_text(os.path.join(path, "modoverrides.lua")))
            info["mods"] = len(entries)
            info["modsEnabled"] = sum(mod_enabled_state(entry) is not False for entry in entries.values())
        except ValueError:
            info["mods"] = -1
            info["modsEnabled"] = -1
    info.update(players=[], playerCount=None if proc else 0, playersAvailable=not bool(proc))
    return info


def cluster_info(name, sessions=None):
    path = cluster_dir(name)
    ini = load_ini(os.path.join(path, "cluster.ini"))
    if sessions is None:
        sessions = screen_sessions_cached()
    master = shard_info(name, "Master", sessions)
    caves = shard_info(name, "Caves", sessions)
    online = online_players(name, {"Master": master if master["running"] else None, "Caves": caves if caves["running"] else None})
    master.update(online["shards"]["Master"])
    caves.update(online["shards"]["Caves"])
    token = read_text(os.path.join(path, "cluster_token.txt")).strip()
    return {
        "name": name,
        "path": path,
        "displayName": ini.get("NETWORK", "cluster_name") or (u"存档位 " + name),
        "description": ini.get("NETWORK", "cluster_description") or "",
        "hasPassword": bool(ini.get("NETWORK", "cluster_password")),
        "maxPlayers": ini.get("GAMEPLAY", "max_players", 6),
        "gameMode": ini.get("GAMEPLAY", "game_mode", "survival"),
        "pvp": parse_ini_value(ini.get("GAMEPLAY", "pvp", "false")),
        "intention": ini.get("NETWORK", "cluster_intention", "cooperative"),
        "lanOnly": parse_ini_value(ini.get("NETWORK", "lan_only_cluster", "false")),
        "tokenSet": bool(token),
        "hasCaves": caves["exists"],
        "running": master["running"] or caves["running"],
        "players": online["players"], "playerCount": online["playerCount"],
        "playersAvailable": online["playersAvailable"], "playersCheckedAt": online["playersCheckedAt"],
        "playersError": online["playersError"],
        "master": master,
        "caves": caves,
        "updatedAt": max(mtime(path), master["lastSave"], caves["lastSave"]),
        "sizeBytes": master["sizeBytes"] + caves["sizeBytes"],
    }


def has_world_save(base):
    session = os.path.join(base, "save", "session")
    if not os.path.isdir(session):
        return False
    for name in os.listdir(session):
        directory = os.path.join(session, name)
        if os.path.isdir(directory) and not os.path.islink(directory):
            if any(re.fullmatch(r"\d+(?:\.zip)?", leaf) and os.path.isfile(os.path.join(directory, leaf))
                   for leaf in os.listdir(directory)):
                return True
    return False


def ensure_cluster_files(name, ctx=None):
    """补齐 server.ini / worldgenoverride.lua / modoverrides.lua / 令牌文件。"""
    path = cluster_dir(name)
    if not os.path.isdir(path):
        os.makedirs(path)
    created = []
    cluster_ini = os.path.join(path, "cluster.ini")
    if not os.path.exists(cluster_ini):
        write_atomic(cluster_ini, CLUSTER_INI_TEMPLATE.format(name=u"存档位 " + name).replace("master_port = 10888", "master_port = %d" % free_port(10888, used_ports())))
        created.append("cluster.ini")
    token = os.path.join(path, "cluster_token.txt")
    if not os.path.exists(token):
        write_atomic(token, "")
        created.append("cluster_token.txt")
    defaults = {"Master": (MASTER_INI_TEMPLATE, 10999, FOREST_OVERRIDE_TEMPLATE),
                "Caves": (CAVES_INI_TEMPLATE, 10998, CAVES_OVERRIDE_TEMPLATE)}
    for shard in SHARDS:
        base = shard_dir(name, shard)
        if shard == "Caves" and not os.path.isdir(base):
            continue
        if not os.path.isdir(base):
            os.makedirs(base)
        template, port, world = defaults[shard]
        ini_path = os.path.join(base, "server.ini")
        if not os.path.exists(ini_path):
            write_shard_ini(name, shard)
            created.append("%s/server.ini" % shard)
        world_path = os.path.join(base, "worldgenoverride.lua")
        if not os.path.exists(world_path) and not os.path.exists(os.path.join(base, "leveldataoverride.lua")) and not has_world_save(base):
            write_atomic(world_path, world)
            created.append("%s/worldgenoverride.lua" % shard)
        mod_path = os.path.join(base, "modoverrides.lua")
        if not os.path.exists(mod_path):
            write_atomic(mod_path, "return {  }")
            created.append("%s/modoverrides.lua" % shard)
    for kind in PLAYER_LIST_KINDS:
        target = os.path.join(path, kind + ".txt")
        legacy = [os.path.join(shard_dir(name, shard), kind + ".txt") for shard in SHARDS]
        if not os.path.exists(target) and not any(os.path.exists(old) for old in legacy):
            write_atomic(target, "")
    if ctx and created:
        ctx.log(u"已补齐缺失文件：%s" % ", ".join(created))
    return created


def free_port(base=10999, taken=None):
    taken = set(taken or [])
    port = base
    while port in taken:
        port += 1
    return port


def used_ports(exclude=None):
    ports = set()
    for name in cluster_names():
        if name == exclude:
            continue
        cluster = load_ini(os.path.join(cluster_dir(name), "cluster.ini"))
        values = [cluster.get("SHARD", "master_port")]
        for shard in SHARDS:
            ini = load_ini(os.path.join(shard_dir(name, shard), "server.ini"))
            values.extend([ini.get("NETWORK", "server_port"), ini.get("STEAM", "master_server_port"),
                           ini.get("STEAM", "authentication_port")])
        for value in values:
            try:
                ports.add(int(value))
            except (TypeError, ValueError):
                pass
    return ports


def write_shard_ini(name, shard, destination=None):
    taken = used_ports()
    template, base = (MASTER_INI_TEMPLATE, 10999) if shard == "Master" else (CAVES_INI_TEMPLATE, 10998)
    ini = Ini.parse(template.format(port=free_port(base, taken)))
    port = int(ini.get("NETWORK", "server_port"))
    taken.add(port)
    steam = free_port(27016 if shard == "Master" else 27017, taken)
    taken.add(steam)
    auth = free_port(8766 if shard == "Master" else 8767, taken)
    ini.apply_patch({"STEAM.master_server_port": steam, "STEAM.authentication_port": auth})
    save_ini(destination or os.path.join(shard_dir(name, shard), "server.ini"), ini)



# --------------------------------------------------------------------------
# 错误与上下文
# --------------------------------------------------------------------------
class AgentError(Exception):
    def __init__(self, message, code="error", **extra):
        Exception.__init__(self, message)
        self.message = message
        self.code = code
        self.extra = extra


class Ctx(object):
    """一次请求的执行上下文，负责流式日志与子进程登记。"""

    def __init__(self, emit, op):
        self.emit = emit
        self.op = op
        self.cancelled = False
        self.secrets = []

    def redact(self, text):
        result = str(text)
        for secret in self.secrets:
            if secret:
                result = result.replace(secret, u"[已隐藏]")
        return result

    def log(self, text):
        self.emit({"event": "log", "op": self.op, "text": self.redact(text)})

    def step(self, text):
        self.log(u"== %s" % text)

    def run(self, cmd, cwd=None, timeout=None, input_text=None, quiet=False, env=None):
        code, output = run(cmd, cwd=cwd, timeout=timeout,
                           input_text=input_text,
                           stream=None if quiet else self.log, env=env)
        if quiet and output:
            for line in output.splitlines()[-20:]:
                self.log(line)
        return code, output


# 清理与面板发起的安装、更新、启动互斥；嵌套调用复用同一文件锁。
DISK_ACTIVITY_LOCK = threading.RLock()
DISK_ACTIVITY_LOCAL = threading.local()


@contextmanager
def disk_activity_lock(blocking=True):
    if not DISK_ACTIVITY_LOCK.acquire(blocking):
        raise AgentError(u"安装、更新或启动正在进行，请稍后清理", code="busy")
    try:
        if getattr(DISK_ACTIVITY_LOCAL, "depth", 0):
            DISK_ACTIVITY_LOCAL.depth += 1
            try:
                yield
            finally:
                DISK_ACTIVITY_LOCAL.depth -= 1
            return
        os.makedirs(panel_dir(), exist_ok=True)
        with open(os.path.join(panel_dir(), "disk-maintenance.lock"), "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except (IOError, OSError):
                raise AgentError(u"其他进程正在安装、更新或清理，请稍后重试", code="busy")
            DISK_ACTIVITY_LOCAL.depth = 1
            try:
                yield
            finally:
                DISK_ACTIVITY_LOCAL.depth = 0
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        DISK_ACTIVITY_LOCK.release()


def disk_operation(function):
    @wraps(function)
    def wrapped(params, ctx):
        with disk_activity_lock():
            return function(params, ctx)
    return wrapped


def server_operation(function):
    @wraps(function)
    def wrapped(params, ctx):
        with disk_activity_lock(blocking=False):
            return function(params, ctx)
    return wrapped


def require_name(params):
    name = params.get("name") or params.get("cluster")
    if not valid_name(name):
        raise AgentError(u"存档位名称不合法", code="bad_name")
    return str(name)


def require_cluster(params):
    name = require_name(params)
    if not os.path.isdir(cluster_dir(name)):
        raise AgentError(u"存档位不存在：%s" % name, code="not_found")
    return name


def param_shards(params, name=None):
    shards = params.get("shards")
    if isinstance(shards, str):
        shards = [shards]
    if not shards:
        shards = default_shards(name) if name else ["Master"]
    return [s for s in shards if s in SHARDS]


def default_shards(name):
    if name and os.path.isdir(shard_dir(name, "Caves")):
        return ["Master", "Caves"]
    return ["Master"]


def lua_string(text):
    escaped = str(text).replace("\\", "\\\\").replace('"', '\\"')
    return '"%s"' % escaped


def read_from(path, offset):
    try:
        size = os.path.getsize(path)
    except OSError:
        return "", 0
    if size < offset:
        offset = 0
    try:
        with open(path, "rb") as handle:
            handle.seek(offset)
            data = handle.read()
    except (IOError, OSError):
        return "", offset
    return data.decode("utf-8", "replace"), size


def file_offset(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


# --------------------------------------------------------------------------
# 启停
# --------------------------------------------------------------------------
def stuff(name, shard, command, timeout=20):
    session = session_name(name, shard)
    payload = command if command.endswith("\n") else command + "\n"
    return run(["screen", "-S", session, "-p", "0", "-X", "stuff", payload], timeout=timeout)


def quit_session(name, shard):
    return run(["screen", "-X", "-S", session_name(name, shard), "quit"], timeout=20)


def stop_shard(name, shard, ctx, save=True, announce=None, wait=30):
    session = session_name(name, shard)
    proc = shard_process(name, shard)
    if not proc and not session_exists(name, shard):
        ctx.log(u"%s 未在运行" % session)
        return {"shard": shard, "stopped": True, "wasRunning": False}
    def failed(message, output=""):
        detail = str(output or "").strip()[-700:]
        message = u"%s：%s%s" % (session, message, (u"；" + detail) if detail else "")
        ctx.log(message)
        return {"shard": shard, "stopped": False, "wasRunning": True, "state": "fail", "message": message}
    if proc and not session_exists(name, shard):
        return failed(u"找不到当前运行账号的 screen 控制会话，未强制结束游戏；请核对游戏运行账号和启动方式")
    ctx.step(u"关闭 %s" % session)
    if announce:
        code, output = stuff(name, shard, "c_announce(%s)" % lua_string(announce))
        if code:
            return failed(u"无法发送关服预告，请检查当前账号的 screen 会话", output)
        time.sleep(4)
    if save:
        code, output = stuff(name, shard, "c_save()")
        if code:
            return failed(u"无法发送保存指令，已取消关服", output)
        time.sleep(3)
    code, output = stuff(name, shard, "c_shutdown(true)")
    if code:
        return failed(u"无法发送安全关闭指令，未强制结束游戏", output)
    deadline = time.time() + wait
    while time.time() < deadline:
        if not is_running(name, shard) and not session_exists(name, shard):
            break
        time.sleep(1)
    proc = shard_process(name, shard)
    if proc:
        ctx.log(u"进程未响应，强制结束 PID %s" % proc["pid"])
        code, output = run(["kill", "-9", str(proc["pid"])], timeout=10)
        if code:
            return failed(u"无法结束游戏进程，请检查运行账号及权限", output)
        time.sleep(1)
    if session_exists(name, shard):
        code, output = quit_session(name, shard)
        if code:
            return failed(u"无法关闭 screen 会话", output)
    invalidate_sessions()
    stopped = not is_running(name, shard) and not session_exists(name, shard)
    ctx.log(u"%s 已%s" % (session, u"关闭" if stopped else u"关闭失败"))
    return {"shard": shard, "stopped": stopped, "wasRunning": True,
            "message": u"%s：%s" % (session, u"已关闭" if stopped else u"游戏或控制会话仍在运行，请检查日志")}


def require_stopped(results):
    for result in results:
        if result.get("stopped") is not True:
            raise AgentError(result.get("message") or u"世界未能关闭，操作已中止", code="stop_failed")


def stop_for_storage(name, ctx, shards=None, save=True):
    for shard in reversed(shards if shards is not None else SHARDS):
        if is_running(name, shard) or session_exists(name, shard):
            require_stopped([stop_shard(name, shard, ctx, save=save)])


def start_shard(name, shard, ctx, wait=90):
    session = session_name(name, shard)
    ensure_shard_dirs(name, shard)
    prepare_world_settings(name, shard, ctx)
    path = log_path(name, shard)
    offset = file_offset(path)
    cwd, binary = server_binary()
    if not os.path.isdir(cwd):
        raise AgentError(u"未找到服务端程序，请先在“环境安装”中安装游戏", code="no_game")
    ctx.step(u"启动 %s" % session)
    command = "cd %s && screen -dmS %s %s -conf_dir %s -shard %s" % (
        shlex.quote(cwd), shlex.quote(session), binary,
        shlex.quote(PREFIX + name), shard)
    code, output = run(command, timeout=30)
    invalidate_sessions()
    if code != 0 and output:
        ctx.log(output)
    deadline = time.time() + wait
    state, message = "pending", u"启动中"
    seen = set()
    while time.time() < deadline:
        time.sleep(2)
        text, offset = read_from(path, offset)
        for line in text.splitlines():
            if line.strip() and line not in seen:
                seen.add(line)
                if len(seen) < 400:
                    ctx.log(line)
        detected = detect_startup(text.splitlines() if text else [])
        if detected[0] == "fail":
            state, message = detected
            break
        if not is_running(name, shard):
            state, message = "fail", u"进程已退出"
            break
        state, message = detected
        if state in ("ok", "fail"):
            break
    if state == "pending":
        state, message = ("ok", u"进程运行中，等待世界注册") if is_running(name, shard) else ("fail", u"启动超时")
    ctx.log(u"%s：%s" % (session, message))
    return {"shard": shard, "state": state, "message": message}


def ensure_shard_dirs(name, shard):
    base = shard_dir(name, shard)
    if not os.path.isdir(base):
        os.makedirs(base)
    ini_path = os.path.join(base, "server.ini")
    if not os.path.exists(ini_path):
        write_shard_ini(name, shard)
    world_path = os.path.join(base, "worldgenoverride.lua")
    if not os.path.exists(world_path) and not os.path.exists(os.path.join(base, "leveldataoverride.lua")) and not has_world_save(base):
        write_atomic(world_path, FOREST_OVERRIDE_TEMPLATE if shard == "Master" else CAVES_OVERRIDE_TEMPLATE)
    for filename, content in (("modoverrides.lua", "return {  }"),):
        target = os.path.join(base, filename)
        if not os.path.exists(target):
            write_atomic(target, content)


# --------------------------------------------------------------------------
# 操作实现：系统与环境
# --------------------------------------------------------------------------
def op_panel_info(params, ctx):
    return {"agentVersion": AGENT_VERSION, "python": sys.version.split()[0],
            "prefix": PREFIX, "shards": list(SHARDS),
            "paths": {"klei": klei_dir(), "dst": dst_root(), "panel": panel_dir(),
                      "backups": backups_dir(), "steamcmd": steamcmd_dir()}}


CPU_USAGE_LOCK = threading.Lock()
CPU_USAGE_CACHE = {"at": None, "ticks": None, "result": None}


def parse_cpu_stat(text):
    """前八列包含 user/nice/system/idle/iowait/irq/softirq/steal，不重复加 guest。"""
    result = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or not re.match(r"^cpu(?:\d+)?$", parts[0]) or len(parts) < 5:
            continue
        try:
            values = [int(value) for value in parts[1:9]]
        except ValueError:
            continue
        if any(value < 0 for value in values):
            continue
        result[parts[0]] = tuple(values + [0] * (8 - len(values)))
    return result


def cpu_usage_percent(before, after):
    if before is None or after is None:
        return None
    deltas = [current - previous for previous, current in zip(before, after)]
    # 内核说明 iowait 计数可能下降；其余计数倒退视作重置，等待下一次有效采样。
    if any(value < 0 for index, value in enumerate(deltas) if index != 4):
        return None
    deltas[4] = max(0, deltas[4])
    total = sum(deltas)
    if total <= 0:
        return None
    busy = total - deltas[3] - deltas[4]
    return round(max(0.0, min(100.0, busy * 100.0 / total)), 1)


def cpu_usage_result(before, after, seconds):
    usage = cpu_usage_percent(before.get("cpu"), after.get("cpu"))
    ids = sorted((key for key in after if key != "cpu"), key=lambda key: int(key[3:]))
    cores = [{"id": int(key[3:]), "label": "CPU " + key[3:],
              "usage": cpu_usage_percent(before.get(key), after[key])} for key in ids]
    return {"available": usage is not None and bool(cores), "usage": usage, "cores": cores,
            "sampleSeconds": round(max(0, seconds), 3), "sampledAt": time.time(),
            "reason": u"" if usage is not None and cores else u"暂时无法读取 CPU 占用，等待下一次采样"}


def op_system_cpu(params, ctx):
    """常规请求只读一次 /proc/stat；首次或长时间未访问时短采样，避免显示开机累计均值。"""
    with CPU_USAGE_LOCK:
        now = time.monotonic()
        previous_at = CPU_USAGE_CACHE["at"]
        elapsed = now - previous_at if previous_at is not None else 0
        if CPU_USAGE_CACHE["result"] is not None and 0 <= elapsed < 0.75:
            return CPU_USAGE_CACHE["result"]
        current = parse_cpu_stat(read_text("/proc/stat"))
        previous = CPU_USAGE_CACHE["ticks"] or {}
        if current and (not previous or elapsed <= 0 or elapsed > 10):
            previous = current
            started = now
            time.sleep(0.25)
            current = parse_cpu_stat(read_text("/proc/stat"))
            now = time.monotonic()
            elapsed = now - started
        result = cpu_usage_result(previous, current, elapsed)
        CPU_USAGE_CACHE.update({"at": now, "ticks": current, "result": result})
        return result


def op_system_info(params, ctx):
    mem = {"total": 0, "free": 0}
    for line in read_text("/proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            mem["total"] = int(re.findall(r"\d+", line)[0]) * 1024
        elif line.startswith("MemAvailable:"):
            mem["free"] = int(re.findall(r"\d+", line)[0]) * 1024
    disk = {"total": 0, "free": 0}
    try:
        usage = os.statvfs(home_dir())
        disk["total"] = usage.f_blocks * usage.f_frsize
        disk["free"] = usage.f_bavail * usage.f_frsize
    except (OSError, AttributeError):
        pass
    cpu_model = ""
    cores = 0
    for line in read_text("/proc/cpuinfo").splitlines():
        if line.startswith("model name") and not cpu_model:
            cpu_model = line.split(":", 1)[1].strip()
        if line.startswith("processor"):
            cores += 1
    version_file = os.path.join(dst_root(), "version.txt")
    distribution = os_release_info()
    return {
        "user": os.environ.get("USER") or (os.environ.get("LOGNAME") or ""),
        "home": home_dir(),
        "host": os.environ.get("HOSTNAME") or platform.node(),
        "os": distribution["name"] or platform.platform(),
        "distribution": distribution,
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpuModel": cpu_model,
        "cpuCores": cores or (os.cpu_count() or 0),
        "mem": mem,
        "disk": disk,
        "uptime": int(float(read_text("/proc/uptime").split()[0])) if read_text("/proc/uptime") else 0,
        "time": ts(),
        "tools": {
            "screen": bool(which("screen")),
            "curl": bool(which("curl")),
            "wget": bool(which("wget")),
            "tar": bool(which("tar")),
            "crontab": bool(which("crontab")),
            "packageManager": package_manager(),
            "root": hasattr(os, "geteuid") and os.geteuid() == 0,
            "sudo": bool(sudo_prefix()),
        },
        "steamcmd": os.path.exists(steamcmd_binary()),
        "gameInstalled": os.path.isdir(dst_root()) and bool(glob.glob(os.path.join(dst_root(), "bin*", "dontstarve_dedicated_server*"))),
        "gameVersion": read_text(version_file).strip(),
        "clusters": len(cluster_names()),
    }


def environment_binary(path):
    if not os.path.isfile(path) or not os.access(path, os.X_OK):
        return {"ok": False, "missing": [], "detail": u"程序不存在或没有执行权限"}
    if not which("ldd"):
        return {"ok": False, "missing": [], "detail": u"缺少 ldd，无法验证运行库"}
    code, output = run(["ldd", path], timeout=15)
    missing = re.findall(r"^\s*(\S+)\s*=>\s*not found", output, re.M)
    ok = not missing and (code == 0 or "statically linked" in output)
    return {"ok": ok, "missing": missing, "detail": (u"运行库完整" if ok else u"缺少：%s" % ", ".join(missing) if missing else u"无法加载程序：%s" % output[-300:])}


def environment_network():
    targets = [("network.cdn", u"SteamCMD 下载网络", STEAMCMD_URL),
               ("network.steam", u"Steam API 网络", "https://api.steampowered.com/ISteamWebAPIUtil/GetServerInfo/v1/"),
               ("network.klei", u"Klei HTTPS 网络", "https://login.kleientertainment.com/")]
    results = [None] * len(targets)
    def probe(index):
        key, label, url = targets[index]
        try:
            request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "DST-Panel/" + AGENT_VERSION})
            with urllib.request.urlopen(request, timeout=6) as response:
                code = response.getcode()
            ok, detail = True, u"HTTPS 可达（HTTP %d）" % code
        except urllib.error.HTTPError as exc:
            ok = key == "network.klei" and exc.code in (403, 404, 405)
            detail = u"HTTPS 可达（HTTP %d）；未验证游戏登录" % exc.code if ok else u"返回 HTTP %d，请检查线路或访问限制" % exc.code
        except Exception as exc:
            ok, detail = False, u"探测失败：%s；实际 SteamCMD 下载／登录结果另行验证" % str(exc)[:180]
        results[index] = {"id": key, "label": label, "ok": ok, "detail": detail, "fixable": False, "required": False, "group": "network"}
    threads = [threading.Thread(target=probe, args=(index,), daemon=True) for index in range(len(targets))]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 8
    for thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
    return [result or {"id": targets[index][0], "label": targets[index][1], "ok": False, "detail": u"网络探测超时，请检查 DNS 与出口线路", "fixable": False, "required": False, "group": "network"} for index, result in enumerate(results)]


def environment_game_binary():
    bits = load_settings().get("bits", 64)
    return os.path.join(dst_root(), "bin" if bits == 32 else "bin64",
                        "dontstarve_dedicated_server_nullrenderer" if bits == 32 else "dontstarve_dedicated_server_nullrenderer_x64")


def environment_download_active():
    try:
        ids = os.listdir("/proc")
    except OSError:
        return False
    for pid in ids:
        if not pid.isdigit():
            continue
        executable = read_text("/proc/%s/cmdline" % pid).split("\0", 1)[0]
        if os.path.basename(executable) in ("steamcmd", "steamcmd.sh"):
            return True
    return False


def op_env_check(params, ctx):
    info = op_system_info(params, ctx)
    runtime32 = environment_32bit_runtime()
    compatibility = environment_compatibility(info.get("distribution", {}), runtime32)
    checks = []

    def add(key, label, ok, detail, fixable=False, group="system", required=True):
        checks.append({"id": key, "label": label, "ok": bool(ok), "detail": detail, "fixable": fixable, "group": group, "required": required})

    add("arch", u"系统架构", info["arch"] == "x86_64", info["os"])
    add("os.compatibility", u"系统部署兼容性", compatibility["ok"], compatibility["detail"])
    add("cpu", u"处理器", info["cpuCores"] >= 1, u"%d 个逻辑核心 · %s" % (info["cpuCores"], info["cpuModel"]))
    add("screen", u"screen 会话工具", info["tools"]["screen"], u"未安装" if not info["tools"]["screen"] else u"已安装", True, "packages")
    add("downloader", u"下载工具 curl/wget", info["tools"]["curl"] or info["tools"]["wget"],
        u"未安装" if not (info["tools"]["curl"] or info["tools"]["wget"]) else u"已安装", True, "packages")
    add("tar", u"tar 解压工具", info["tools"]["tar"], u"未安装" if not info["tools"]["tar"] else u"已安装", True, "packages")
    lua = which("lua5.1") or which("lua")
    add("lua", u"模组配置 Lua 解析器", bool(lua), lua or u"未安装", True, "packages")
    add("loader32", u"SteamCMD 32 位运行环境", runtime32["loader"], u"已安装 32 位加载器" if runtime32["loader"] else u"缺少 32 位加载器及运行库", not compatibility["noMultilib"], "packages")
    add("libstdcpp32", u"SteamCMD 32 位 C++ 运行库", runtime32["libstdcpp"], u"已安装" if runtime32["libstdcpp"] else u"缺少 32 位 libstdc++", not compatibility["noMultilib"], "packages")
    steam = environment_binary(os.path.join(steamcmd_dir(), "linux32", "steamcmd")) if info["steamcmd"] else {"ok": False, "missing": [], "detail": u"未安装到 ~/steamcmd"}
    add("steamcmd", u"SteamCMD 程序", info["steamcmd"] and steam["ok"], steam["detail"], True, "steamcmd")
    game = environment_binary(environment_game_binary())
    add("game", u"饥荒服务端及动态库", game["ok"], game["detail"], True, "game")
    add("game.version", u"服务端版本文件", bool(info["gameVersion"]), info["gameVersion"] or u"未下载完成或版本文件缺失", True, "game")
    libraries_missing = bool(steam["missing"] or game["missing"])
    add("libraries", u"程序运行库", not libraries_missing, u"缺少：%s" % ", ".join(sorted(set(steam["missing"] + game["missing"]))) if libraries_missing else u"现有程序未发现缺失动态库；下载完成后再次验证", True, "packages")
    minimum_disk = (8 if not info["gameInstalled"] or not info["gameVersion"] else 3) * 1024 ** 3
    add("disk", u"磁盘空间", info["disk"]["free"] >= minimum_disk,
        u"可用 %s；本次至少需要 %s" % (human_size(info["disk"]["free"]), human_size(minimum_disk)), False)
    add("mem", u"内存", info["mem"]["total"] >= 1024 ** 3,
        u"总计 %s / 可用 %s" % (human_size(info["mem"]["total"]), human_size(info["mem"]["free"])), False)
    add("home", u"安装目录可写", os.access(home_dir(), os.W_OK), home_dir())
    active_download = environment_download_active()
    add("download.active", u"安装／更新任务", not active_download, u"SteamCMD 正在运行，等待当前下载结束后再检测或部署" if active_download else u"没有正在运行的 SteamCMD", False, "activity")
    privileged = info["tools"]["root"] or info["tools"]["sudo"]
    add("privilege", u"系统依赖安装权限", privileged,
        u"root" if info["tools"]["root"] else (u"可用免密 sudo" if info["tools"]["sudo"] else u"可选择本次 sudo 密码或 root 密码安装，不改变登录策略"), False, "permission", False)
    add("cron", u"定时任务 crontab", info["tools"]["crontab"],
        u"未安装" if not info["tools"]["crontab"] else u"已安装", True, "packages")
    if params.get("network"):
        checks.extend(environment_network())
    ready = all(item["ok"] for item in checks if item["required"])
    missing = [item for item in checks if item["required"] and not item["ok"]]
    need_packages = any(item["group"] == "packages" for item in missing)
    blockers = [item["detail"] for item in missing if not item["fixable"] and not (
        not compatibility["ok"] and item["id"] in ("loader32", "libstdcpp32"))]
    if need_packages and info["tools"]["packageManager"] not in PACKAGE_SETS:
        blockers.append(u"不支持此系统的包管理器；请使用 Debian／Ubuntu 或受支持的 Linux 发行版")
    return {"ready": ready, "checks": checks, "system": info,
            "deployment": {"canDeploy": not blockers, "blockers": blockers, "needsPackages": need_packages,
                           "needsPrivilege": need_packages and not privileged, "methods": ["auto"] + (["sudo"] if which("sudo") else []) + (["su"] if which("su") else []),
                           "missing": [item["id"] for item in missing]}, "lastDeployment": environment_deployment_status()}


# --------------------------------------------------------------------------
# 资源诊断与显式优化；系统服务仅允许固定的可选硬件功能，调整保留恢复记录。
# --------------------------------------------------------------------------
RESOURCE_SERVICES = {
    "fwupd.service": (u"固件更新服务", u"停止后无法在本次会话自动检查硬件固件更新"),
    "ModemManager.service": (u"移动宽带管理", u"使用蜂窝网卡联网时不要停止"),
    "bluetooth.service": (u"蓝牙服务", u"停止后蓝牙设备断开"),
    "cups.service": (u"打印服务", u"停止后无法打印"),
    "avahi-daemon.service": (u"局域网设备发现", u"停止后局域网 mDNS 发现不可用"),
}
RESOURCE_LOCK = threading.RLock()


def resource_memory():
    values = {}
    for line in read_text("/proc/meminfo").splitlines():
        match = re.match(r"^(\w+):\s*(\d+)\s+kB", line)
        if match:
            values[match.group(1)] = int(match.group(2)) * 1024
    total = values.get("MemTotal", 0)
    cache = max(0, values.get("Cached", 0) + values.get("SReclaimable", 0) - values.get("Shmem", 0))
    available = min(total, values.get("MemAvailable", values.get("MemFree", 0) + values.get("Buffers", 0) + cache))
    return {"total": total, "available": available, "used": total - available,
            "cache": cache, "swapTotal": values.get("SwapTotal", 0),
            "swapUsed": max(0, values.get("SwapTotal", 0) - values.get("SwapFree", 0))}


def resource_stat(text):
    try:
        fields = text[text.rindex(")") + 2:].split()
        return {"ticks": int(fields[11]) + int(fields[12]), "start": int(fields[19]), "nice": int(fields[16])}
    except (ValueError, IndexError):
        return None


def resource_process(pid):
    base = os.path.join("/proc", str(pid))
    timing = resource_stat(read_text(os.path.join(base, "stat")))
    if timing is None:
        return None
    status = read_text(os.path.join(base, "status"))
    def amount(key):
        match = re.search(r"^" + key + r":\s*(\d+)", status, re.M)
        return int(match.group(1)) * 1024 if match else 0
    try:
        executable = os.readlink(os.path.join(base, "exe"))
    except OSError:
        executable = ""
    if executable.endswith(" (deleted)"):
        executable = executable[:-10]
    allowed = [os.path.realpath(os.path.join(dst_root(), folder, binary)) for folder, binary in (
        ("bin", "dontstarve_dedicated_server_nullrenderer"), ("bin64", "dontstarve_dedicated_server_nullrenderer_x64"))]
    return dict(timing, pid=int(pid), name=read_text(os.path.join(base, "comm")).strip()[:80],
                memory=amount("VmRSS"), swap=amount("VmSwap"), game=executable in allowed, _exe=executable)


def resource_processes():
    try:
        ids = sorted(int(pid) for pid in os.listdir("/proc") if pid.isdigit())[:4096]
    except OSError:
        return {}
    return {pid: info for pid in ids for info in [resource_process(pid)] if info}


def resource_services():
    if not which("systemctl"):
        return []
    _code, output = run(["systemctl", "show", "--no-pager", "--property=Id,LoadState,ActiveState,MemoryCurrent"] + sorted(RESOURCE_SERVICES), timeout=8)
    result = []
    for block in output.split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        unit = values.get("Id")
        if unit not in RESOURCE_SERVICES or values.get("LoadState") != "loaded":
            continue
        label, impact = RESOURCE_SERVICES[unit]
        memory = values.get("MemoryCurrent", "")
        result.append({"id": unit, "label": label, "impact": impact, "active": values.get("ActiveState") == "active",
                       "memory": int(memory) if memory.isdigit() else None})
    return result


def resource_state():
    path = os.path.join(panel_dir(), "resource-optimization.json")
    try:
        data = json.loads(read_text(path) or "{}")
        if not isinstance(data, dict) or not isinstance(data.get("services", []), list) or not isinstance(data.get("priorities", []), list):
            raise ValueError()
        if any(not isinstance(unit, str) for unit in data.get("services", [])) or any(not isinstance(item, dict) for item in data.get("priorities", [])):
            raise ValueError()
    except ValueError:
        raise AgentError(u"优化恢复记录损坏，请保留文件后检查", code="parse")
    boot = read_text("/proc/sys/kernel/random/boot_id").strip()
    if data.get("bootId") != boot:
        data = {}
    return {"bootId": boot, "services": data.get("services", []), "priorities": data.get("priorities", [])}


def save_resource_state(data):
    write_atomic(os.path.join(panel_dir(), "resource-optimization.json"), json.dumps(data, ensure_ascii=False, indent=2))


def resource_pause_rooms():
    result = []
    for name in cluster_names():
        ini = Ini.parse(read_text(os.path.join(cluster_dir(name), "cluster.ini")))
        result.append({"name": name, "enabled": ini.get("GAMEPLAY", "pause_when_empty", "false").lower() == "true"})
    return result


def op_system_resources(params, ctx):
    before = resource_processes()
    cpu_before = parse_cpu_stat(read_text("/proc/stat"))
    started = time.monotonic()
    time.sleep(0.3)
    after = resource_processes()
    cpu_after = parse_cpu_stat(read_text("/proc/stat"))
    elapsed = max(0.001, time.monotonic() - started)
    hz = os.sysconf("SC_CLK_TCK")
    processes = []
    for pid, item in after.items():
        old = before.get(pid)
        item["cpu"] = round(max(0, item["ticks"] - old["ticks"]) * 100.0 / hz / elapsed, 1) if old and old["start"] == item["start"] else None
        processes.append({key: value for key, value in item.items() if key not in ("_exe", "ticks", "start")})
    processes.sort(key=lambda item: item["memory"], reverse=True)
    state = resource_state()
    journal = {"available": bool(which("journalctl")), "usage": ""}
    if journal["available"]:
        code, output = run(["journalctl", "--disk-usage", "--no-pager"], timeout=8, env={"LC_ALL": "C"})
        journal["usage"] = output.strip()[:300] if code == 0 else u"无法读取系统日志占用"
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    top = {item["pid"]: item for item in processes[:20]}
    top.update({item["pid"]: item for item in sorted(processes, key=lambda item: item["cpu"] or 0, reverse=True)[:10]})
    return {"memory": resource_memory(), "disk": cleanup_disk_usage(),
            "cpu": cpu_usage_result(cpu_before, cpu_after, elapsed), "processes": list(top.values()),
            "gameMemory": sum(item["memory"] for item in processes if item["game"]),
            "gameProcesses": sum(bool(item["game"]) for item in processes), "processCount": len(processes),
            "services": resource_services(), "rooms": resource_pause_rooms(), "journal": journal,
            "root": root, "cacheRelease": root and os.access("/proc/sys/vm/drop_caches", os.W_OK),
            "canRestore": bool(state["services"] or state["priorities"]), "sampledAt": time.time()}


def resource_drop_caches(ctx):
    code, output = ctx.run(["sync"], timeout=60)
    if code:
        raise AgentError(u"同步磁盘失败：%s" % output[-300:], code="sync")
    with open("/proc/sys/vm/drop_caches", "w") as handle:
        handle.write("3\n")


def resource_prioritize(state):
    count = 0
    for pid, process in resource_processes().items():
        if not process["game"]:
            continue
        try:
            tids = os.listdir(os.path.join("/proc", str(pid), "task"))
        except OSError:
            continue
        for tid in tids:
            if not tid.isdigit():
                continue
            timing = resource_stat(read_text(os.path.join("/proc", str(pid), "task", tid, "stat")))
            current = resource_process(pid)
            if not timing or not current or not current["game"] or current["start"] != process["start"]:
                continue
            old = os.getpriority(os.PRIO_PROCESS, int(tid))
            if old <= -5:
                continue
            if not any(item.get("tid") == int(tid) and item.get("start") == timing["start"] for item in state["priorities"]):
                state["priorities"].append({"pid": pid, "tid": int(tid), "start": timing["start"], "processStart": process["start"], "nice": old})
                save_resource_state(state)
            os.setpriority(os.PRIO_PROCESS, int(tid), -5)
            count += 1
    return count


def op_system_optimize(params, ctx):
    actions = params.get("actions")
    services = params.get("services", [])
    days = params.get("days", 7)
    if not isinstance(actions, list) or not actions or any(action not in ("pauseEmpty", "journal", "services", "gamePriority", "memory") for action in actions):
        raise AgentError(u"请选择有效的优化项目", code="bad_params")
    if not isinstance(services, list) or any(not isinstance(unit, str) or unit not in RESOURCE_SERVICES for unit in services) or ("services" in actions and not services):
        raise AgentError(u"请选择列表内的可选后台服务", code="bad_params")
    if type(days) is not int or days not in (1, 7, 14, 30, 90):
        raise AgentError(u"请选择有效的日志保留天数", code="bad_params")
    if params.get("confirm") != u"优化服务器资源":
        raise AgentError(u"请确认优化项目及影响", code="confirmation")
    if set(actions) - {"pauseEmpty"} and (not hasattr(os, "geteuid") or os.geteuid() != 0):
        raise AgentError(u"系统资源优化需要 root 连接；无人暂停可单独设置", code="permission")
    with disk_activity_lock(blocking=False), RESOURCE_LOCK:
        state = resource_state()
        before = {"memory": resource_memory(), "disk": cleanup_disk_usage()}
        results = []
        for action in dict.fromkeys(actions):
            if ctx.cancelled:
                results.append({"id": action, "ok": False, "message": u"已取消，跳过未执行项目"})
                continue
            try:
                if action == "pauseEmpty":
                    count = 0
                    with CONFIG_WRITE_LOCK:
                        for room in resource_pause_rooms():
                            if room["enabled"]:
                                continue
                            path = os.path.join(cluster_dir(room["name"]), "cluster.ini")
                            ini = Ini.parse(read_text(path))
                            ini.set("GAMEPLAY", "pause_when_empty", "true")
                            write_atomic(path, ini.dump())
                            count += 1
                    message = u"已为 %d 个房间开启无人暂停；运行中的房间需自行重启后生效" % count
                elif action == "journal":
                    if not which("journalctl"):
                        raise AgentError(u"系统未安装 journalctl", code="unsupported")
                    code, output = ctx.run(["journalctl", "--no-pager", "--vacuum-time=%dd" % days], timeout=120)
                    if code:
                        raise AgentError(output[-500:], code="journal")
                    message = u"已清理超过 %d 天的 systemd 归档日志，保留正在使用的日志" % days
                elif action == "services":
                    if not which("systemctl"):
                        raise AgentError(u"系统未安装 systemctl", code="unsupported")
                    active = {item["id"] for item in resource_services() if item["active"]}
                    for unit in dict.fromkeys(services):
                        if unit not in active:
                            continue
                        if unit not in state["services"]:
                            state["services"].append(unit)
                            save_resource_state(state)
                        code, output = ctx.run(["systemctl", "stop", unit], timeout=60)
                        if code:
                            raise AgentError(u"%s：%s" % (unit, output[-300:]), code="service")
                    message = u"已临时停止所选可选服务，可用恢复按钮重新启动；未禁用开机启动"
                elif action == "gamePriority":
                    count = resource_prioritize(state)
                    message = u"已调整 %d 个 DST 线程为 nice -5；仅提高 CPU 竞争优先级，不减少游戏计算量，房间重启后需重新应用" % count
                else:
                    resource_drop_caches(ctx)
                    message = u"已临时释放文件与目录缓存；游戏进程内存不变，后续读盘可能增加"
                results.append({"id": action, "ok": True, "message": message})
                ctx.log(message)
            except (OSError, AgentError) as exc:
                results.append({"id": action, "ok": False, "message": str(exc)})
                ctx.log(u"%s 未完成：%s" % (action, exc))
        return {"results": results, "before": before,
                "after": {"memory": resource_memory(), "disk": cleanup_disk_usage()},
                "canRestore": bool(state["services"] or state["priorities"])}


def op_system_optimizationRestore(params, ctx):
    if params.get("confirm") != u"恢复服务与优先级":
        raise AgentError(u"请确认恢复服务与 CPU 优先级", code="confirmation")
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise AgentError(u"恢复操作需要 root 连接", code="permission")
    with disk_activity_lock(blocking=False), RESOURCE_LOCK:
        state = resource_state()
        errors = []
        restored = 0
        for item in list(state["priorities"]):
            try:
                pid, tid = int(item["pid"]), int(item["tid"])
                nice = int(item["nice"])
                if pid < 1 or tid < 1 or not -20 <= nice <= 19:
                    raise ValueError()
                process = resource_process(pid)
                timing = resource_stat(read_text(os.path.join("/proc", str(pid), "task", str(tid), "stat")))
                if process and process["game"] and process["start"] == item["processStart"] and timing and timing["start"] == item["start"] and os.getpriority(os.PRIO_PROCESS, tid) == -5:
                    os.setpriority(os.PRIO_PROCESS, tid, nice)
                    restored += 1
                state["priorities"].remove(item)
            except (ValueError, KeyError, TypeError):
                errors.append(u"跳过无效的优先级恢复记录")
                state["priorities"].remove(item)
            except OSError as exc:
                errors.append(str(exc))
        for unit in list(state["services"]):
            if not isinstance(unit, str) or unit not in RESOURCE_SERVICES:
                errors.append(u"跳过不在可选列表中的服务记录")
                state["services"].remove(unit)
                continue
            code, output = ctx.run(["systemctl", "start", unit], timeout=60)
            if code:
                errors.append(u"%s：%s" % (unit, output[-300:]))
            else:
                restored += 1
                state["services"].remove(unit)
        save_resource_state(state)
        return {"restored": restored, "errors": errors, "canRestore": bool(state["services"] or state["priorities"])}


# 磁盘清理：只扫描明确的日志、转储与可重新下载的缓存，执行使用短期预览凭证。
DISK_PLANS = {}
DISK_PLAN_LOCK = threading.RLock()
DISK_PLAN_TTL = 900
DISK_GROUPS = [("logs", u"历史日志"), ("dumps", u"崩溃转储"), ("downloads", u"下载与更新缓存"),
               ("systemPackages", u"系统软件包缓存"), ("systemLogs", u"系统轮转日志"), ("systemTemp", u"系统过期临时文件")]
DISK_LOG_RE = re.compile(r"^server(?:_chat)?_log_[0-9][0-9_.-]*\.txt$")


def cleanup_disk_usage():
    usage = os.statvfs(home_dir())
    return {"total": usage.f_blocks * usage.f_frsize, "free": usage.f_bavail * usage.f_frsize}


def cleanup_process_state():
    result = {"open": set(), "downloadsBusy": False, "systemBusy": False, "unknown": False}
    if not os.path.isdir("/proc"):
        result["unknown"] = True
        return result
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        base = os.path.join("/proc", pid)
        args = read_text(os.path.join(base, "cmdline")).split("\x00")
        executable = os.path.basename(args[0]) if args else ""
        if {os.path.basename(arg) for arg in args[:3]}.intersection(("apt", "apt-get", "dpkg", "dnf", "dnf-3", "dnf5", "yum", "rpm", "packagekitd")):
            result["systemBusy"] = True
        if executable in ("steam", "steamcmd", "steamcmd.sh") or executable.startswith("dontstarve_dedicated_server") or "-only_update_server_mods" in args:
            result["downloadsBusy"] = True
        try:
            folder = os.path.join(base, "fd")
            for fd in os.listdir(folder):
                try:
                    info = os.stat(os.path.join(folder, fd))
                    result["open"].add((info.st_dev, info.st_ino))
                except OSError:
                    pass
        except PermissionError:
            try:
                if os.stat(base).st_uid == os.geteuid():
                    result["unknown"] = True
            except OSError:
                pass
        except OSError:
            pass  # 进程可能已经结束。
    return result


def cleanup_local_path(path, boundary=None):
    """拒绝扫描根边界之外的路径及任意一层符号链接。"""
    home = os.path.abspath(boundary or home_dir())
    relative = os.path.relpath(os.path.abspath(path), home)
    if relative == ".." or relative.startswith(".." + os.sep):
        return False
    current = home
    for part in [""] + ([] if relative == "." else relative.split(os.sep)):
        current = os.path.join(current, part) if part else current
        try:
            if stat.S_ISLNK(os.lstat(current).st_mode):
                return False
        except OSError:
            return False
    return True


def cleanup_signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def cleanup_dump_file(path):
    try:
        with open(path, "rb") as handle:
            header = handle.read(20)
        if header[:4] == b"MDMP":
            return True
        if header[:4] == b"\x7fELF" and len(header) >= 18:
            return int.from_bytes(header[16:18], "little" if header[5] == 1 else "big") == 4
    except OSError:
        pass
    return False


def cleanup_roots():
    roots = []
    game = dst_root()
    for name in cluster_names():
        if not valid_name(name):
            continue
        for shard in SHARDS:
            base = shard_dir(name, shard)
            for kind in ("server_log", "server_chat_log"):
                roots.append((os.path.join(base, "backup", kind), "logs", False, name))
            roots.append((base, "dumps", False, None))
    for folder in (game, os.path.join(game, "bin"), os.path.join(game, "bin64")):
        roots.append((folder, "dumps", False, None))
        roots.append((os.path.join(folder, "dumps"), "dumps", False, None))
    for steam in (os.path.join(home_dir(), "Steam"), steamcmd_dir(), game):
        for kind in ("downloading", "temp"):
            roots.append((os.path.join(steam, "steamapps", kind, DST_APP_ID), "downloads", True, None))
        for kind in ("downloads", "temp"):
            roots.append((os.path.join(steam, "steamapps", "workshop", kind, "322330"), "downloads", True, None))
    for shard in SHARDS:
        for kind in ("downloads", "temp"):
            roots.append((os.path.join(game, "ugc_mods", "Cluster_1", shard, kind), "downloads", True, None))
            roots.append((os.path.join(game, "ugc_mods", "Cluster_1", shard, "steamapps", "workshop", kind, "322330"), "downloads", True, None))
    roots.append((os.path.join(steamcmd_dir(), "package"), "packages", False, None))
    if os.path.isfile(steamcmd_binary()):
        roots.append((steamcmd_dir(), "installer", False, None))
    return roots


def cleanup_system_roots():
    return [("/var/cache/apt/archives", "systemPackages", False, None),
            ("/var/cache/dnf", "systemPackages", True, None),
            ("/var/cache/yum", "systemPackages", True, None),
            ("/var/log", "systemLogs", False, None),
            ("/var/log/apt", "systemLogs", False, None),
            ("/var/log/nginx", "systemLogs", False, None),
            ("/var/log/apache2", "systemLogs", False, None),
            ("/var/tmp", "systemTemp", False, None)]


def op_disk_scan(params, ctx):
    scope = params.get("scope", "game")
    if scope not in ("game", "system"):
        raise AgentError(u"请选择游戏文件或系统缓存清理范围", code="bad_params")
    days = params.get("days", 7)
    if type(days) is not int or days not in (1, 7, 14, 30, 90):
        raise AgentError(u"请选择有效的保留天数", code="bad_params")
    now = time.time()
    cutoff = now - days * 86400
    process = cleanup_process_state()
    files, seen, warnings = [], set(), []
    skipped = {"recent": 0, "inUse": 0, "links": 0, "busy": 0}
    scanned = 0
    deadline = time.monotonic() + 20
    limited = False
    boundary = "/" if scope == "system" else os.path.abspath(home_dir())
    roots = cleanup_system_roots() if scope == "system" else cleanup_roots()
    for root, kind, recursive, cluster in roots:
        if not cleanup_local_path(root, boundary) or not os.path.isdir(root):
            continue
        folders = [root]
        while folders and not limited:
            folder = folders.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        scanned += 1
                        if scanned > 30000 or time.monotonic() > deadline:
                            limited = True
                            break
                        if entry.is_dir(follow_symlinks=False):
                            if recursive and not entry.is_symlink():
                                folders.append(entry.path)
                            continue
                        filename = entry.name
                        if kind == "logs" and not DISK_LOG_RE.match(filename):
                            continue
                        if kind == "dumps" and not (re.match(r"^core(?:\.[A-Za-z0-9_-]+)*$", filename) or filename.endswith(".dmp")):
                            continue
                        if kind == "packages" and not re.match(r"^steamcmd_[A-Za-z0-9_-]+\.zip\.vz(?:\.[a-f0-9]{40}_\d+)?$", filename):
                            continue
                        if kind == "installer" and filename != "steamcmd_linux.tar.gz":
                            continue
                        if kind == "systemPackages" and not filename.endswith((".deb", ".rpm")):
                            continue
                        if kind == "systemLogs" and not re.fullmatch(r"(?:[A-Za-z0-9_.-]+\.log|syslog|messages|secure|maillog|cron)(?:\.\d+|-\d{8})(?:\.(?:gz|xz|bz2|zst))?", filename):
                            continue
                        if kind == "systemTemp" and (not filename.endswith((".tmp", ".temp", ".part"))
                                or re.search(r"dst|dontstarve|steam|\.(?:sh|py|lua|js|pl|rb)\.", filename, re.I)):
                            continue
                        group = "downloads" if kind in ("packages", "installer") else kind
                        path = entry.path
                        if path in seen:
                            continue
                        seen.add(path)
                        info = entry.stat(follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not cleanup_local_path(path, boundary):
                            skipped["links"] += 1
                            continue
                        if info.st_mtime >= cutoff or (group == "systemTemp" and info.st_atime >= cutoff):
                            skipped["recent"] += 1
                            continue
                        if process["unknown"] or (info.st_dev, info.st_ino) in process["open"]:
                            skipped["inUse"] += 1
                            continue
                        if group == "downloads" and process["downloadsBusy"]:
                            skipped["busy"] += 1
                            continue
                        if group == "systemPackages" and process.get("systemBusy"):
                            skipped["busy"] += 1
                            continue
                        if group == "dumps" and not cleanup_dump_file(path):
                            continue
                        relative = os.path.relpath(path, boundary)
                        files.append({"path": ("/" if scope == "system" else "~/") + relative, "group": group, "bytes": getattr(info, "st_blocks", 0) * 512,
                                      "size": info.st_size, "modifiedAt": info.st_mtime,
                                      "_base": boundary, "_relative": relative, "_signature": cleanup_signature(info), "_cluster": cluster})
            except OSError:
                if u"部分目录无法读取，已跳过" not in warnings:
                    warnings.append(u"部分目录无法读取，已跳过")
        if limited:
            break
    if limited:
        warnings.append(u"达到本次扫描上限，清理后可重新扫描剩余文件")
    if process["unknown"]:
        warnings.append(u"无法完整检查文件占用，本次已暂停清理候选文件")
    if process["downloadsBusy"]:
        warnings.append(u"房间运行或下载更新正在进行，下载与更新缓存已跳过")
    if scope == "system" and process.get("systemBusy"):
        warnings.append(u"系统软件包管理器正在运行，软件包缓存已跳过")
    files.sort(key=lambda item: item["bytes"], reverse=True)
    token = uuid.uuid4().hex
    plan = {"home": os.path.abspath(home_dir()), "created": time.monotonic(), "files": files, "days": days}
    with DISK_PLAN_LOCK:
        for key, old in list(DISK_PLANS.items()):
            if time.monotonic() - old["created"] > DISK_PLAN_TTL:
                del DISK_PLANS[key]
        while len(DISK_PLANS) >= 8:
            del DISK_PLANS[min(DISK_PLANS, key=lambda key: DISK_PLANS[key]["created"])]
        DISK_PLANS[token] = plan
    active_groups = DISK_GROUPS[3:] if scope == "system" else DISK_GROUPS[:3]
    groups = [{"id": key, "label": label, "count": sum(item["group"] == key for item in files),
               "bytes": sum(item["bytes"] for item in files if item["group"] == key)} for key, label in active_groups]
    preview = []
    for group, _label in DISK_GROUPS:
        preview.extend([item for item in files if item["group"] == group][:80])
    return {"token": token, "days": days, "expiresIn": DISK_PLAN_TTL, "groups": groups,
            "files": [{key: value for key, value in item.items() if not key.startswith("_")} for item in preview],
            "count": len(files), "bytes": sum(item["bytes"] for item in files), "disk": cleanup_disk_usage(),
            "skipped": skipped, "warnings": warnings, "scannedAt": now}


def cleanup_parent_descriptor(relative, boundary=None):
    parts = relative.split(os.sep)
    if os.path.isabs(relative) or any(part in ("", ".", "..") for part in parts):
        raise OSError("Unsafe cleanup path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(os.path.abspath(boundary or home_dir()), flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, parts[-1]
    except Exception:
        os.close(fd)
        raise


def op_disk_clean(params, ctx):
    if params.get("confirm") != u"释放磁盘空间":
        raise AgentError(u"请先预览并确认清理内容", code="confirmation")
    groups = params.get("groups")
    if not isinstance(groups, list) or not groups or any(not isinstance(key, str) or key not in dict(DISK_GROUPS) for key in groups):
        raise AgentError(u"请选择有效的清理类型", code="bad_params")
    with disk_activity_lock(blocking=False), DISK_PLAN_LOCK:
        plan = DISK_PLANS.pop(str(params.get("token") or ""), None)
        if not plan or plan["home"] != os.path.abspath(home_dir()) or time.monotonic() - plan["created"] > DISK_PLAN_TTL:
            raise AgentError(u"清理预览已过期，请重新扫描", code="stale_plan")
        process = cleanup_process_state()
        if process["unknown"]:
            raise AgentError(u"无法检查文件占用，请恢复进程读取权限后重新扫描", code="busy")
        targets = [item for item in plan["files"] if item["group"] in groups]
        before = cleanup_disk_usage()
        skipped, errors, archived = [], [], set()
        count, released = 0, 0
        for item in targets:
            fd = None
            try:
                fd, filename = cleanup_parent_descriptor(item["_relative"], item.get("_base"))
                current = os.stat(filename, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(current.st_mode) or cleanup_signature(current) != item["_signature"]:
                    skipped.append({"path": item["path"], "reason": u"扫描后文件发生变化"})
                    continue
                if ((current.st_dev, current.st_ino) in process["open"]
                        or (item["group"] == "downloads" and process["downloadsBusy"])
                        or (item["group"] == "systemPackages" and process.get("systemBusy"))
                        or (item["group"] == "systemTemp" and current.st_atime >= time.time() - plan["days"] * 86400)):
                    skipped.append({"path": item["path"], "reason": u"文件正在使用或下载更新正在进行"})
                    continue
                name = item["_cluster"]
                if name and name not in archived:
                    history = op_players_history({"name": name}, ctx)
                    write_atomic(player_history_archive_path(name), json.dumps({"players": history["players"], "savedAt": time.time()}, ensure_ascii=False))
                    archived.add(name)
                if cleanup_signature(os.stat(filename, dir_fd=fd, follow_symlinks=False)) != item["_signature"]:
                    skipped.append({"path": item["path"], "reason": u"整理历史玩家期间文件发生变化"})
                    continue
                # 仅按已打开的父目录描述符解除此文件名；不递归删除目录，也不跟随链接。
                os.unlink(filename, dir_fd=fd)
                count += 1
                released += item["bytes"]
            except FileNotFoundError:
                skipped.append({"path": item["path"], "reason": u"文件已不存在"})
            except (OSError, AgentError) as error:
                errors.append({"path": item["path"], "reason": str(error)})
            finally:
                if fd is not None:
                    os.close(fd)
        _SIZE_CACHE.clear()
        after = cleanup_disk_usage()
        ctx.log(u"磁盘清理完成：删除 %d 个文件，占用 %s；跳过 %d 个，失败 %d 个" % (count, human_size(released), len(skipped), len(errors)))
        return {"removed": count, "bytes": released, "skippedCount": len(skipped), "errorCount": len(errors),
                "skipped": skipped[:100], "errors": errors[:100], "diskBefore": before, "disk": after,
                "historyArchived": sorted(archived)}


PACKAGE_SETS = {
    "apt-get": ["screen", "curl", "wget", "tar", "unzip", "ca-certificates", "lua5.1",
                "lib32gcc-s1", "lib32stdc++6", "libstdc++6", "libc-bin", "cron"],
    "apt-get-legacy": ["screen", "curl", "wget", "tar", "unzip", "ca-certificates", "lua5.1",
                       "lib32gcc1", "lib32stdc++6", "cron"],
    "dnf": ["screen", "curl", "wget", "tar", "unzip", "ca-certificates", "lua",
            "glibc.i686", "libstdc++.i686", "cronie"],
    "yum": ["screen", "curl", "wget", "tar", "unzip", "ca-certificates", "lua",
            "glibc.i686", "libstdc++.i686", "cronie"],
    "zypper": ["screen", "curl", "wget", "tar", "unzip", "ca-certificates", "lua", "cron"],
    "pacman": ["screen", "curl", "wget", "tar", "unzip", "ca-certificates", "lua", "cronie"],
}


def environment_deployment_status():
    try:
        data = json.loads(read_text(os.path.join(panel_dir(), "deployment.json")) or "{}")
        if not isinstance(data, dict):
            raise ValueError()
    except ValueError:
        return {"status": "unknown", "message": u"上次部署记录无法读取，请重新检测", "steps": []}
    if not data:
        return {"status": "idle", "steps": []}
    if data.get("status") == "running":
        pid = data.get("pid")
        timing = resource_stat(read_text("/proc/%s/stat" % pid)) if type(pid) is int and pid > 0 else None
        if not timing or timing["start"] != data.get("processStart") or data.get("bootId") != read_text("/proc/sys/kernel/random/boot_id").strip():
            data["status"] = "interrupted"
            data["message"] = u"上次部署连接已结束，可重新检测并继续补齐环境"
    return data


def install_steamcmd(ctx):
    stage = tempfile.mkdtemp(prefix=".dst-steamcmd-", dir=home_dir())
    target = steamcmd_dir()
    previous = None
    try:
        archive = os.path.join(stage, "steamcmd.tar.gz")
        command = ["curl", "-fL", "--connect-timeout", "15", "--max-time", "600", "--retry", "2", "-o", archive, STEAMCMD_URL] if which("curl") else ["wget", "--timeout=15", "--tries=3", "-O", archive, STEAMCMD_URL]
        code, output = ctx.run(command, timeout=660)
        if code:
            raise AgentError(u"SteamCMD 下载失败，请检查网络：%s" % output[-400:], code="download")
        content = os.path.join(stage, "content")
        os.mkdir(content)
        with tarfile.open(archive, "r:gz") as package:
            members = []
            expanded = 0
            for item in package:
                parts = item.name.replace("\\", "/").split("/")
                expanded += max(0, item.size)
                if os.path.isabs(item.name) or ".." in parts or not (item.isfile() or item.isdir()) or len(members) >= 4096 or expanded > 256 * 1024 ** 2:
                    raise AgentError(u"SteamCMD 压缩包结构异常，已保留原安装", code="archive")
                item.mode &= 0o777
                members.append(item)
            package.extractall(content, members=members)
        if not all(os.path.isfile(os.path.join(content, name)) for name in ("steamcmd.sh", "linux32/steamcmd")):
            raise AgentError(u"SteamCMD 下载包不完整", code="archive")
        for name in ("steamcmd.sh", "linux32/steamcmd"):
            path = os.path.join(content, name)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        if os.path.islink(target):
            raise AgentError(u"SteamCMD 目录是符号链接，请先检查安装位置", code="path")
        if os.path.exists(target):
            previous = target + ".preinstall-" + uuid.uuid4().hex[:12]
            os.rename(target, previous)
        try:
            os.rename(content, target)
        except OSError:
            if previous:
                os.rename(previous, target)
            raise
        if previous:
            ctx.log(u"旧 SteamCMD 保留在 %s" % previous)
    finally:
        shutil.rmtree(stage, ignore_errors=True)


@disk_operation
def op_env_install(params, ctx):
    auth = installation_auth(params)
    previous = list(ctx.secrets)
    if auth["password"]:
        ctx.secrets.append(auth["password"])
    try:
        return install_environment(params, ctx, auth)
    finally:
        ctx.secrets = previous


def install_environment(params, ctx, auth):
    steps = params.get("steps") or ["packages", "steamcmd", "game"]
    if not isinstance(steps, list) or any(step not in ("packages", "lua", "steamcmd", "game") for step in steps):
        raise AgentError(u"请选择有效的安装步骤", code="bad_params")
    manager = package_manager()
    distribution = os_release_info()
    compatibility = environment_compatibility(distribution, environment_32bit_runtime())
    if any(step in steps for step in ("packages", "steamcmd", "game")) and not compatibility["ok"]:
        raise AgentError(compatibility["detail"], code="unsupported_os")
    def privileged(command, timeout):
        return privileged_run(command, auth, ctx, timeout=timeout)
    if "packages" in steps:
        if manager not in PACKAGE_SETS:
            raise AgentError(u"无法识别包管理器，请使用 Ubuntu/Debian、RHEL 或兼容发行版", code="unsupported")
        packages = list(PACKAGE_SETS.get(manager, PACKAGE_SETS["dnf"]))
        ctx.step(u"安装系统依赖（%s）" % manager)
        if manager == "apt-get":
            code, output = privileged(["dpkg", "--add-architecture", "i386"], timeout=60)
            if code:
                raise AgentError(u"启用 i386 架构失败：%s" % output[-500:], code="install")
            code, output = privileged(["apt-get", "-o", "DPkg::Lock::Timeout=120", "update"], timeout=600)
            if code:
                raise AgentError(u"更新软件源失败：%s" % output[-500:], code="install")
            # Ubuntu 24.04 的 t64 包名与旧发行版不同。
            curl_package = None
            for candidate in ("libcurl3t64-gnutls", "libcurl3-gnutls"):
                found, info = run(["apt-cache", "show", candidate], timeout=30)
                if found == 0 and "Package:" in info:
                    curl_package = candidate
                    break
            if curl_package:
                packages += [curl_package, curl_package + ":i386", "libc6:i386", "libstdc++6:i386"]
            if run(["apt-cache", "show", "lib32gcc-s1"], timeout=30)[0] != 0:
                packages = ["lib32gcc1" if package == "lib32gcc-s1" else package for package in packages]
            code, output = privileged(["apt-get", "-o", "DPkg::Lock::Timeout=120", "-o", "Dpkg::Options::=--force-confold", "install", "-y"] + packages, timeout=1800)
        elif manager in ("dnf", "yum"):
            if compatibility["noMultilib"]:
                packages = [package for package in packages if not package.endswith(".i686")]
            packages += ["libcurl"] + ([] if compatibility["noMultilib"] else ["libcurl.i686"])
            code, output = privileged([manager, "install", "-y"] + packages, timeout=1800)
        elif manager == "pacman":
            code, output = privileged(["pacman", "-S", "--noconfirm"] + packages, timeout=1800)
        else:
            code, output = privileged(["zypper", "--non-interactive", "install"] + packages, timeout=1800)
        if code:
            if manager in ("dnf", "yum"):
                if re.search(r"\.el10(?:[._-]|\b)", output) and re.search(
                        r"(?:No match for argument:|Unable to find a match:)[^\n]*(?:glibc|libstdc\+\+|libcurl)\.i686", output, re.I):
                    hint = environment_compatibility({"id": "rhel", "version": "10"}, {"loader": False, "libstdcpp": False})
                    raise AgentError(hint["detail"], code="unsupported_os")
                if re.search(r"No match for argument:\s*screen\b|Unable to find a match:[^\n]*\bscreen\b", output, re.I):
                    raise AgentError(u"系统软件源中找不到 screen。EL 系列系统通常需要先启用与系统版本匹配的 Fedora EPEL 软件源，再重新部署。原始错误：%s" % output[-500:], code="install")
            raise AgentError(u"依赖安装失败：%s" % output[-800:], code="install")
    if "lua" in steps:
        commands = {
            "apt-get": ["apt-get", "install", "-y", "lua5.1"],
            "dnf": ["dnf", "install", "-y", "lua"],
            "yum": ["yum", "install", "-y", "lua"],
            "pacman": ["pacman", "-S", "--noconfirm", "lua"],
            "zypper": ["zypper", "--non-interactive", "install", "lua"],
        }
        if manager not in commands:
            raise AgentError(u"请先在服务器安装 Lua 5.1", code="unsupported")
        code, output = privileged(commands[manager], timeout=600)
        if code:
            raise AgentError(u"Lua 安装失败：%s" % output[-500:], code="install")
    if "steamcmd" in steps:
        target = steamcmd_dir()
        if os.path.isfile(steamcmd_binary()) and os.path.isfile(os.path.join(target, "linux32", "steamcmd")) and not params.get("force"):
            ctx.log(u"SteamCMD 已存在，跳过")
        else:
            ctx.step(u"下载 SteamCMD")
            install_steamcmd(ctx)
    if "game" in steps:
        if not os.path.exists(steamcmd_binary()):
            raise AgentError(u"请先安装 SteamCMD", code="no_steamcmd")
        ctx.step(u"下载/更新饥荒联机版服务端（文件大小以 Steam 为准，请耐心等待）")
        install_dir = dst_root()
        if not os.path.isdir(install_dir):
            os.makedirs(install_dir)
        result = op_game_update({"beta": params.get("beta"), "force": bool(params.get("force")), "timeout": params.get("downloadTimeout", 7200)}, ctx)
        if not result.get("ok"):
            raise AgentError(u"服务端下载未完成：%s" % (result.get("error") or u"请查看上方日志"), code="steamcmd")
        for path in glob.glob(os.path.join(install_dir, "bin*", "dontstarve_dedicated_server*")):
            run(["chmod", "+x", path], timeout=30)
    ctx.step(u"安装完成")
    return op_env_check(params, ctx)


def op_env_deploy(params, ctx):
    auth = installation_auth(params)
    beta = params.get("beta")
    if beta not in (None, "", "public", "updatebeta"):
        raise AgentError(u"请选择正式版或测试版", code="bad_params")
    job_id = str(params.get("jobId") or uuid.uuid4().hex)
    if not re.match(r"^[A-Za-z0-9_-]{1,80}$", job_id):
        raise AgentError(u"部署任务标识无效", code="bad_params")
    previous = list(ctx.secrets)
    if auth["password"]:
        ctx.secrets.append(auth["password"])
    try:
        with disk_activity_lock(blocking=False):
            timing = resource_stat(read_text("/proc/%d/stat" % os.getpid()))
            job = {"jobId": job_id, "status": "running", "startedAt": time.time(), "pid": os.getpid(),
                   "processStart": timing["start"] if timing else None,
                   "bootId": read_text("/proc/sys/kernel/random/boot_id").strip(),
                   "steps": [{"id": key, "label": label, "status": "pending", "message": ""} for key, label in (
                       ("preflight", u"部署前体检"), ("packages", u"补齐系统依赖"), ("steamcmd", u"安装并初始化 SteamCMD"),
                       ("game", u"下载游戏服务端"), ("verify", u"验证开服环境"))]}
            current = "preflight"
            def progress(step, status, message):
                job.update(updatedAt=time.time(), stage=step, message=ctx.redact(message))
                row = next(item for item in job["steps"] if item["id"] == step)
                row.update(status=status, message=ctx.redact(message))
                write_atomic(os.path.join(panel_dir(), "deployment.json"), json.dumps(job, ensure_ascii=False, indent=2))
                ctx.emit({"event": "deploy.progress", "jobId": job_id, "deployment": job})
                ctx.log(message)
            try:
                progress(current, "running", u"正在检查架构、磁盘、运行库和外网连接")
                check = op_env_check({"network": True}, ctx)
                if not check["deployment"]["canDeploy"]:
                    raise AgentError(u"；".join(check["deployment"]["blockers"]), code="preflight")
                running = [name for name in cluster_names() if any(is_running(name, shard) for shard in default_shards(name))]
                if running and not check["ready"]:
                    raise AgentError(u"有房间正在运行，请先保存并关闭后再补齐环境：%s。日常游戏更新请使用更新游戏入口。" % ", ".join(running), code="running")
                progress(current, "done", u"体检完成；网络探测仅供参考，以实际下载／登录结果为准")
                current = "packages"
                if check["deployment"]["needsPackages"]:
                    progress(current, "running", u"验证本次安装权限，补齐系统依赖与 32 位运行库")
                    code, output = privileged_run(["true"], auth, ctx, timeout=20)
                    if code:
                        raise AgentError(u"安装权限验证失败：%s" % output[-300:], code="permission")
                    check = op_env_install({"steps": ["packages"], "auth": auth}, ctx)
                    if check["deployment"]["needsPackages"]:
                        missing = [item["label"] for item in check["checks"] if item["group"] == "packages" and not item["ok"]]
                        raise AgentError(u"依赖安装后仍缺少：%s" % u"、".join(missing), code="dependencies")
                    progress(current, "done", u"系统依赖已安装并验证")
                else:
                    progress(current, "skipped", u"系统依赖已齐全，跳过安装")
                current = "steamcmd"
                steam_ready = next(item["ok"] for item in check["checks"] if item["id"] == "steamcmd")
                if not steam_ready:
                    progress(current, "running", u"下载 SteamCMD 并初始化更新组件")
                    op_env_install({"steps": ["steamcmd"]}, ctx)
                    code, output = ctx.run([steamcmd_binary(), "+quit"], cwd=steamcmd_dir(), timeout=660)
                    if code:
                        raise AgentError(u"SteamCMD 初始化失败，请检查线路与运行库：%s" % output[-700:], code="steamcmd")
                    check = op_env_check({}, ctx)
                    if not next(item["ok"] for item in check["checks"] if item["id"] == "steamcmd"):
                        raise AgentError(u"SteamCMD 程序仍缺少运行库，请查看体检结果", code="dependencies")
                    progress(current, "done", u"SteamCMD 初始化完成，程序运行库正常")
                else:
                    progress(current, "skipped", u"SteamCMD 已安装且运行库完整，跳过安装")
                current = "game"
                game_ready = all(item["ok"] for item in check["checks"] if item["group"] == "game")
                if not game_ready:
                    progress(current, "running", u"匿名登录 Steam 并下载游戏；详细进度见操作日志")
                    op_env_install({"steps": ["game"], "beta": beta, "downloadTimeout": 1800}, ctx)
                    progress(current, "done", u"游戏服务端下载及文件校验完成")
                else:
                    progress(current, "skipped", u"游戏服务端版本与运行库正常，跳过下载")
                current = "verify"
                progress(current, "running", u"重新检测所有必需项目，核对版本和动态库")
                check = op_env_check({"network": True}, ctx)
                if not check["ready"]:
                    raise AgentError(u"仍有项目未就绪：%s" % u"、".join(item["label"] for item in check["checks"] if item["required"] and not item["ok"]), code="verification")
                job["status"] = "ready"
                progress(current, "done", u"开服环境已就绪；下一步新建房间并填写 Klei 令牌")
                check["lastDeployment"] = job
                return {"ok": True, "check": check, "deployment": job}
            except Exception as exc:
                job["status"] = "failed"
                progress(current, "failed", ctx.redact(str(exc)))
                try:
                    check = op_env_check({}, ctx)
                except Exception:
                    check = {"ready": False, "checks": []}
                check["lastDeployment"] = job
                return {"ok": False, "check": check, "deployment": job}
    finally:
        ctx.secrets = previous


@disk_operation
def op_env_clearSaves(params, ctx):
    if params.get("confirm") != u"清空全部存档":
        raise AgentError(u"请确认清空全部存档", code="confirmation")
    for name in cluster_names():
        stop_for_storage(name, ctx)
    target = klei_dir()
    if not os.path.isdir(target):
        return {"cleared": False}
    if not os.path.isdir(panel_dir()):
        os.makedirs(panel_dir())
    recovery = os.path.join(panel_dir(), "saves-before-clear-%d" % int(time.time() * 1000))
    os.rename(target, recovery)
    ctx.log(u"已清空存档目录，原数据保留在 %s" % recovery)
    return {"cleared": True, "recovery": recovery}


@disk_operation
def op_env_uninstallGame(params, ctx):
    if params.get("confirm") != u"卸载游戏":
        raise AgentError(u"请确认卸载游戏服务端", code="confirmation")
    for name in cluster_names():
        stop_for_storage(name, ctx)
    if os.path.isdir(dst_root()):
        shutil.rmtree(dst_root())
    ctx.log(u"游戏服务端已卸载，可重新一键安装")
    return {"removed": True}


def op_env_swap(params, ctx):
    if not params.get("enable"):
        return {"swaps": read_text("/proc/swaps")}
    if params.get("confirm") != u"创建交换空间":
        raise AgentError(u"请确认创建交换空间", code="confirmation")
    path = "/dst-panel.swap"
    active = path in read_text("/proc/swaps")
    sudo = sudo_prefix()
    commands = []
    if not active and not os.path.exists(path):
        commands.append(sudo + ["dd", "if=/dev/zero", "of=" + path, "bs=1M", "count=2048"])
    elif not active and os.path.getsize(path) != 2 * 1024 ** 3:
        raise AgentError(u"交换文件大小异常，请先检查 /dst-panel.swap", code="exists")
    if not active:
        commands.extend([sudo + ["chmod", "600", path], sudo + ["mkswap", path], sudo + ["swapon", path]])
    for command in commands:
        code, output = ctx.run(command, timeout=600)
        if code:
            raise AgentError(u"创建交换空间失败：%s" % output[-500:], code="install")
    # 追加挂载配置之前保留原文件，重复执行不会覆盖用户已有的交换空间。
    persist = "cp -n /etc/fstab /etc/fstab.dst-panel.bak && { grep -q '^/dst-panel.swap ' /etc/fstab || printf '\\n/dst-panel.swap none swap sw 0 0\\n' >> /etc/fstab; }"
    code, output = ctx.run(sudo + ["sh", "-c", persist], timeout=30)
    if code:
        raise AgentError(u"交换空间已启用，开机挂载配置写入失败：%s" % output[-500:], code="install")
    return {"swaps": read_text("/proc/swaps")}


def op_cluster_preset_save(params, ctx):
    name = require_cluster(params)
    config = op_cluster_config_get({"name": name}, ctx)
    # 房间预设保存集群配置，端口和集群密钥在应用时沿用目标存档位。
    write_atomic(os.path.join(panel_dir(), "room-preset.ini"), config["raw"]["cluster.ini"])
    return {"saved": True}


def op_cluster_preset_apply(params, ctx):
    name = require_cluster(params)
    text = read_text(os.path.join(panel_dir(), "room-preset.ini")) or read_text(os.path.join(data_dir(), "cluster.ini"))
    if not text.strip():
        raise AgentError(u"尚未保存房间预设，请先在房间设置保存预设", code="not_found")
    source = Ini.parse(text)
    target = load_ini(os.path.join(cluster_dir(name), "cluster.ini"))
    for field in ("master_port", "cluster_key"):
        value = target.get("SHARD", field)
        if value is not None:
            source.apply_patch({"SHARD." + field: value})
    save_ini(os.path.join(cluster_dir(name), "cluster.ini"), source)
    return op_cluster_config_get({"name": name}, ctx)


@disk_operation
def op_game_update(params, ctx):
    if not os.path.exists(steamcmd_binary()):
        raise AgentError(u"未安装 SteamCMD", code="no_steamcmd")
    running = [name for name in cluster_names() if cluster_info(name)["running"]]
    if running and not params.get("force"):
        raise AgentError(u"以下存档位正在运行，请先关闭：%s" % ", ".join(running), code="running")
    beta = params.get("beta")
    if beta is None:
        beta = "updatebeta" if load_settings().get("beta") else None
    fresh_public = beta in (None, "", "public") and not os.path.isfile(os.path.join(dst_root(), "version.txt"))
    branch_args = "" if fresh_public else " -beta " + shlex.quote(beta or "public")
    command = "%s +force_install_dir %s +login anonymous +app_update %s%s validate +quit" % (
        shlex.quote(steamcmd_binary()), shlex.quote(dst_root()), DST_APP_ID,
        branch_args)
    ctx.step(u"更新服务端%s" % (u"（测试分支 %s）" % beta if beta else u""))
    timeout = params.get("timeout", 7200)
    if type(timeout) is not int or not 60 <= timeout <= 7200:
        raise AgentError(u"游戏下载超时设置无效", code="bad_params")
    code, output = ctx.run(command, cwd=steamcmd_dir(), timeout=timeout)
    success = code == 0 and "Success!" in output
    clean_output = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", output)
    failures = [line for line in clean_output.splitlines() if re.search(r"error|failed|fatal", line, re.I)]
    return {"ok": success, "version": read_text(os.path.join(dst_root(), "version.txt")).strip(),
            "error": "" if success else ("\n".join(failures[-4:]) or clean_output[-700:])}


# --------------------------------------------------------------------------
# 操作实现：存档位
# --------------------------------------------------------------------------
def op_clusters_list(params, ctx):
    if params.get("refresh"):
        invalidate_sessions()
        _SIZE_CACHE.clear()
        with ONLINE_PLAYER_LOCK:
            ONLINE_PLAYER_CACHE.clear()
    sessions = screen_sessions_cached()
    return {"clusters": [cluster_info(name, sessions) for name in cluster_names()],
            "kleiDir": klei_dir(), "prefix": PREFIX}


@disk_operation
def op_clusters_create(params, ctx):
    name = require_name(params)
    if os.path.isdir(cluster_dir(name)):
        raise AgentError(u"存档位已存在：%s" % name, code="exists")
    settings = params.get("settings") or {}
    with_caves = bool(settings.get("caves", True))
    os.makedirs(cluster_dir(name))
    ensure_cluster_files(name, ctx)
    if with_caves:
        ensure_shard_dirs(name, "Caves")
    patch = {}
    mapping = {
        "clusterName": ("NETWORK", "cluster_name"),
        "description": ("NETWORK", "cluster_description"),
        "password": ("NETWORK", "cluster_password"),
        "maxPlayers": ("GAMEPLAY", "max_players"),
        "gameMode": ("GAMEPLAY", "game_mode"),
        "pvp": ("GAMEPLAY", "pvp"),
        "intention": ("NETWORK", "cluster_intention"),
        "lanOnly": ("NETWORK", "lan_only_cluster"),
        "console": ("MISC", "console_enabled"),
        "pauseWhenEmpty": ("GAMEPLAY", "pause_when_empty"),
        "maxSnapshots": ("MISC", "max_snapshots"),
    }
    for key, target in mapping.items():
        if key in settings and settings[key] is not None:
            patch["%s.%s" % target] = settings[key]
    master_port = settings.get("masterPort")
    if master_port:
        value = int(master_port)
        if not 1 <= value <= 65535 or value in used_ports(exclude=name):
            raise AgentError(u"地面端口无效或已被其他房间使用", code="bad_port")
        ini = load_ini(os.path.join(shard_dir(name, "Master"), "server.ini"))
        ini.apply_patch({"NETWORK.server_port": value})
        save_ini(os.path.join(shard_dir(name, "Master"), "server.ini"), ini)
    if patch:
        apply_config_patch(name, patch, {})
    if settings.get("token"):
        write_atomic(os.path.join(cluster_dir(name), "cluster_token.txt"), str(settings["token"]).strip())
    ctx.log(u"存档位 %s 创建完成" % name)
    return cluster_info(name)


@disk_operation
def op_clusters_delete(params, ctx):
    name = require_cluster(params)
    if params.get("confirm") != name:
        raise AgentError(u"需要确认：confirm 必须等于存档位名称", code="confirm")
    stop_for_storage(name, ctx)
    target = os.path.join(klei_dir(), PREFIX + name)
    if params.get("backup"):
        backup_cluster(name, ctx, tag="deleted", check_saves=True)
    shutil.rmtree(target)
    ctx.log(u"存档位 %s 已删除" % name)
    return {"deleted": name}


def config_paths(name):
    paths = {"cluster.ini": os.path.join(cluster_dir(name), "cluster.ini"),
             "cluster_token.txt": os.path.join(cluster_dir(name), "cluster_token.txt")}
    for shard in SHARDS:
        paths["%s/server.ini" % shard] = os.path.join(shard_dir(name, shard), "server.ini")
        for list_file in ("adminlist.txt", "whitelist.txt", "blocklist.txt"):
            paths["%s/%s" % (shard, list_file)] = os.path.join(shard_dir(name, shard), list_file)
    return paths


def apply_config_patch(name, patch, ctx_or_none=None):
    ensure_cluster_files(name)
    grouped = {}
    for key, value in (patch or {}).items():
        if "." not in key:
            continue
        section, field = key.split(".", 1)
        grouped.setdefault(section, {})[field] = value
    changed = []
    if grouped:
        path = os.path.join(cluster_dir(name), "cluster.ini")
        ini = load_ini(path)
        ini.apply_patch({"%s.%s" % (section, field): value
                         for section, fields in grouped.items()
                         for field, value in fields.items()})
        save_ini(path, ini)
        changed.append("cluster.ini")
    return changed


def op_cluster_config_get(params, ctx):
    name = require_cluster(params)
    ensure_cluster_files(name)
    data = {"name": name, "cluster": load_ini(os.path.join(cluster_dir(name), "cluster.ini")).flat(),
            "shards": {}, "lists": {}, "raw": {}, "worldFiles": {}}
    shared_lists = read_player_lists(name)
    data["playerLists"] = shared_lists
    data["token"] = read_text(os.path.join(cluster_dir(name), "cluster_token.txt")).strip()
    for shard in SHARDS:
        base = shard_dir(name, shard)
        exists = os.path.isdir(base)
        data["shards"][shard] = {
            "exists": exists,
            "ini": load_ini(os.path.join(base, "server.ini")).flat() if exists else {},
        }
        data["lists"][shard] = {}
        for kind in ("adminlist", "whitelist", "blocklist"):
            data["lists"][shard][kind] = list(shared_lists[kind])
        data["worldFiles"][shard] = os.path.basename(world_settings_path(name, shard))
        for filename in ("server.ini", "worldgenoverride.lua", "leveldataoverride.lua", "modoverrides.lua"):
            path = os.path.join(base, filename)
            data["raw"]["%s/%s" % (shard, filename)] = read_text(path) if os.path.exists(path) else None
    data["raw"]["cluster.ini"] = read_text(os.path.join(cluster_dir(name), "cluster.ini"))
    return data


def op_cluster_config_set(params, ctx):
    with mod_config_lock():
        name = require_cluster(params)
        ensure_cluster_files(name)
        for shard, raw in (params.get("rawWorld") or {}).items():
            if shard in SHARDS and raw is not None:
                validate_lua(world_override_source(raw))
                parse_level_override(raw)
                current = world_settings_path(name, shard)
                if os.path.basename(current) == "leveldataoverride.lua" and complete_level_definition(parse_level_override(read_text(current))):
                    validate_world_override(raw, "leveldataoverride.lua")
        for raw in (params.get("rawMods") or {}).values():
            if raw is not None:
                validate_lua(raw)
                parse_mod_entries(raw)
        list_patch = {}
        for shard, patch in (params.get("lists") or {}).items():
            if shard not in SHARDS:
                continue
            for kind, entries in (patch or {}).items():
                if kind in PLAYER_LIST_KINDS:
                    values = normalize_player_ids(entries)
                    list_patch[kind] = list(dict.fromkeys(list_patch.get(kind, []) + values))
        changed = []
        cluster_patch = params.get("cluster") or {}
        if cluster_patch:
            path = os.path.join(cluster_dir(name), "cluster.ini")
            ini = load_ini(path)
            ini.apply_patch(cluster_patch)
            save_ini(path, ini)
            changed.append("cluster.ini")
        for shard, patch in (params.get("shards") or {}).items():
            if shard not in SHARDS or not patch:
                continue
            ensure_shard_dirs(name, shard)
            path = os.path.join(shard_dir(name, shard), "server.ini")
            ini = load_ini(path)
            ini.apply_patch(patch)
            save_ini(path, ini)
            changed.append("%s/server.ini" % shard)
        if params.get("token") is not None:
            write_atomic(os.path.join(cluster_dir(name), "cluster_token.txt"), str(params["token"]).strip() + "\n")
            changed.append("cluster_token.txt")
        if list_patch:
            with player_lists_lock(name):
                write_player_lists(name, list_patch)
            changed.extend(kind + ".txt" for kind in list_patch)
        raw_patch = params.get("raw") or {}
        if raw_patch.get("cluster") is not None:
            write_atomic(os.path.join(cluster_dir(name), "cluster.ini"), raw_patch["cluster"])
            changed.append("cluster.ini(raw)")
        for shard, raw in raw_patch.items():
            if shard not in SHARDS or raw is None:
                continue
            write_atomic(os.path.join(shard_dir(name, shard), "server.ini"), raw)
            changed.append("%s/server.ini(raw)" % shard)
        for shard, raw in (params.get("rawWorld") or {}).items():
            if shard not in SHARDS or raw is None:
                continue
            path = prepare_world_settings(name, shard, ctx)
            validate_world_override(raw, os.path.basename(path))
            write_atomic(path, raw)
            changed.append("%s/%s(raw)" % (shard, os.path.basename(path)))
        for shard, raw in (params.get("rawMods") or {}).items():
            if shard not in SHARDS or raw is None:
                continue
            parse_mod_entries(raw)  # 格式不对就拒绝写入，避免房间起不来
            write_atomic(os.path.join(shard_dir(name, shard), "modoverrides.lua"), raw)
            changed.append("%s/modoverrides.lua(raw)" % shard)
        ctx.log(u"已保存：%s" % (", ".join(changed) if changed else u"无变更"))
        return {"changed": changed, "config": op_cluster_config_get({"name": name}, ctx)}



WORLD_CATALOG_CACHE = {}


def read_world_translations(archive):
    path = "scripts/languages/chinese_s.po"
    if path not in archive.namelist():
        return {}
    translations = {}
    context = None
    value = ""
    collecting = False
    with archive.open(path) as binary, io.TextIOWrapper(binary, encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if line.startswith("msgctxt "):
                if context and value:
                    translations[context] = value
                context = json.loads(line[8:])
                if not context.startswith(("STRINGS.UI.CUSTOMIZATIONSCREEN.", "STRINGS.UI.SANDBOXMENU.")):
                    context = None
                value = ""
                collecting = False
            elif context and line.startswith("msgstr "):
                value = json.loads(line[7:])
                collecting = True
            elif context and collecting and line.startswith('"'):
                value += json.loads(line)
            elif not line:
                if context and value:
                    translations[context] = value
                context = None
                value = ""
                collecting = False
    if context and value:
        translations[context] = value
    return translations


def world_source_table(source, expression):
    match = re.search(expression, source)
    if not match:
        return None
    opening = match.end() - 1
    end = _match_brace(source, opening)
    if end < 0:
        raise ValueError(u"游戏世界设置定义未正确结束")
    return source[opening + 1:end]


def parse_installed_world_catalog(archive):
    source = archive.read("scripts/map/customize.lua").decode("utf-8-sig")
    translations = read_world_translations(archive)
    fallback_labels = {item["key"]: item["label"] for group in WORLD_CATALOG for item in group["items"]}

    def label(expression, fallback):
        expression = (expression or "").strip()
        token = r'''(?:STRINGS(?:\.[A-Za-z_]\w*)+|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
        if not re.fullmatch(token + r"(?:\s*\.\.\s*" + token + r")*", expression):
            return fallback
        parts = []
        for match in re.finditer(token, expression):
            term = match.group(0)
            value = translations.get(term) if term.startswith("STRINGS.") else parse_lua_value(term)
            if not isinstance(value, str):
                return fallback
            parts.append(value)
        return "".join(parts)

    def registered_choices(function, paths):
        choices = {"master": [], "caves": []}
        for path in paths:
            if path not in archive.namelist():
                continue
            text = archive.read(path).decode("utf-8-sig")
            for match in re.finditer(function + r'\(\s*"([^"]+)"\s*,\s*(\{|[A-Za-z_]\w*)', text):
                if match.group(2) == "{":
                    end = _match_brace(text, match.end() - 1)
                    body = text[match.end():end]
                else:
                    body = world_source_table(text, r"\b" + re.escape(match.group(2)) + r"\s*=\s*\{")
                    if body is None:
                        continue
                if re.search(r"hideinfrontend\s*=\s*true", body):
                    continue
                location = re.search(r'\blocation\s*=\s*"([^"]+)"', body)
                location = location.group(1) if location else "forest"
                target = "master" if location == "forest" else "caves" if location == "cave" else None
                name = re.search(r'\bname\s*=\s*([^,\n]+)', body)
                if target:
                    choices[target].append([match.group(1), label(name.group(1).strip() if name else "", match.group(1))])
        return choices

    task_choices = registered_choices("AddTaskSet", ["scripts/map/tasksets/" + name + ".lua" for name in ("forest", "caves")])
    start_choices = registered_choices("AddStartLocation", ["scripts/map/startlocations.lua"])
    descriptions = {}

    def option_choices(description):
        if description in descriptions:
            return descriptions[description]
        if description == "ocean_worldgen_frequency_descriptions":
            result = [["ocean_" + value, text] for value, text in option_choices("worldgen_frequency_descriptions")]
        else:
            matches = list(re.finditer(r"\b" + re.escape(description) + r"\s*=\s*\{", source))
            if not matches:
                return []
            match = matches[-1] if description == "size_descriptions" else matches[0]
            end = _match_brace(source, match.end() - 1)
            result = []
            for body in split_lua_tables(source[match.end():end]):
                fields = dict(split_lua_pairs(body))
                if "data" not in fields:
                    continue
                value = parse_lua_value(fields["data"])
                if isinstance(value, (str, bool, int, float)):
                    result.append([value, label(fields.get("text"), str(value))])
        descriptions[description] = result
        return result

    groups = []
    for phase, constant in (("worldgen", "WORLDGEN_GROUP"), ("worldsettings", "WORLDSETTINGS_GROUP")):
        body = world_source_table(source, r"local\s+" + constant + r"\s*=\s*\{")
        if body is None:
            raise ValueError(u"游戏缺少世界设置定义")
        for group_key, raw in split_lua_pairs(body):
            fields = dict(split_lua_pairs(raw[1:-1]))
            items = []
            for key, definition in split_lua_pairs(fields["items"][1:-1]):
                meta = dict(split_lua_pairs(definition[1:-1]))
                worlds = re.findall(r'"(forest|cave)"', meta.get("world", ""))
                shard = "master" if worlds == ["forest"] else "caves" if worlds == ["cave"] else "both"
                if meta.get("master_controlled") == "true":
                    shard = "master"
                desc = meta.get("desc", fields.get("desc", "nil"))
                per_shard = task_choices if desc == "tasksets.GetGenTaskLists" else start_choices if desc == "startlocations.GetGenStartLocations" else None
                options = option_choices(desc) if per_shard is None else per_shard.get("master" if shard != "caves" else "caves", [])
                item = {"key": key, "label": translations.get("STRINGS.UI.CUSTOMIZATIONSCREEN." + key.upper(), fallback_labels.get(key, key)),
                        "type": "select", "shard": shard, "options": options, "phase": phase,
                        "default": parse_lua_value(meta.get("value", '"default"'))}
                if per_shard:
                    item["shardOptions"] = per_shard
                if not options:
                    raise ValueError(u"无法读取世界选项：%s" % key)
                items.append(item)
            groups.append({"group": label(fields.get("text"), group_key), "phase": phase,
                           "order": int(fields.get("order", "0")), "items": items})
    return sorted(groups, key=lambda group: (0 if group["phase"] == "worldsettings" else 1, group["order"]))


def get_world_catalog():
    path = os.path.join(dst_root(), "data", "databundles", "scripts.zip")
    if os.path.isfile(path):
        stat = os.stat(path)
        signature = (path, stat.st_mtime_ns, stat.st_size)
        if signature in WORLD_CATALOG_CACHE:
            return WORLD_CATALOG_CACHE[signature]
        try:
            with zipfile.ZipFile(path) as archive:
                groups = parse_installed_world_catalog(archive)
            result = {"catalog": groups, "presets": WORLD_PRESETS, "source": "installed",
                      "defaults": {item["key"]: item["default"] for group in groups for item in group["items"]},
                      "count": sum(len(group["items"]) for group in groups)}
            WORLD_CATALOG_CACHE.clear()
            WORLD_CATALOG_CACHE[signature] = result
            return result
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            warning = u"读取游戏设置定义失败，显示内置兼容选项：%s" % exc
    else:
        warning = u"安装游戏后将自动读取当前版本的完整设置，当前显示内置兼容选项。"
    return {"catalog": WORLD_CATALOG, "presets": WORLD_PRESETS, "defaults": WORLD_DEFAULTS,
            "source": "fallback", "warning": warning, "count": sum(len(group["items"]) for group in WORLD_CATALOG)}


def op_world_catalog(params, ctx):
    return get_world_catalog()


def op_cluster_world_get(params, ctx):
    name = require_cluster(params)
    result = {}
    for shard in param_shards(params, name):
        path = world_settings_path(name, shard)
        try:
            data = parse_level_override(read_text(path))
        except ValueError as exc:
            raise AgentError(u"%s %s 无法读取：%s" % (SCREEN_LABEL[shard], os.path.basename(path), str(exc)), code="parse")
        cleaned = {}
        for key, value in data["overrides"].items():
            cleaned[key] = value if not isinstance(value, dict) else value
        result[shard] = {"overrideEnabled": data["override_enabled"], "preset": data["preset"],
                         "overrides": cleaned, "raw": read_text(path), "file": os.path.basename(path)}
    return {"name": name, "worlds": result}


def op_cluster_world_set(params, ctx):
    with CONFIG_WRITE_LOCK:
        name = require_cluster(params)
        changed = []
        for shard in param_shards(params, name):
            path = prepare_world_settings(name, shard, ctx)
            data = parse_level_override(read_text(path))
            if params.get("overrideEnabled") is not None:
                data["override_enabled"] = bool(params["overrideEnabled"])
            if params.get("preset") is not None:
                data["preset"] = str(params["preset"])
            overrides = {} if params.get("resetOverrides") else dict(data.get("overrides") or {})
            for key, value in (params.get("overrides") or {}).items():
                if value is None:
                    overrides.pop(key, None)
                else:
                    overrides[key] = value
            data["overrides"] = overrides
            text = dump_level_override(data)
            validate_world_override(text, os.path.basename(path), compile_lua=True)
            write_atomic(path, text)
            changed.append(shard)
            ctx.log(u"%s 世界设置已写入（%d 项自定义）" % (SCREEN_LABEL[shard], len(overrides)))
        return {"changed": changed, "worlds": op_cluster_world_get({"name": name}, ctx)["worlds"]}


    # --------------------------------------------------------------------------
    # 操作实现：模组
    # --------------------------------------------------------------------------



def read_mod_entries(name, shard):
    path = os.path.join(shard_dir(name, shard), "modoverrides.lua")
    if not os.path.exists(path):
        return {}, None
    try:
        return parse_mod_entries(read_text(path)), None
    except ValueError as exc:
        return {}, str(exc)


def setup_file():
    return os.path.join(dst_root(), "mods", "dedicated_server_mods_setup.lua")


def mod_setup_ids(text):
    """不把安装包注释中的示例 ID 或字符串当作实际下载请求。"""
    ids = []
    pattern = re.compile(r'''ServerModSetup\s*\(\s*(["'])([1-9]\d*)\1\s*\)''')
    index = 0
    while index < len(text):
        end = lua_token_end(text, index)
        if end != index:
            index = end
            continue
        match = pattern.match(text, index)
        if match and (index == 0 or not re.match(r"[\w.:]", text[index - 1])):
            if match.group(2) not in ids:
                ids.append(match.group(2))
            index = match.end()
        else:
            index += 1
    return ids


def op_mods_list(params, ctx):
    name = require_cluster(params)
    installed = installed_mods()
    setup_ids = mod_setup_ids(read_text(setup_file()))
    worlds = {}
    for shard in SHARDS:
        entries, error = read_mod_entries(name, shard)
        mods = []
        for mod_id, entry in entries.items():
            mods.append({
                "id": mod_id,
                "enabled": mod_enabled_state(entry) is not False,
                "options": mod_option_count(entry),
                "name": installed.get(mod_id),
                "installed": mod_download_installed(mod_id, shard),
            })
        worlds[shard] = {"exists": os.path.isdir(shard_dir(name, shard)), "mods": mods, "error": error}
    return {"name": name, "worlds": worlds, "setup": setup_ids,
            "setupFile": setup_file(), "installedCount": len(installed)}


def op_mods_set(params, ctx):
    with mod_config_lock():
        name = require_cluster(params)
        action = params.get("action")
        if action not in ("add", "remove", "enable", "disable"):
            raise AgentError(u"未知操作：%s" % action, code="bad_action")
        ids = [str(item).strip().replace("workshop-", "") for item in (params.get("ids") or [])]
        ids = [item for item in ids if re.match(r"^[1-9]\d*$", item)]
        if not ids and action != "clear":
            raise AgentError(u"请提供有效的创意工坊 ID", code="bad_id")
        changed = []
        for shard in param_shards(params, name):
            path = os.path.join(shard_dir(name, shard), "modoverrides.lua")
            entries, error = read_mod_entries(name, shard)
            if error:
                raise AgentError(u"%s：%s" % (SCREEN_LABEL[shard], error), code="parse")
            for mod_id in ids:
                if action == "add":
                    if mod_id not in entries:
                        entries[mod_id] = ('["workshop-%s"] = { enabled = false, configuration_options = {} }' % mod_id)
                elif action == "remove":
                    entries.pop(mod_id, None)
                elif action in ("enable", "disable"):
                    if mod_id in entries:
                        entries[mod_id] = set_mod_enabled(entries[mod_id], action == "enable")
            write_atomic(path, dump_mod_entries(entries))
            changed.append({"shard": shard, "count": len(entries)})
            ctx.log(u"%s：%s %s，当前 %d 个模组" % (
                SCREEN_LABEL[shard], action, ",".join(ids), len(entries)))
        return {"changed": changed, "mods": op_mods_list({"name": name}, ctx)}



def op_mods_copy(params, ctx):
    with mod_config_lock():
        name = require_cluster(params)
        source = params.get("source")
        target = params.get("target")
        if source not in SHARDS or target not in SHARDS or source == target:
            raise AgentError(u"模组复制方向无效", code="bad_shard")
        if not os.path.isdir(shard_dir(name, source)) or not os.path.isdir(shard_dir(name, target)):
            raise AgentError(u"来源或目标世界不存在", code="not_found")
        if not params.get("confirm"):
            raise AgentError(u"请确认覆盖目标世界的模组配置", code="confirmation")
        entries, error = read_mod_entries(name, source)
        if error:
            raise AgentError(error, code="parse")
        text = dump_mod_entries(entries)
        validate_lua(text)
        write_atomic(os.path.join(shard_dir(name, target), "modoverrides.lua"), text)
        return op_mods_list({"name": name}, ctx)



def op_mods_clear(params, ctx):
    with mod_config_lock():
        name = require_cluster(params)
        for shard in param_shards(params, name):
            write_atomic(os.path.join(shard_dir(name, shard), "modoverrides.lua"), "return {\n}\n")
            ctx.log(u"%s：已清空模组" % SCREEN_LABEL[shard])
        return op_mods_list({"name": name}, ctx)



def op_mods_sync_setup(params, ctx):
    with mod_config_lock():
        name = require_cluster(params)
        ids = set()
        for shard in SHARDS:
            entries, error = read_mod_entries(name, shard)
            if error:
                raise AgentError(u"%s：%s" % (SCREEN_LABEL[shard], error), code="parse")
            ids.update(entries.keys())
        ids.update(mod_setup_ids(read_text(setup_file())) if params.get("keepOthers") else [])
        ordered = sorted(ids, key=lambda value: int(value))
        target = setup_file()
        if not os.path.isdir(os.path.dirname(target)):
            os.makedirs(os.path.dirname(target))
        write_atomic(target, "".join('ServerModSetup("%s")\n' % item for item in ordered))
        ctx.log(u"下载清单已写入 %d 个模组：%s" % (len(ordered), target))
        return {"count": len(ordered), "ids": ordered, "file": target}


def op_mods_validate(params, ctx):
    name = require_cluster(params)
    for shard in param_shards(params, name):
        path = os.path.join(shard_dir(name, shard), "modoverrides.lua")
        text = read_text(path) or "return {}"
        try:
            parse_mod_entries(text)
            validate_lua(text)
        except (ValueError, AgentError) as exc:
            raise AgentError(u"%s 模组配置校验失败：%s" % (SCREEN_LABEL[shard], str(exc)), code="parse")
    return {"valid": True, "name": name}


def op_mods_configGet(params, ctx):
    name = require_cluster(params)
    mod_id = str(params.get("id") or "").replace("workshop-", "")
    if not re.match(r"^[1-9]\d*$", mod_id):
        raise AgentError(u"模组 ID 不合法", code="bad_id")
    shard = params.get("shard") if params.get("shard") in SHARDS else "Master"
    entries, error = read_mod_entries(name, shard)
    if error:
        raise AgentError(u"%s：%s" % (SCREEN_LABEL[shard], error), code="parse")
    entry = entries.get(mod_id)
    if entry is None:
        raise AgentError(u"该世界没有启用这个模组", code="not_found")
    start, inner, end = entry_options_span(entry)
    raw_options = entry[inner:end] if start is not None else ""
    current = {}
    for key, value in split_lua_pairs(raw_options):
        current[key] = parse_lua_value(value)
    try:
        schema = parse_modinfo_schema(mod_id, shard)
    except ValueError:
        schema = []
    installed = bool(modinfo_path(mod_id, shard))
    return {
        "id": mod_id,
        "shard": shard,
        "current": current,
        "rawOptions": raw_options.strip(),
        "schema": schema,
        "schemaWarning": (u"配置定义没有读取到选项，可安装 Lua 5.1 后重新读取，或使用原始编辑。"
                          if installed and not lua_binary() and "configuration_options" in read_text(modinfo_path(mod_id, shard)) else None),
        "installed": installed,
    }


def validate_lua(text):
    binary = lua_binary()
    if not binary:
        raise AgentError(u"保存 Lua 配置需要语法校验，请先在环境安装中安装系统依赖（含 Lua）", code="no_lua")
    script = 'local s=io.read("*a"); local f,e=(loadstring or load)(s); if not f then io.stderr:write(e); os.exit(1) end'
    result = subprocess.run([binary, "-e", script], input=text if isinstance(text, bytes) else text.encode("utf-8"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
    if result.returncode:
        raise AgentError(u"Lua 语法错误：%s" % result.stderr.decode("utf-8", "replace").strip(), code="parse")


def op_mods_configSet(params, ctx):
    with mod_config_lock():
        name = require_cluster(params)
        mod_id = str(params.get("id") or "").replace("workshop-", "")
        shard = params.get("shard") if params.get("shard") in SHARDS else "Master"
        entries, error = read_mod_entries(name, shard)
        if error:
            raise AgentError(u"%s：%s" % (SCREEN_LABEL[shard], error), code="parse")
        entry = entries.get(mod_id)
        if entry is None:
            raise AgentError(u"该世界没有启用这个模组", code="not_found")
        start, inner, end = entry_options_span(entry)
        raw = params.get("rawOptions")
        if raw is not None:
            block = "configuration_options = {\n%s\n}" % str(raw).strip("\n")
            if start is None:
                opening = entry.find("{")
                entry = entry[:opening + 1] + " " + block + "," + entry[opening + 1:]
            else:
                entry = entry[:start] + block + entry[end + 1:]
        else:
            updates = params.get("options") or {}
            pairs = split_lua_pairs(entry[inner:end]) if start is not None else []
            merged = []
            handled = set()
            for key, value in pairs:
                if key in updates:
                    handled.add(key)
                    if updates[key] is not None:
                        merged.append((key, format_lua_value(updates[key])))
                else:
                    merged.append((key, value))
            for key, value in updates.items():
                if key not in handled and value is not None:
                    merged.append((key, format_lua_value(value)))
            block = "configuration_options = { %s }" % ", ".join("[%s] = %s" % (format_lua_value(key), value) for key, value in merged)
            if start is None:
                opening = entry.find("{")
                entry = entry[:opening + 1] + " " + block + "," + entry[opening + 1:]
            else:
                entry = entry[:start] + block + entry[end + 1:]
        entries[mod_id] = entry
        candidate = dump_mod_entries(entries)
        parse_mod_entries(candidate)
        validate_lua(candidate)
        write_atomic(os.path.join(shard_dir(name, shard), "modoverrides.lua"), candidate)
        ctx.log(u"%s：已保存模组 %s 的配置" % (SCREEN_LABEL[shard], mod_id))
        return op_mods_configGet({"name": name, "shard": shard, "id": mod_id}, ctx)



def mod_download_installed(mod_id, shard):
    paths = [os.path.join(dst_root(), "ugc_mods", "Cluster_1", shard,
                          "content", "322330", mod_id, "modinfo.lua")]
    paths += [os.path.join(dst_root(), "mods", "workshop-" + mod_id, "modinfo.lua")]
    paths += [os.path.join(root, "steamapps", "workshop", "content", "322330", mod_id, "modinfo.lua")
              for root in (os.path.join(home_dir(), "Steam"), steamcmd_dir())]
    return any(os.path.isfile(path) and os.path.getsize(path) > 0 for path in paths)


def download_legacy_mod(mod_id, ctx, item=None):
    """Steam 旧版 Workshop ZIP 在游戏内下载超时时，通过官方接口补全。"""
    if not re.fullmatch(r"[1-9]\d*", mod_id):
        raise AgentError(u"模组 ID 无效", code="bad_id")
    if item is None:
        body = urllib.parse.urlencode({"itemcount": 1, "publishedfileids[0]": mod_id}).encode("ascii")
        request = urllib.request.Request(
            "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/", data=body)
        with urllib.request.urlopen(request, timeout=30) as response:
            details = json.loads(response.read(1024 * 1024))
        item = details["response"]["publishedfiledetails"][0]
    if not isinstance(item, dict) or item.get("result") != 1 or str(item.get("publishedfileid")) != mod_id or item.get("consumer_app_id") != 322330:
        raise AgentError(u"Steam 无法提供模组 %s 的公开文件" % mod_id, code="download")
    url = item.get("file_url")
    if not url:
        return False
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or not (host.endswith(".steamusercontent.com") or
                                         host in ("steamuserimages-a.akamaihd.net", "steamusercontent-a.akamaihd.net")):
        raise AgentError(u"Steam 返回的模组文件地址无效", code="download")
    size = int(item.get("file_size") or 0)
    if not 0 < size <= 512 * 1024 ** 2:
        raise AgentError(u"Steam 返回的模组文件大小无效", code="download")
    root = os.path.join(dst_root(), "mods")
    os.makedirs(root, exist_ok=True)
    ctx.log(u"模组 %s：通过 Steam 官方文件地址补下载" % mod_id)
    with tempfile.TemporaryDirectory(prefix=".dst-workshop-", dir=root) as temporary:
        package = os.path.join(temporary, "mod.zip")
        with urllib.request.urlopen(url, timeout=60) as response, open(package, "wb") as output:
            written = 0
            while True:
                chunk = response.read(min(256 * 1024, size - written + 1))
                if not chunk:
                    break
                written += len(chunk)
                if written > size:
                    raise ValueError(u"模组下载大小与 Steam 记录不一致")
                output.write(chunk)
        if written != size:
            raise ValueError(u"模组文件下载不完整，请重试")
        with open(package, "rb") as handle:
            end = zipfile._EndRecData(handle)
        if end is None or end[zipfile._ECD_ENTRIES_TOTAL] > 10000 or end[zipfile._ECD_SIZE] > 4 * 1024 ** 2:
            raise ValueError(u"模组压缩包目录信息无效")
        stage = os.path.join(temporary, "content")
        entries, seen, total = [], set(), 0
        with zipfile.ZipFile(package) as archive:
            for member in archive.infolist():
                raw = member.orig_filename.replace("\\", "/")
                parts = tuple(part for part in raw.split("/") if part not in ("", "."))
                kind = stat.S_IFMT(member.external_attr >> 16)
                if (raw.startswith("/") or not parts or ".." in parts or "\x00" in raw or
                        any(":" in part for part in parts) or parts in seen or
                        kind not in (0, stat.S_IFREG, stat.S_IFDIR) or member.flag_bits & 1):
                    raise ValueError(u"模组压缩包包含无效路径或文件类型")
                seen.add(parts)
                total += member.file_size
                if total > 1024 ** 3:
                    raise ValueError(u"模组解压后的文件过大")
                entries.append((member, parts, member.file_size, member.is_dir()))
            extract_save_entries(archive, True, entries, stage)
        info = os.path.join(stage, "modinfo.lua")
        if not os.path.isfile(info) or not os.path.getsize(info):
            raise ValueError(u"模组压缩包缺少 modinfo.lua")
        target = os.path.join(root, "workshop-" + mod_id)
        if os.path.islink(target):
            raise ValueError(u"模组目录不能是符号链接")
        previous = target + ".pre-download-" + uuid.uuid4().hex
        existed = os.path.exists(target)
        if existed:
            os.rename(target, previous)
        try:
            os.rename(stage, target)
        except OSError:
            if existed:
                os.rename(previous, target)
            raise
    ctx.log(u"模组 %s：官方文件下载并校验完成" % mod_id)
    return True


@disk_operation
def op_mods_download(params, ctx):
    name = require_cluster(params)
    cwd, binary = server_binary()
    if not os.path.isdir(cwd):
        raise AgentError(u"未找到服务端程序，请先安装游戏", code="no_game")
    op_mods_sync_setup({"name": name, "keepOthers": True}, ctx)
    expected = set(mod_setup_ids(read_text(setup_file())))
    legacy_details = params.get("legacyDetails") or {}
    if not isinstance(legacy_details, dict):
        raise AgentError(u"模组文件信息无效", code="bad_params")
    results = []
    for shard in param_shards(params, name):
        ctx.step(u"下载 %s 所需模组" % SCREEN_LABEL[shard])
        command = [binary, "-only_update_server_mods", "-persistent_storage_root", home_dir(),
                   "-conf_dir", ".klei/" + PREFIX + name, "-cluster", "Cluster_1", "-shard", shard]
        code, output = ctx.run(command, cwd=cwd, timeout=1800)
        if code:
            raise AgentError(u"%s 模组下载失败：%s" % (SCREEN_LABEL[shard], output[-800:]), code="download")
        statuses = {mod_id: int(status) for status, mod_id in
                    re.findall(r"OnDownloadPublishedFile\s+\[(\d+)\]\s+(\d+)", output)}
        failed = {mod_id for mod_id, status in statuses.items() if status != 1}
        missing = {mod_id for mod_id in expected if not mod_download_installed(mod_id, shard)}
        recovered, errors = set(), []
        for mod_id in sorted(failed | missing, key=int):
            try:
                if download_legacy_mod(mod_id, ctx, legacy_details.get(mod_id)):
                    recovered.add(mod_id)
            except (AgentError, OSError, ValueError, KeyError, IndexError, RuntimeError, zipfile.BadZipFile) as exc:
                errors.append(u"%s：%s" % (mod_id, str(exc)))
        remaining = (failed | missing) - recovered
        timed_out = "DownloadServerMods timed out" in output
        if remaining or (timed_out and not recovered):
            ids = ", ".join(sorted(remaining, key=int))
            reason = u"Steam 下载超时，请检查服务器到 Steam 的网络后重试" if timed_out or 16 in statuses.values() else u"Steam 未能完成模组下载"
            detail = u"；".join(errors)
            raise AgentError(u"%s：%s%s%s" % (SCREEN_LABEL[shard], reason,
                             u"（模组 ID：%s）" % ids if ids else "", u"；" + detail if detail else ""), code="download")
        results.append({"shard": shard, "code": code})
    return {"results": results}


def op_mods_deleteFiles(params, ctx):
    mod_id = str(params.get("id") or "")
    if not re.match(r"^[1-9]\d*$", mod_id) or params.get("confirm") != mod_id:
        raise AgentError(u"请确认删除的模组 ID", code="confirmation")
    if any(is_running(name, shard) for name in cluster_names() for shard in default_shards(name)):
        raise AgentError(u"请先关闭所有房间，再删除共享的模组文件", code="running")
    paths = set(os.path.dirname(path) for path in modinfo_paths(mod_id))
    for path in paths:
        shutil.rmtree(path)
    return {"removed": len(paths)}


def op_mods_repair(params, ctx):
    name = require_cluster(params)
    op_mods_deleteFiles(params, ctx)
    return op_mods_download({"name": name, "legacyDetails": params.get("legacyDetails") or {}}, ctx)


def op_mods_clear_files(params, ctx):
    if any(cluster_info(name)["running"] for name in cluster_names()):
        raise AgentError(u"请先关闭所有房间再清空模组文件", code="running")
    paths = glob.glob(os.path.join(dst_root(), "mods", "workshop-*"))
    paths += glob.glob(os.path.join(dst_root(), "ugc_mods", "*", "*", "content", "322330", "*"))
    paths += glob.glob(os.path.join(home_dir(), "Steam", "steamapps", "workshop", "content", "322330", "*"))
    removed = 0
    for path in paths:
        if os.path.isdir(path):
            shutil.rmtree(path)
            removed += 1
    ctx.log(u"已清空模组本体文件 %d 个，下载清单保留" % removed)
    return {"removed": removed}


def op_system_screens(params, ctx):
    return {"sessions": screen_sessions_cached(ttl=0)}


def op_settings_get(params, ctx):
    data = load_settings()
    data.setdefault("bits", 64 if os.path.exists(os.path.join(dst_root(), "bin64")) else 32)
    data.setdefault("beta", False)
    return {"settings": data}


def op_settings_set(params, ctx):
    data = load_settings()
    patch = params.get("settings") or {}
    if "bits" in patch:
        bits = int(patch["bits"])
        if bits not in (32, 64):
            raise AgentError(u"位数只能是 32 或 64", code="bad_bits")
        data["bits"] = bits
    if "beta" in patch:
        data["beta"] = bool(patch["beta"])
    save_settings(data)
    ctx.log(u"运行设置已保存：%s" % json.dumps(data, ensure_ascii=False))
    return {"settings": data}


# --------------------------------------------------------------------------
# 操作实现：控制台与玩家
# --------------------------------------------------------------------------
def op_console_exec(params, ctx):
    name = require_cluster(params)
    command = str(params.get("command") or "").strip()
    if not command:
        raise AgentError(u"命令不能为空", code="bad_command")
    results = []
    for shard in param_shards(params, name):
        if not is_running(name, shard):
            results.append({"shard": shard, "ok": False, "message": u"未在运行"})
            continue
        code, output = stuff(name, shard, command)
        results.append({"shard": shard, "ok": code == 0, "message": output})
        ctx.log(u"%s > %s" % (SCREEN_LABEL[shard], command))
    return {"results": results}


def op_console_log(params, ctx):
    name = require_cluster(params)
    lines = int(params.get("lines") or 400)
    result = {}
    for shard in param_shards(params, name):
        chat = bool(params.get("chat"))
        path = log_path(name, shard, chat=chat)
        result[shard] = {"path": path, "lines": tail_lines(path, lines), "size": file_offset(path)}
    return {"name": name, "logs": result}


def op_players_list(params, ctx):
    name = require_cluster(params)
    states = {shard: shard_process(name, shard) for shard in default_shards(name)}
    data = online_players(name, states, force=bool(params.get("refresh")))
    admins = set(read_player_lists(name)["adminlist"])
    players = [dict(player, adminConfigured=player["klei"] in admins) for player in data["players"]]
    return dict(data, players=players, name=name, count=data["playerCount"], running=any(states.values()))


PLAYER_MODERATION_LOCK = threading.Lock()
PLAYER_MODERATION_RECEIPT_TIMEOUT = 5
PLAYER_MODERATION_VERIFY_TIMEOUT = 6


def moderate_player_in_world(name, shard, userid, action):
    path = log_path(name, shard)
    marker = "__DSTP_MODERATE_" + uuid.uuid4().hex + ":"
    try:
        info = os.stat(path)
    except OSError:
        raise AgentError(u"无法读取%s日志，未发送玩家操作" % SCREEN_LABEL[shard], code="moderation_failed")
    identity, offset, buffer = (info.st_dev, info.st_ino), info.st_size, b""
    method = "Kick" if action == "kick" else "Ban"
    command = ('local ok,e=pcall(function() local result=TheNet:%s(%s) '
               'if result==false then error("game rejected player operation") end end) '
               'print(%s..require("json").encode({ok=ok,error=not ok and tostring(e) or nil}))'
               % (method, lua_string(userid), lua_string(marker)))
    code, _output = stuff(name, shard, command)
    if code:
        raise AgentError(u"%s控制台发送失败" % SCREEN_LABEL[shard], code="moderation_failed")
    deadline = time.monotonic() + PLAYER_MODERATION_RECEIPT_TIMEOUT
    while time.monotonic() < deadline:
        try:
            info = os.stat(path)
            current = (info.st_dev, info.st_ino)
            if current != identity or info.st_size < offset:
                identity, offset, buffer = current, 0, b""
            with open(path, "rb") as handle:
                handle.seek(offset)
                chunk = handle.read(131072)
            offset += len(chunk)
            lines = (buffer + chunk).split(b"\n")
            buffer = lines.pop()[-131072:]
            for raw in lines:
                line = ONLINE_LOG_PREFIX.sub("", raw.decode("utf-8", "replace").strip())
                if not line.startswith(marker):
                    continue
                receipt = json.loads(line[len(marker):])
                if receipt.get("ok") is not True:
                    raise AgentError(u"%s游戏拒绝操作：%s" % (SCREEN_LABEL[shard], receipt.get("error") or u"未知错误"), code="moderation_failed")
                return True
        except (OSError, ValueError, AttributeError):
            raise AgentError(u"%s操作回执无法读取" % SCREEN_LABEL[shard], code="moderation_failed")
        time.sleep(.05)
    raise AgentError(u"%s游戏未确认执行，请检查控制台或游戏状态" % SCREEN_LABEL[shard], code="moderation_timeout")


def persist_player_ban(name, userid, previous):
    # 游戏原生 Ban 也可能写名单。合并操作前的名单，保留其他手工封禁项。
    with CONFIG_WRITE_LOCK, player_lists_lock(name):
        current = read_player_lists(name)["blocklist"]
        merged = list(dict.fromkeys(previous + current + [userid]))
        if merged != current:
            write_player_lists(name, {"blocklist": merged})


def op_players_moderate(params, ctx):
    name = require_cluster(params)
    userid = str(params.get("klei") or "").strip()
    action = params.get("action")
    if not PLAYER_ID_RE.match(userid) or action not in ("kick", "ban"):
        raise AgentError(u"玩家 ID 或操作无效", code="bad_player")
    if not PLAYER_MODERATION_LOCK.acquire(False):
        raise AgentError(u"正在处理玩家操作，请等待完成", code="busy")
    try:
        states = {shard: shard_process(name, shard) for shard in default_shards(name)}
        running = [shard for shard in SHARDS if states.get(shard)]
        snapshot = online_players(name, states, force=True)
        player = next((p for p in snapshot["players"] if p["klei"] == userid), None)
        if action == "kick" and not snapshot["playersAvailable"]:
            raise AgentError(u"暂时无法确认玩家在线状态，未发送踢出指令，请刷新后重试", code="players_unavailable")
        if action == "kick" and player is None:
            return {"status": "done", "action": action, "klei": userid, "disconnected": True, "message": u"玩家已离线"}
        previous = read_player_lists(name)["blocklist"] if action == "ban" else []
        if not running:
            if action == "ban":
                persist_player_ban(name, userid, previous)
            return {"status": "done", "action": action, "klei": userid, "disconnected": True,
                    "message": u"已加入黑名单；房间下次启动时生效" if action == "ban" else u"玩家已离线"}
        preferred = player.get("shards", []) if player else []
        targets = [s for s in running if s in preferred] + [s for s in running if s not in preferred]
        acknowledged, errors = [], []
        for shard in targets:
            try:
                moderate_player_in_world(name, shard, userid, action)
                acknowledged.append(shard)
            except AgentError as exc:
                errors.append(exc.message)
        if not acknowledged:
            raise AgentError(u"操作未获游戏确认：%s" % u"；".join(errors), code="moderation_failed")
        disconnected = None
        deadline = time.monotonic() + PLAYER_MODERATION_VERIFY_TIMEOUT
        while time.monotonic() < deadline:
            snapshot = online_players(name, force=True)
            if snapshot["playersAvailable"]:
                disconnected = not any(p["klei"] == userid for p in snapshot["players"])
                if disconnected:
                    break
            time.sleep(.3)
        if action == "ban":
            try:
                persist_player_ban(name, userid, previous)
            except (OSError, AgentError) as exc:
                raise AgentError(u"游戏已收到封禁操作，但黑名单保存失败：%s" % str(exc), code="ban_persist_failed")
        complete = disconnected is True and (action == "kick" or not errors)
        message = (u"玩家已踢出" if action == "kick" else u"已封禁并确认玩家离线") if complete else (
            u"玩家已离线，但部分世界未确认即时封禁" if disconnected is True else
            u"游戏已收到操作，但玩家仍在线；请查看服务端日志" if disconnected is False else
            u"游戏已收到操作，暂时无法确认玩家是否离线，请刷新检查")
        if action == "ban" and not complete:
            message = u"黑名单已保存；" + message
        if errors and not complete:
            message += u"；" + u"；".join(errors)
        ctx.log(u"%s：%s" % (userid, message))
        return {"status": "done" if complete else "unconfirmed", "action": action, "klei": userid,
                "disconnected": disconnected, "acknowledged": acknowledged, "message": message}
    finally:
        PLAYER_MODERATION_LOCK.release()


def op_announce_send(params, ctx):
    name = require_cluster(params)
    text = str(params.get("text") or "").strip()
    if not text:
        raise AgentError(u"公告内容不能为空", code="bad_text")
    sent = []
    for shard in param_shards(params, name):
        if is_running(name, shard):
            stuff(name, shard, "c_announce(%s)" % lua_string(text))
            sent.append(shard)
    if not sent:
        raise AgentError(u"没有正在运行的世界", code="not_running")
    ctx.log(u"公告已发送：%s" % text)
    return {"sent": sent}


def op_server_status(params, ctx):
    name = require_cluster(params)
    return {"name": name, "status": cluster_info(name)}


def room_progress(params, ctx, stage, message, shard=None):
    ctx.emit({"event": "server.progress", "requestId": params.get("requestId"),
              "name": params.get("name"), "stage": stage, "message": message, "shard": shard})


@server_operation
def op_server_start(params, ctx):
    name = require_cluster(params)
    ensure_cluster_files(name, ctx)
    options = params.get("options") or {}
    shards = param_shards(params, name)
    room_progress(params, ctx, "preparing", u"正在检查启动配置")
    running = [shard for shard in shards if is_running(name, shard)]
    if len(running) == len(shards) and not options.get("restartIfRunning", False):
        room_progress(params, ctx, "ready", u"所选世界已经运行，无需重复启动")
        return {"name": name, "results": [{"shard": shard, "state": "ok", "message": u"已运行，跳过重复启动"} for shard in shards], "status": cluster_info(name)}
    for shard in shards:
        if shard not in running or options.get("restartIfRunning", False):
            prepare_world_settings(name, shard, ctx)
    if not read_text(os.path.join(cluster_dir(name), "cluster_token.txt")).strip():
        ctx.log(u"[警告] 未设置集群令牌，公网房间可能无法上架")
    if options.get("downloadMods"):
        room_progress(params, ctx, "mods", u"正在下载／更新模组")
        try:
            op_mods_download({"name": name, "shards": shards, "legacyDetails": params.get("legacyDetails") or {}}, ctx)
        except AgentError as exc:
            missing = []
            for shard in shards:
                entries, error = read_mod_entries(name, shard)
                if error:
                    raise AgentError(u"%s 模组配置无效：%s" % (SCREEN_LABEL[shard], error), code="parse")
                missing.extend(mod_id for mod_id, entry in entries.items()
                               if mod_enabled_state(entry) is not False and not mod_download_installed(mod_id, shard))
            if missing:
                raise AgentError(u"已启用的模组尚未下载，已取消启动（%s）：%s" %
                                 (", ".join(sorted(set(missing), key=int)), exc.message), code="download")
            ctx.log(u"[警告] 模组下载失败：%s" % exc.message)
    if options.get("updateGame"):
        room_progress(params, ctx, "game", u"正在检查／更新游戏服务端")
        try:
            op_game_update({"force": False}, ctx)
        except AgentError as exc:
            ctx.log(u"[警告] 跳过游戏更新：%s" % exc.message)
    results = []
    for shard in shards:
        if is_running(name, shard):
            if options.get("restartIfRunning", False):
                room_progress(params, ctx, "stopping", u"正在保存并关闭 %s" % SCREEN_LABEL[shard], shard)
                require_stopped([stop_shard(name, shard, ctx, save=True, announce=options.get("announce"))])
            else:
                results.append({"shard": shard, "state": "ok", "message": u"已运行，跳过重复启动"})
                continue
        room_progress(params, ctx, "starting", u"正在启动 %s，等待世界就绪" % SCREEN_LABEL[shard], shard)
        results.append(start_shard(name, shard, ctx, wait=int(options.get("wait") or 90)))
        room_progress(params, ctx, "world-result", results[-1]["message"], shard)
    room_progress(params, ctx, "failed" if any(item["state"] == "fail" for item in results) else "ready",
                  u"部分世界启动失败，请查看日志" if any(item["state"] == "fail" for item in results) else u"启动流程完成")
    return {"name": name, "results": results, "status": cluster_info(name)}


@server_operation
def op_server_stop(params, ctx):
    name = require_cluster(params)
    shards = param_shards(params, name)
    announce = params.get("announce")
    if announce is None:
        announce = u"服主：服务器将在 5 秒后关闭并保存进度"
    results = []
    for shard in reversed(shards):
        room_progress(params, ctx, "stopping", u"正在保存并关闭 %s" % SCREEN_LABEL[shard], shard)
        results.append(stop_shard(name, shard, ctx, save=params.get("save", True),
                                  announce=announce if params.get("save", True) else None))
        room_progress(params, ctx, "world-result", results[-1].get("message", u"世界已关闭"), shard)
    if params.get("stopAutomation"):
        for session in screen_sessions():
            if session["name"].startswith("Automation"):
                run(["screen", "-X", "-S", session["name"], "quit"], timeout=15)
                ctx.log(u"已关闭自动化进程 %s" % session["name"])
    room_progress(params, ctx, "failed" if any(item.get("stopped") is False for item in results) else "ready",
                  u"部分世界未能关闭，请查看具体原因" if any(item.get("stopped") is False for item in results) else u"关闭流程完成")
    return {"name": name, "results": results, "status": cluster_info(name)}


@server_operation
def op_server_restart(params, ctx):
    name = require_cluster(params)
    shards = param_shards(params, name)
    stopped = op_server_stop({"name": name, "shards": shards, "announce": params.get("announce"), "requestId": params.get("requestId")}, ctx)
    if any(item.get("stopped") is False for item in stopped.get("results", [])):
        raise AgentError(u"部分世界未能关闭，已取消重启，请查看日志", code="stop_failed")
    return op_server_start({"name": name, "shards": shards,
                            "options": {"restartIfRunning": False}, "requestId": params.get("requestId")}, ctx)


SAVE_COMPLETION_TIMEOUT = 90


def save_cluster_and_wait(name, ctx):
    running = [shard for shard in default_shards(name) if is_running(name, shard)]
    if not running:
        raise AgentError(u"房间未运行，无法手动保存；可直接备份最近一次已保存的存档", code="not_running")
    requests = {}
    for shard in running:
        path = log_path(name, shard)
        try:
            info = os.stat(path)
        except OSError:
            raise AgentError(u"无法读取 %s 保存结果，请检查游戏日志" % SCREEN_LABEL[shard], code="save_failed")
        requests[shard] = {"path": path, "inode": (info.st_dev, info.st_ino), "offset": info.st_size,
                           "buffer": b"", "marker": "__DSTP_SAVED_" + uuid.uuid4().hex + ":"}
    for shard, request in requests.items():
        # 游戏原生保存回调在世界、玩家、索引与时间文件写入完成后触发。
        command = ('local ok=pcall(function() assert(TheWorld and TheWorld.ismastersim and ShardGameIndex) '
                   'ShardGameIndex:SaveCurrent(function() print(%s.."done") end) end) '
                   'if not ok then print(%s.."error") end') % (lua_string(request["marker"]), lua_string(request["marker"]))
        code, _output = stuff(name, shard, command)
        if code:
            raise AgentError(u"无法发送 %s 保存指令" % SCREEN_LABEL[shard], code="save_failed")
        ctx.log(u"%s：正在保存，等待存档写入完成" % SCREEN_LABEL[shard])
    deadline = time.monotonic() + SAVE_COMPLETION_TIMEOUT
    completed = []
    while requests and time.monotonic() < deadline:
        for shard, request in list(requests.items()):
            try:
                info = os.stat(request["path"])
                identity = (info.st_dev, info.st_ino)
                if identity != request["inode"] or info.st_size < request["offset"]:
                    request.update(inode=identity, offset=0, buffer=b"")
                with open(request["path"], "rb") as handle:
                    handle.seek(request["offset"])
                    chunk = handle.read(131072)
                request["offset"] += len(chunk)
                lines = (request["buffer"] + chunk).split(b"\n")
                request["buffer"] = lines.pop()[-131072:]
                for raw in lines:
                    line = ONLINE_LOG_PREFIX.sub("", raw.decode("utf-8", "replace").strip())
                    if line.startswith(request["marker"]):
                        if line != request["marker"] + "done":
                            raise AgentError(u"%s 保存失败，未创建备份" % SCREEN_LABEL[shard], code="save_failed")
                        completed.append({"shard": shard, "ok": True})
                        del requests[shard]
                        ctx.log(u"%s：保存完成" % SCREEN_LABEL[shard])
                        break
            except OSError:
                raise AgentError(u"无法确认 %s 保存完成，未创建备份" % SCREEN_LABEL[shard], code="save_failed")
        if requests:
            time.sleep(.1)
    if requests:
        raise AgentError(u"等待保存完成超时（%s），未创建备份，请检查日志" % u"、".join(SCREEN_LABEL[s] for s in requests), code="save_timeout")
    return {"results": completed, "saved": True}


@disk_operation
def op_server_save(params, ctx):
    name = require_cluster(params)
    if params.get("wait"):
        return save_cluster_and_wait(name, ctx)
    results = []
    for shard in param_shards(params, name):
        if is_running(name, shard):
            stuff(name, shard, "c_save()")
            results.append({"shard": shard, "ok": True})
            ctx.log(u"%s：已发送保存指令" % SCREEN_LABEL[shard])
        else:
            results.append({"shard": shard, "ok": False})
    return {"results": results}


# --------------------------------------------------------------------------
# 操作实现：备份与回档
# --------------------------------------------------------------------------
def backup_world_day(name):
    """读取世界快照元数据，不执行 Lua，也不把玩家快照当成世界天数。"""
    has_save = False
    for shard in SHARDS:
        paths = [path for path in glob.glob(os.path.join(shard_dir(name, shard), "save", "session", "*", "*"))
                 if re.fullmatch(r"\d+(?:\.meta|\.zip)?", os.path.basename(path)) and os.path.isfile(path)]
        has_save = has_save or bool(paths)
        metas = [path for path in paths if path.endswith(".meta")]
        if not metas:
            continue
        try:
            with open(max(metas, key=mtime), "rb") as handle:
                text = handle.read(65537)
            if len(text) > 65536:
                continue
            data = parse_level_override(text.decode("utf-8").rstrip("\x00\r\n "))
            clock = data["extra"].get("clock", {}).get("__raw__", "")
            if not clock.startswith("{") or not clock.endswith("}"):
                continue
            cycles = parse_lua_value(dict(split_lua_pairs(clock[1:-1])).get("cycles", ""))
            if type(cycles) is int and 0 <= cycles < 1000000000:
                return cycles + 1, "saved"
        except (OSError, UnicodeError, ValueError):
            pass
    return None, "unknown" if has_save else "new"


def clean_backup_name(text):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", text).strip(" .")
    if re.match(r"(?i:^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$))", text):
        text = "_" + text
    # 留出压缩包扩展名、重名序号的空间，兼容 Linux 与 Windows 文件系统。
    return text.encode("utf-8")[:180].decode("utf-8", "ignore").rstrip(" .") or u"存档"


def default_backup_name(name):
    display_name = load_ini(os.path.join(cluster_dir(name), "cluster.ini")).get("NETWORK", "cluster_name") or (u"存档位 " + name)
    day, state = backup_world_day(name)
    date = datetime.now().strftime("%Y-%m-%d")
    day_text = u"%d天" % day if day is not None else (u"未生成" if state == "new" else u"天数未知")
    return {"fileName": "%s-%s-%s" % (clean_backup_name(display_name), date, day_text),
            "day": day, "dayState": state, "date": date}


def validate_backup_name(value):
    if not isinstance(value, str):
        raise AgentError(u"请填写备份文件命名", code="bad_file")
    value = value.strip()
    if value.lower().endswith(".tar.gz"):
        value = value[:-7]
    if (not value or value != value.strip(" .") or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', value)
            or len(value.encode("utf-8")) > 220
            or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", value)
            or re.fullmatch(r"DST_.+_uploaded-[a-f0-9]{8}_\d{8}-\d{6}", value)):
        raise AgentError(u"备份文件名不合法：请勿使用路径、特殊字符或过长名称", code="bad_file")
    return value


def op_backups_defaultName(params, ctx):
    return default_backup_name(require_cluster(params))


def backup_save_signature(name):
    result = []
    for shard in SHARDS:
        root = os.path.join(shard_dir(name, shard), "save")
        for current, _dirs, files in os.walk(root):
            for filename in sorted(files):
                path = os.path.join(current, filename)
                info = os.stat(path)
                result.append((path, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return sorted(result)


def backup_cluster(name, ctx, tag="manual", file_name=None, check_saves=False):
    source = os.path.join(klei_dir(), PREFIX + name)
    if not os.path.isdir(source):
        raise AgentError(u"存档位不存在：%s" % name, code="not_found")
    if not os.path.isdir(backups_dir()):
        os.makedirs(backups_dir())
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_tag = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fa5]", "", str(tag)) or "manual"
    base = validate_backup_name(file_name) if file_name is not None else "%s%s_%s_%s" % (PREFIX, name, safe_tag, stamp)
    filename = base + ".tar.gz"
    target = os.path.join(backups_dir(), filename)
    index = 2
    while os.path.lexists(target):
        filename = "%s (%d).tar.gz" % (base, index)
        target = os.path.join(backups_dir(), filename)
        index += 1
    counter = {"files": 0}

    def filter_func(info):
        counter["files"] += 1
        if counter["files"] % 500 == 0:
            ctx.log(u"已打包 %d 个文件..." % counter["files"])
        return info

    descriptor, temporary = tempfile.mkstemp(prefix=".dst-backup-", suffix=".part", dir=backups_dir())
    os.close(descriptor)
    try:
        signature = backup_save_signature(name) if check_saves else None
        with tarfile.open(temporary, "w:gz", format=tarfile.PAX_FORMAT,
                          pax_headers={"dst-panel.cluster": name, "dst-panel.tag": safe_tag}) as tar:
            tar.add(source, arcname=os.path.basename(source), filter=filter_func)
        if check_saves and signature != backup_save_signature(name):
            raise AgentError(u"打包期间存档发生变化，未生成备份文件，请稍后重试", code="save_changed")
        while True:
            try:
                os.link(temporary, target)
                break
            except FileExistsError:
                filename = "%s (%d).tar.gz" % (base, index)
                target = os.path.join(backups_dir(), filename)
                index += 1
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    size = os.path.getsize(target)
    ctx.log(u"备份完成：%s（%s，%d 个文件）" % (filename, human_size(size), counter["files"]))
    return {"file": filename, "path": target, "sizeBytes": size, "cluster": name, "tag": safe_tag}


MAX_UPLOAD_BYTES = 8 * 1024 ** 3
MAX_UNPACK_BYTES = 32 * 1024 ** 3
UPLOAD_TICKETS = {}
UPLOAD_TICKETS_LOCK = threading.RLock()


@contextmanager
def open_save_archive(path):
    archive = None
    try:
        zipped = zipfile.is_zipfile(path)
        if zipped:
            # 先读取 ZIP 尾部目录摘要，避免 ZipFile 在文件数校验前分配海量元数据。
            with open(path, "rb") as handle:
                end = zipfile._EndRecData(handle)
            if end is None or end[zipfile._ECD_ENTRIES_TOTAL] > 200000 or end[zipfile._ECD_SIZE] > 8 * 1024 ** 2:
                raise ValueError(u"压缩包目录信息过大")
        archive = zipfile.ZipFile(path) if zipped else tarfile.open(path, "r:*")
        members = archive.infolist() if zipped else archive
        entries = []
        scanned = 0
        for index, member in enumerate(members):
            if index >= 200000: raise ValueError(u"压缩包文件过多")
            raw = member.orig_filename if zipped else member.name
            normalized = raw.replace("\\", "/")
            parts = tuple(part for part in normalized.split("/") if part not in ("", "."))
            if normalized.startswith("/") or ".." in parts or "\x00" in raw or any(":" in part for part in parts):
                raise ValueError(u"压缩包包含不安全路径")
            directory = member.is_dir() if zipped else member.isdir()
            if zipped:
                kind = stat.S_IFMT(member.external_attr >> 16)
                if kind not in (0, stat.S_IFREG, stat.S_IFDIR) or member.flag_bits & 1:
                    raise ValueError(u"不支持链接、特殊文件或加密压缩包")
                size = member.file_size
            else:
                if not (member.isfile() or directory):
                    raise ValueError(u"压缩包不能包含符号链接、硬链接或特殊文件")
                size = member.size
            scanned += size
            if size < 0 or scanned > MAX_UNPACK_BYTES:
                raise ValueError(u"解压后不能超过 32 GiB")
            if not parts or any(part == "__MACOSX" or part == ".DS_Store" or part.startswith("._") for part in parts):
                continue
            entries.append((member, parts, size, directory))
        roots = set()
        for _member, parts, _size, directory in entries:
            for i, part in enumerate(parts):
                if part in SHARDS and not directory and len(parts) > i + 1:
                    roots.add(parts[:i]); break
        if len(roots) != 1:
            raise ValueError(u"请上传只包含一个存档的压缩包，内含 Master 或 Caves 世界目录")
        prefix = next(iter(roots))
        selected, paths, total = [], set(), 0
        for member, parts, size, directory in entries:
            if parts[:len(prefix)] != prefix or len(parts) <= len(prefix):
                continue
            relative = parts[len(prefix):]
            if relative in paths:
                raise ValueError(u"压缩包包含重复文件路径")
            paths.add(relative)
            if size < 0:
                raise ValueError(u"压缩包文件大小不正确")
            total += size
            if total > MAX_UNPACK_BYTES:
                raise ValueError(u"解压后不能超过 32 GiB")
            selected.append((member, relative, size, directory))
        # 文件不能同时作为另一项的父目录，避免提取到一半才发现结构冲突。
        files = {parts for _m, parts, _s, directory in selected if not directory}
        if any(parts[:i] in files for parts in paths for i in range(1, len(parts))):
            raise ValueError(u"压缩包目录结构冲突")
        summary = {"fileCount": len(files), "expandedBytes": total,
                   "shards": [shard for shard in SHARDS if any(parts[0] == shard for parts in files)]}
        yield archive, zipped, selected, summary
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, RuntimeError) as exc:
        raise AgentError(u"无法读取存档包：%s" % exc, code="bad_archive")
    finally:
        if archive is not None:
            archive.close()


def checked_backup(filename):
    if not isinstance(filename, str) or os.path.basename(filename) != filename or "\\" in filename:
        raise AgentError(u"备份文件名不合法", code="bad_file")
    item = next((item for item in list_backup_files() if item["file"] == filename), None)
    if not item or not stat.S_ISREG(os.lstat(item["path"]).st_mode):
        raise AgentError(u"找不到该备份文件", code="not_found")
    return item


def extract_save_entries(archive, zipped, entries, destination):
    for member, parts, size, directory in entries:
        path = os.path.join(destination, *parts)
        if directory:
            os.makedirs(path, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        reader = archive.open(member) if zipped else archive.extractfile(member)
        written = 0
        with reader, open(path, "xb") as output:
            while True:
                chunk = reader.read(min(1024 * 1024, size - written + 1))
                if not chunk:
                    break
                written += len(chunk)
                if written > size:
                    raise AgentError(u"压缩包文件大小与目录记录不一致", code="bad_archive")
                output.write(chunk)
        if written != size:
            raise AgentError(u"存档包文件不完整", code="bad_archive")
        os.chmod(path, 0o600)


def validate_imported_progress(entries):
    files = {parts: size for _member, parts, size, directory in entries if not directory}
    saved = {}
    for shard in SHARDS:
        snapshots = [parts for parts, size in files.items() if len(parts) == 5 and
                     parts[:3] == (shard, "save", "session") and size > 0 and
                     re.fullmatch(r"\d+(?:\.zip)?", parts[-1])]
        if snapshots and files.get((shard, "save", "shardindex"), 0) <= 0:
            raise AgentError(u"%s缺少 save/shardindex，无法定位原世界；请上传完整存档，避免生成新世界" % SCREEN_LABEL[shard], code="incomplete_save")
        saved[shard] = len(snapshots)
    if not saved["Master"]:
        raise AgentError(u"压缩包未包含完整的地面游戏进度，请上传含 Master/save/session 和 save/shardindex 的完整存档", code="incomplete_save")
    return saved


def strict_config_text(path):
    try:
        with open(path, "rb") as handle:
            return handle.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AgentError(u"%s 不是有效 UTF-8 配置，请转换编码后上传" % os.path.basename(path), code="bad_archive")


def prepare_imported_settings(base, shards, label, ctx):
    warnings, changes = [], []
    cluster_path = os.path.join(base, "cluster.ini")
    if not os.path.isfile(cluster_path):
        write_atomic(cluster_path, CLUSTER_INI_TEMPLATE.format(name=label))
        ini = load_ini(cluster_path)
        ini.apply_patch({"SHARD.cluster_key": uuid.uuid4().hex})
        save_ini(cluster_path, ini)
        warnings.append(u"包内未包含 cluster.ini，已补齐基础房间配置")
    cluster = Ini.parse(strict_config_text(cluster_path))
    taken = used_ports()

    def port(ini, key, default, filename):
        original = ini.get(*key.split(".", 1))
        try:
            value = int(original)
            valid = 1 <= value <= 65535
        except (TypeError, ValueError):
            value, valid = default, False
        if not valid or value in taken:
            candidate = value if valid else default
            for offset in range(65536 - 1024):
                value = (max(candidate, 1024) - 1024 + offset) % (65536 - 1024) + 1024
                if value not in taken:
                    break
            else:
                raise AgentError(u"没有可分配的服务器端口", code="no_port")
            ini.apply_patch({key: value})
            changes.append({"file": filename, "field": key, "previous": original, "value": value})
        taken.add(value)
        return value

    master_port = port(cluster, "SHARD.master_port", 10888, "cluster.ini")
    if any(item["file"] == "cluster.ini" for item in changes):
        save_ini(cluster_path, cluster)
    for shard in shards:
        world = os.path.join(base, shard)
        path = os.path.join(world, "server.ini")
        if not os.path.isfile(path):
            template = MASTER_INI_TEMPLATE if shard == "Master" else CAVES_INI_TEMPLATE
            write_atomic(path, template.format(port=10999 if shard == "Master" else 10998))
            warnings.append(u"包内未包含 %s/server.ini，已补齐运行配置" % shard)
        ini = Ini.parse(strict_config_text(path))
        before = ini.dump()
        port(ini, "NETWORK.server_port", 10999 if shard == "Master" else 10998, shard + "/server.ini")
        port(ini, "STEAM.master_server_port", 27016 if shard == "Master" else 27017, shard + "/server.ini")
        port(ini, "STEAM.authentication_port", 8766 if shard == "Master" else 8767, shard + "/server.ini")
        if ini.get("SHARD", "master_port") is not None:
            ini.apply_patch({"SHARD.master_port": master_port})
        if ini.dump() != before:
            save_ini(path, ini)
        for filename in ("leveldataoverride.lua", "worldgenoverride.lua", "modoverrides.lua"):
            config = os.path.join(world, filename)
            if os.path.isfile(config):
                if filename == "modoverrides.lua":
                    # Lua 字符串可包含非 UTF-8 字节，某些模组用这些字节作配置键。
                    # 校验原始字节并原样保留，不能转码或用替换字符破坏键名。
                    with open(config, "rb") as handle:
                        raw = handle.read()
                    validate_lua(raw)
                    parse_mod_entries(raw.decode("latin1"))
                else:
                    validate_lua(world_override_source(strict_config_text(config)))
        if not os.path.exists(os.path.join(world, "modoverrides.lua")):
            write_atomic(os.path.join(world, "modoverrides.lua"), "return {}\n")
            warnings.append(u"包内未包含 %s/modoverrides.lua，启动前请检查原存档是否使用模组" % shard)
        if not any(os.path.isfile(os.path.join(world, filename)) for filename in ("leveldataoverride.lua", "worldgenoverride.lua")):
            warnings.append(u"包内未包含 %s 的独立世界配置，未新增默认预设，启动前请检查世界设置" % shard)
        prepare_world_settings("import", shard, ctx, base=world)
    for filename in ("cluster_token.txt", "adminlist.txt", "whitelist.txt", "blocklist.txt"):
        path = os.path.join(base, filename)
        if not os.path.exists(path):
            write_atomic(path, "")
    if not read_text(os.path.join(base, "cluster_token.txt")).strip():
        warnings.append(u"包内未包含可用令牌，公开开服前请填写 Klei 集群令牌")
    return {"displayName": cluster.get("NETWORK", "cluster_name") or label,
            "warnings": warnings, "portChanges": changes}


def import_new_save(path, ctx, source_name=None):
    os.makedirs(klei_dir(), mode=0o700, exist_ok=True)
    stage, destination = None, None
    installed = False
    try:
        with open_save_archive(path) as (archive, zipped, entries, summary):
            progress = validate_imported_progress(entries)
            if shutil.disk_usage(klei_dir()).free < summary["expandedBytes"] + 32 * 1024 ** 2:
                raise AgentError(u"服务器磁盘空间不足，无法导入完整存档", code="disk_full")
            stage = tempfile.mkdtemp(prefix=".dst-import-", dir=klei_dir())
            restored = os.path.join(stage, "Cluster_1")
            os.mkdir(restored)
            extract_save_entries(archive, zipped, entries, restored)
        label = os.path.basename(str(source_name or "导入的存档").replace("\\", "/"))
        label = re.sub(r"\.(?:zip|tar\.gz|tgz)$", "", label, flags=re.I)[:80] or u"导入的存档"
        label = re.sub(r"[\r\n\x00]", " ", label)
        settings = prepare_imported_settings(restored, summary["shards"], label, ctx)
        for number in range(1, 1000000):
            name = str(number)
            candidate = os.path.join(klei_dir(), PREFIX + name)
            try:
                os.mkdir(candidate, 0o700)
                destination = candidate
                break
            except FileExistsError:
                continue
        else:
            raise AgentError(u"没有可用的存档位编号", code="no_slot")
        os.rename(restored, os.path.join(destination, "Cluster_1"))
        installed = True
        _SIZE_CACHE.pop(cluster_dir(name), None)
        ONLINE_PLAYER_CACHE.pop(cluster_dir(name), None)
        ctx.log(u"已导入为新存档位 %s：%s；保留原房间、世界、模组和游戏进度，房间尚未启动" % (name, settings["displayName"]))
        return dict(summary, cluster=name, path=destination, savedSnapshots=progress, **settings)
    except OSError as exc:
        raise AgentError(u"无法安装导入存档，现有房间未更改：%s" % exc, code="import_failed")
    finally:
        if stage and os.path.isdir(stage):
            shutil.rmtree(stage)
        if destination and not installed:
            try:
                os.rmdir(destination)
            except OSError:
                pass


@disk_operation
def op_backups_import(params, ctx):
    item = checked_backup(params.get("file"))
    return dict(import_new_save(item["path"], ctx, item["file"]), sourceFile=item["file"])


def op_backups_uploadPrepare(params, ctx):
    create_new = params.get("createNew") is True or not params.get("name")
    name = None if create_new else require_cluster(params)
    size = params.get("sizeBytes")
    extension = params.get("extension")
    if type(size) is not int or not 0 < size <= MAX_UPLOAD_BYTES or extension not in (".zip", ".tar.gz"):
        raise AgentError(u"请选择不超过 8 GiB 的 ZIP 或 TAR.GZ 存档包", code="bad_archive")
    root = os.path.join(panel_dir(), "uploads")
    os.makedirs(root, mode=0o700, exist_ok=True)
    if shutil.disk_usage(root).free < size + 32 * 1024 ** 2:
        raise AgentError(u"服务器磁盘空间不足，无法接收该存档包", code="disk_full")
    with UPLOAD_TICKETS_LOCK:
        active = {item["path"] for item in UPLOAD_TICKETS.values()}
    for filename in os.listdir(root):
        path = os.path.join(root, filename)
        if re.fullmatch(r"[a-f0-9]{32}\.(?:zip|tar\.gz)", filename) and path not in active:
            try:
                info = os.lstat(path)
                if stat.S_ISREG(info.st_mode) and time.time() - info.st_mtime > 86400:
                    os.unlink(path)
            except FileNotFoundError:
                pass
    ticket = uuid.uuid4().hex
    path = os.path.join(root, ticket + extension)
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    with UPLOAD_TICKETS_LOCK:
        UPLOAD_TICKETS[ticket] = {"path": path, "name": name, "size": size, "extension": extension,
                                  "createNew": create_new, "sourceName": params.get("sourceName")}
    return {"ticket": ticket, "path": path}


def op_backups_uploadDiscard(params, ctx):
    with UPLOAD_TICKETS_LOCK:
        item = UPLOAD_TICKETS.get(params.get("ticket"))
        if item and item.get("committing"):
            raise AgentError(u"正在校验并导入存档，请等待完成", code="busy")
        item = UPLOAD_TICKETS.pop(params.get("ticket"), None)
    if item and os.path.lexists(item["path"]):
        os.unlink(item["path"])
    return {"discarded": bool(item)}


def commit_uploaded_save(ticket, item, ctx):
    info = os.lstat(item["path"])
    if not stat.S_ISREG(info.st_mode) or info.st_size != item["size"]:
        raise AgentError(u"上传文件不完整，请重新上传", code="bad_archive")
    if item.get("createNew"):
        result = import_new_save(item["path"], ctx, item.get("sourceName"))
        with UPLOAD_TICKETS_LOCK:
            UPLOAD_TICKETS.pop(ticket, None)
        try:
            os.unlink(item["path"])
        except OSError:
            ctx.log(u"存档已导入，临时上传包将在后续清理")
        return dict(result, sizeBytes=info.st_size)
    with open_save_archive(item["path"]) as (_archive, _zip, _entries, summary):
        summary = dict(summary)
    os.makedirs(backups_dir(), exist_ok=True)
    filename = "DST_%s_uploaded-%s_%s%s" % (item["name"], ticket[:8], datetime.now().strftime("%Y%m%d-%H%M%S"), item["extension"])
    os.rename(item["path"], os.path.join(backups_dir(), filename))
    with UPLOAD_TICKETS_LOCK:
        UPLOAD_TICKETS.pop(ticket, None)
    return dict(summary, file=filename, cluster=item["name"], sizeBytes=info.st_size)


@disk_operation
def op_backups_uploadCommit(params, ctx):
    ticket = params.get("ticket")
    with UPLOAD_TICKETS_LOCK:
        item = UPLOAD_TICKETS.get(ticket)
        if not item:
            raise AgentError(u"上传凭证已失效，请重新选择文件", code="bad_ticket")
        if item.get("committing"):
            raise AgentError(u"正在导入该存档，请勿重复提交", code="busy")
        item["committing"] = True
    try:
        return commit_uploaded_save(ticket, item, ctx)
    finally:
        with UPLOAD_TICKETS_LOCK:
            item["committing"] = False


def stream_legacy_backup(filename, output):
    item = checked_backup(filename)
    path = item["path"]
    if not item["legacy"] or os.path.realpath(path) != path:
        raise AgentError(u"旧备份路径无效", code="bad_file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise AgentError(u"旧备份必须为普通文件", code="bad_file")
        shutil.copyfileobj(handle, output, 256 * 1024)


def op_backups_downloadInfo(params, ctx):
    item = checked_backup(params.get("file"))
    return {"file": item["file"], "path": item["path"], "sizeBytes": item["sizeBytes"], "legacy": item["legacy"]}


def backup_identity(path):
    """身份随备份包保存；有界读取包头，列表无需解压整个存档。"""
    if not path.endswith(".tar.gz"):
        return None
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with gzip.open(path, "rb") as handle:
            header = handle.read(8192)
        with tarfile.open(fileobj=io.BytesIO(header), mode="r:") as archive:
            name = archive.pax_headers.get("dst-panel.cluster")
            if valid_name(name):
                return {"cluster": name, "tag": archive.pax_headers.get("dst-panel.tag") or "manual"}
    except (OSError, ValueError, EOFError, tarfile.TarError, zlib.error):
        pass
    return None


def list_backup_files():
    seen = {}
    names = sorted(cluster_names(), key=len, reverse=True)
    patterns = [os.path.join(backups_dir(), "*.tar.gz"), os.path.join(backups_dir(), "*.zip"),
                os.path.join(home_dir(), PREFIX + "*.tar.gz"),
                os.path.join(data_dir(), PREFIX + "*.tar.gz")]
    for pattern in patterns:
        for path in glob.glob(pattern):
            filename = os.path.basename(path)
            if filename in seen:
                continue  # 优先服务器备份目录，避免同名旧目录文件遮盖新备份。
            match = re.match(r"^DST_(.+?)_(?:(.+)_(\d{8}-\d{6})|(.+))\.(?:tar\.gz|zip)$", filename)
            cluster, tag, stamp = (match.group(1), match.group(2) or match.group(4), None) if match else (None, None, None)
            uploaded_match = re.fullmatch(r"DST_(.+)_uploaded-([a-f0-9]{8})_\d{8}-\d{6}\.(?:zip|tar\.gz)", filename)
            if uploaded_match:
                cluster, tag = uploaded_match.group(1), "uploaded-" + uploaded_match.group(2)
            for candidate in ([] if uploaded_match else names):
                start = PREFIX + candidate + "_"
                if filename.startswith(start):
                    rest = re.match(r"(.+?)(?:_\d{8}-\d{6})?\.(?:tar\.gz|zip)$", filename[len(start):])
                    if rest: cluster, tag = candidate, rest.group(1)
                    break
            identity = None if uploaded_match else backup_identity(path)
            if identity:
                cluster, tag = identity["cluster"], identity["tag"]
            seen[filename] = {
                "file": filename,
                "path": path,
                "cluster": cluster,
                "tag": tag or u"未命名",
                "createdAt": mtime(path),
                "sizeBytes": os.path.getsize(path) if os.path.exists(path) else 0,
                "legacy": os.path.dirname(path) != backups_dir(),
                "uploaded": bool(tag and tag.startswith("uploaded-")),
            }
    return sorted(seen.values(), key=lambda item: item["createdAt"], reverse=True)


def op_backups_list(params, ctx):
    items = list_backup_files()
    cluster = params.get("name") or params.get("cluster")
    if cluster:
        items = [item for item in items if item["cluster"] == cluster]
    return {"backups": items, "dir": backups_dir(), "totalBytes": sum(i["sizeBytes"] for i in items)}


@disk_operation
def op_backups_create(params, ctx):
    name = require_cluster(params)
    mode = params.get("mode")
    if mode is not None and mode not in ("saved", "save"):
        raise AgentError(u"请选择备份最近保存的存档或保存并备份", code="bad_mode")
    file_name = None
    if "fileName" in params:
        file_name = validate_backup_name(params["fileName"]) if params["fileName"] else None
        if file_name is None or params.get("autoName"):
            file_name = default_backup_name(name)["fileName"]
    if mode == "save":
        save_cluster_and_wait(name, ctx)
    elif mode is None and any(is_running(name, shard) for shard in SHARDS) and params.get("stopFirst", True):
        ctx.log(u"检测到房间运行中，先安全关闭以保证备份一致")
        stopped = op_server_stop({"name": name, "announce": u"服主：正在备份存档，稍后关闭房间"}, ctx)
        require_stopped(stopped["results"])
    if file_name is not None and (not params["fileName"] or params.get("autoName")):
        file_name = default_backup_name(name)["fileName"]
    return backup_cluster(name, ctx, params.get("tag") or "manual", file_name=file_name, check_saves=True)


@disk_operation
def op_backups_restore(params, ctx):
    item = checked_backup(params.get("file"))
    filename = item["file"]
    name = item["cluster"]
    if not valid_name(name):
        raise AgentError(u"无法从文件名解析存档位：%s" % filename, code="bad_file")
    current = os.path.join(klei_dir(), PREFIX + name)
    if item["uploaded"] and not os.path.isdir(current):
        raise AgentError(u"请先创建目标存档位 %s，再恢复本地上传包" % name, code="not_found")
    if os.path.islink(current):
        raise AgentError(u"目标存档目录不能是符号链接", code="bad_path")
    stage, safety = None, None
    try:
        with open_save_archive(item["path"]) as (archive, zipped, entries, summary):
            if shutil.disk_usage(klei_dir()).free < summary["expandedBytes"] + 32 * 1024 ** 2:
                raise AgentError(u"磁盘空间不足，无法安全恢复存档", code="disk_full")
            stage = tempfile.mkdtemp(prefix=".dst-restore-", dir=klei_dir())
            restored = os.path.join(stage, "Cluster_1")
            os.mkdir(restored)
            for member, parts, _size, directory in entries:
                path = os.path.join(restored, *parts)
                if directory:
                    os.makedirs(path, exist_ok=True)
                else:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    reader = archive.open(member) if zipped else archive.extractfile(member)
                    with reader, open(path, "wb") as output:
                        shutil.copyfileobj(reader, output, 1024 * 1024)
                    os.chmod(path, 0o600)
        if item["uploaded"]:
            for shard in summary["shards"]:
                for config in ("leveldataoverride.lua", "worldgenoverride.lua", "modoverrides.lua"):
                    path = os.path.join(restored, shard, config)
                    if os.path.isfile(path):
                        raw = read_text(path)
                        validate_lua(raw if config == "modoverrides.lua" else world_override_source(raw))
        # 完整校验并提取成功后再关闭目标房间，损坏上传包不会中断游戏。
        stop_for_storage(name, ctx)
        if item["uploaded"] and os.path.isdir(current):
            original = cluster_dir(name)
            for shard in SHARDS:
                old = os.path.join(original, shard)
                target = os.path.join(restored, shard)
                if shard not in summary["shards"] and os.path.isdir(old):
                    if os.path.isdir(target): shutil.rmtree(target)
                    shutil.copytree(old, target)
                elif os.path.isfile(os.path.join(old, "server.ini")):
                    shutil.copy2(os.path.join(old, "server.ini"), os.path.join(target, "server.ini"))
                elif shard in summary["shards"]:
                    write_shard_ini(name, shard, os.path.join(target, "server.ini"))
            for filename_ in ("cluster.ini", "cluster_token.txt", "adminlist.txt", "whitelist.txt", "blocklist.txt"):
                old = os.path.join(original, filename_)
                if os.path.isfile(old): shutil.copy2(old, os.path.join(restored, filename_))
        if os.path.isdir(current):
            safety = current + ".prerestore-" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
            os.rename(current, safety)
        try:
            os.rename(stage, current)
            stage = None
        except OSError:
            if safety: os.rename(safety, current)
            raise
    finally:
        if stage and os.path.isdir(stage): shutil.rmtree(stage)
    ONLINE_PLAYER_CACHE.pop(cluster_dir(name), None)
    ctx.log(u"恢复完成，可重新启动房间")
    return {"restored": filename, "cluster": name, "path": current, "recoveryPath": safety}


def op_backups_delete(params, ctx):
    filename = params.get("file")
    candidates = {item["file"]: item for item in list_backup_files()}
    if filename not in candidates:
        raise AgentError(u"未找到备份文件：%s" % filename, code="not_found")
    os.remove(candidates[filename]["path"])
    ctx.log(u"已删除备份：%s" % filename)
    return {"deleted": filename}


def snapshot_slots(name, shard="Master"):
    base = os.path.join(shard_dir(name, shard), "save", "session")
    slots = {}
    if not os.path.isdir(base):
        return []
    for root, dirs, files in os.walk(base):
        depth = root[len(base):].count(os.sep)
        if depth >= 2:
            dirs[:] = []
            continue
        for filename in files:
            match = re.fullmatch(r"(\d+)(?:\.(meta|zip))?", filename)
            if not match:
                continue
            path = os.path.join(root, filename)
            slot = slots.setdefault(int(match.group(1)), {"slot": int(match.group(1)), "files": []})
            slot["files"].append(path)
    result = []
    for slot in slots.values():
        newest = max(mtime(path) for path in slot["files"])
        result.append({"slot": slot["slot"], "createdAt": newest, "createdText": ts(newest),
                       "sizeBytes": sum(os.path.getsize(p) for p in slot["files"] if os.path.exists(p)),
                       "paths": slot["files"]})
    return sorted(result, key=lambda item: item["slot"], reverse=True)


def op_characters_list(params, ctx):
    name = require_cluster(params)
    characters = {}
    labels = {}
    for line in read_text(os.path.join(cluster_dir(name), "name_list.txt")).splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2:
            labels[parts[0]] = {"klei": parts[1], "label": parts[2] if len(parts) > 2 else parts[1]}
    for shard in SHARDS:
        root = os.path.join(shard_dir(name, shard), "save", "session")
        sessions = [p for p in glob.glob(os.path.join(root, "*")) if os.path.isdir(p) and not os.path.islink(p)]
        if not sessions:
            continue
        session = max(sessions, key=os.path.getmtime)
        for path in glob.glob(os.path.join(session, "*")):
            key = os.path.basename(path)
            if not os.path.isdir(path) or os.path.islink(path) or not re.match(r"^[A-Za-z0-9_-]+$", key):
                continue
            item = characters.setdefault(key, {"id": key, "label": labels.get(key, {}).get("label", key),
                                               "klei": labels.get(key, {}).get("klei"), "shards": []})
            item["shards"].append(shard)
    return {"characters": sorted(characters.values(), key=lambda item: item["id"])}


def op_characters_delete(params, ctx):
    name = require_cluster(params)
    character = str(params.get("character") or "")
    if params.get("confirm") != character or not re.match(r"^[A-Za-z0-9_-]+$", character):
        raise AgentError(u"请确认角色目录 ID", code="confirmation")
    if any(is_running(name, shard) for shard in SHARDS):
        raise AgentError(u"离线删除角色前请先关闭房间", code="running")
    if character not in [item["id"] for item in op_characters_list({"name": name}, ctx)["characters"]]:
        raise AgentError(u"角色记录已变化，请重新读取", code="not_found")
    recovery = os.path.join(panel_dir(), "character-backups", PREFIX + name, str(int(time.time() * 1000)))
    moved = []
    for shard in SHARDS:
        root = os.path.join(shard_dir(name, shard), "save", "session")
        sessions = [p for p in glob.glob(os.path.join(root, "*")) if os.path.isdir(p) and not os.path.islink(p)]
        if not sessions:
            continue
        source = os.path.join(max(sessions, key=os.path.getmtime), character)
        if os.path.isdir(source) and not os.path.islink(source):
            target = os.path.join(recovery, shard, character)
            os.makedirs(os.path.dirname(target))
            os.rename(source, target)
            moved.append({"original": source, "backup": target})
    write_atomic(os.path.join(recovery, "restore.json"), json.dumps(moved, ensure_ascii=False, indent=2))
    return {"removed": len(moved), "recovery": recovery}


def op_characters_resetOnline(params, ctx):
    name = require_cluster(params)
    userid = str(params.get("userid") or "")
    if not re.match(r"^KU_[A-Za-z0-9_-]+$", userid) or params.get("confirm") != userid:
        raise AgentError(u"请确认玩家 Klei ID", code="confirmation")
    running = [shard for shard in SHARDS if is_running(name, shard)]
    if not running:
        raise AgentError(u"当前没有运行中的世界", code="not_running")
    backup = op_backups_create({"name": name, "tag": "before-character-reset", "mode": "save"}, ctx)
    sent = []
    for shard in running:
        if is_running(name, shard):
            code, output = stuff(name, shard, 'for _, p in ipairs(AllPlayers) do if p.userid == %s then c_despawn(p) end end' % lua_string(userid))
            if code:
                raise AgentError(output or u"角色重置指令发送失败", code="command")
            sent.append(shard)
    if not sent:
        raise AgentError(u"当前没有运行中的世界", code="not_running")
    return {"sent": sent, "backup": backup}


@disk_operation
def op_world_reset(params, ctx):
    name = require_cluster(params)
    if params.get("confirm") != name:
        raise AgentError(u"请确认重置世界的存档位编号", code="confirmation")
    stop_for_storage(name, ctx)
    recovery = os.path.join(panel_dir(), "world-backups", PREFIX + name, str(int(time.time() * 1000)))
    moved = []
    for shard in SHARDS:
        source = os.path.join(shard_dir(name, shard), "save")
        if os.path.isdir(source):
            target = os.path.join(recovery, shard, "save")
            os.makedirs(os.path.dirname(target))
            os.rename(source, target)
            moved.append({"original": source, "backup": target})
    if moved:
        write_atomic(os.path.join(recovery, "restore.json"), json.dumps(moved, ensure_ascii=False, indent=2))
    ctx.log(u"世界已重置，下次启动按当前设置生成地图；恢复目录：%s" % recovery)
    return {"reset": len(moved), "recovery": recovery if moved else None}


def op_saves_snapshots(params, ctx):
    name = require_cluster(params)
    result = {}
    for shard in param_shards(params, name):
        result[shard] = snapshot_slots(name, shard)
    return {"name": name, "snapshots": result,
            "maxSnapshots": load_ini(os.path.join(cluster_dir(name), "cluster.ini")).get("MISC", "max_snapshots", 5)}


@disk_operation
def op_saves_rollback(params, ctx):
    name = require_cluster(params)
    count = params.get("count", 1)
    mode = params.get("mode") or "crash"
    if type(count) is not int or count < 1 or mode not in ("live", "crash"):
        raise AgentError(u"请选择有效回档模式和正整数步数", code="bad_params")
    shards = param_shards(params, name)
    if mode == "live":
        for shard in shards:
            if not is_running(name, shard):
                raise AgentError(u"%s 未在运行，无法使用游戏内回档" % SCREEN_LABEL[shard], code="not_running")
            code, output = stuff(name, shard, "c_rollback(%d)" % count)
            if code:
                raise AgentError(output or u"回档指令发送失败", code="command")
            ctx.log(u"%s：已发送 c_rollback(%d)" % (SCREEN_LABEL[shard], count))
        return {"mode": mode, "rolled": shards}
    stop_for_storage(name, ctx, shards, save=False)
    paths = []
    for shard in shards:
        slots = snapshot_slots(name, shard)
        folders = {os.path.dirname(path) for slot in slots for path in slot["paths"]}
        if len(folders) > 1:
            raise AgentError(u"%s 有多组世界存档，无法确定当前世界，请使用备份恢复" % SCREEN_LABEL[shard], code="ambiguous_save")
        remaining = slots[count:]
        if not any(any(not path.endswith(".meta") for path in slot["paths"]) and
                   any(path.endswith(".meta") for path in slot["paths"]) for slot in remaining):
            raise AgentError(u"%s 回退后至少要保留一个完整存档节点" % SCREEN_LABEL[shard], code="last_snapshot")
        for slot in slots[:count]:
            paths.extend(slot["paths"])
    # Renames stay on the same filesystem. Restore every moved file if either shard fails.
    stage = tempfile.mkdtemp(prefix=".dst-rollback-", dir=cluster_dir(name))
    moved = []
    try:
        for path in paths:
            target = os.path.join(stage, str(len(moved)))
            os.rename(path, target)
            moved.append((path, target))
    except OSError:
        for original, target in reversed(moved):
            os.rename(target, original)
        os.rmdir(stage)
        raise
    shutil.rmtree(stage)
    ctx.log(u"回档完成，请重新启动房间")
    return {"mode": mode, "removed": len(moved),
            "remaining": {shard: snapshot_slots(name, shard) for shard in shards}}


# --------------------------------------------------------------------------
# 操作实现：自动化
# --------------------------------------------------------------------------
def automation_file():
    return os.path.join(panel_dir(), "automation.json")


def cron_log_file():
    return os.path.join(panel_dir(), "cron.log")


def load_automation():
    try:
        data = json.loads(read_text(automation_file()) or "{}")
    except ValueError:
        data = {}
    data.setdefault("tasks", [])
    data.setdefault("watchdog", {"enabled": False, "clusters": [], "interval": 5})
    data.setdefault("updateCheck", {"enabled": False, "interval": 15, "clusters": []})
    return data


def agent_command():
    return "%s %s" % (shlex.quote(sys.executable or "python3"), shlex.quote(os.path.abspath(__file__)))


def build_cron_block(data):
    lines = [AUTOMATION_MARK_BEGIN]
    python = sys.executable or "/usr/bin/python3"
    script = os.path.abspath(__file__)
    for task in data.get("tasks", []):
        if not task.get("enabled", True):
            continue
        days = task.get("days") or "*"
        if isinstance(days, (list, tuple)):
            days = ",".join(str(d) for d in days) if days else "*"
        line = "%s %s %s %s %s %s cron %s --cluster %s" % (
            int(task.get("minute", 0)), int(task.get("hour", 4)), "*", "*", days,
            shlex.quote(python) + " " + shlex.quote(script),
            shlex.quote(str(task.get("type", "backup"))), shlex.quote(str(task.get("cluster", ""))))
        if task.get("shards"):
            line += " --shards " + shlex.quote(",".join(task["shards"]))
        lines.append(line)
    watchdog = data.get("watchdog") or {}
    if watchdog.get("enabled"):
        clusters = ",".join(watchdog.get("clusters") or [])
        lines.append("*/%d * * * * %s cron watchdog --clusters %s" % (
            int(watchdog.get("interval") or 5),
            shlex.quote(python) + " " + shlex.quote(script), shlex.quote(clusters)))
    checker = data.get("updateCheck") or {}
    if checker.get("enabled"):
        lines.append("*/%d * * * * %s cron updatecheck --clusters %s" % (
            int(checker.get("interval") or 15),
            shlex.quote(python) + " " + shlex.quote(script), shlex.quote(",".join(checker.get("clusters") or []))))
    lines.append(AUTOMATION_MARK_END)
    return "\n".join(lines) + "\n"


def install_crontab(data, ctx=None):
    if not which("crontab"):
        raise AgentError(u"服务器没有 crontab，无法配置定时任务", code="no_cron")
    code, current = run(["crontab", "-l"], timeout=20)
    current = current if code == 0 else ""
    cleaned = []
    inside = False
    for line in current.splitlines():
        if line.strip() == AUTOMATION_MARK_BEGIN:
            inside = True
            continue
        if line.strip() == AUTOMATION_MARK_END:
            inside = False
            continue
        if not inside:
            cleaned.append(line)
    text = ("\n".join(cleaned).rstrip("\n") + "\n" if cleaned else "") + build_cron_block(data)
    code, output = run(["crontab", "-"], input_text=text, timeout=20)
    if code != 0:
        raise AgentError(u"写入 crontab 失败：%s" % output, code="crontab")
    if ctx:
        ctx.log(u"定时任务已同步到 crontab")
    return True


def op_automation_get(params, ctx):
    data = load_automation()
    code, current = run(["crontab", "-l"], timeout=20) if which("crontab") else (1, "")
    block = []
    if code == 0:
        inside = False
        for line in current.splitlines():
            if line.strip() == AUTOMATION_MARK_BEGIN:
                inside = True
                continue
            if line.strip() == AUTOMATION_MARK_END:
                inside = False
                continue
            if inside:
                block.append(line)
    return {"automation": data, "crontab": block,
            "log": tail_lines(cron_log_file(), 200),
            "available": bool(which("crontab"))}


def op_automation_set(params, ctx):
    data = load_automation()
    if "tasks" in params:
        tasks = []
        for task in params["tasks"]:
            tasks.append({
                "id": str(task.get("id") or int(time.time() * 1000)),
                "type": task.get("type", "backup"),
                "cluster": str(task.get("cluster", "")),
                "shards": task.get("shards") or default_shards(task.get("cluster")),
                "hour": int(task.get("hour", 4)),
                "minute": int(task.get("minute", 0)),
                "days": task.get("days") or "*",
                "enabled": bool(task.get("enabled", True)),
                "label": task.get("label") or "",
            })
        data["tasks"] = tasks
    if "watchdog" in params:
        watchdog = params["watchdog"] or {}
        data["watchdog"] = {"enabled": bool(watchdog.get("enabled")),
                            "clusters": [str(c) for c in (watchdog.get("clusters") or [])],
                            "interval": int(watchdog.get("interval") or 5)}
    if "updateCheck" in params:
        checker = params["updateCheck"] or {}
        interval = int(checker.get("interval") or 15)
        if interval not in (5, 10, 15, 20, 30):
            raise AgentError(u"更新检测间隔必须是 5/10/15/20/30 分钟", code="bad_interval")
        data["updateCheck"] = {"enabled": bool(checker.get("enabled")), "interval": interval,
                               "clusters": [str(name) for name in checker.get("clusters") or []]}
    if not os.path.isdir(panel_dir()):
        os.makedirs(panel_dir())
    install_crontab(data, ctx)
    write_atomic(automation_file(), json.dumps(data, ensure_ascii=False, indent=2))
    return op_automation_get(params, ctx)


def cron_log(text):
    if not os.path.isdir(panel_dir()):
        os.makedirs(panel_dir())
    with open(cron_log_file(), "a") as handle:
        handle.write(u"[%s] %s\n" % (ts(), text))


def installed_build_id():
    paths = [os.path.join(home_dir(), "Steam", "steamapps", "appmanifest_343050.acf"),
             os.path.join(dst_root(), "steamapps", "appmanifest_343050.acf")]
    for path in paths:
        match = re.search(r'"buildid"\s+"(\d+)"', read_text(path))
        if match:
            return match.group(1)
    return None


def branch_build_id(text, branch):
    match = re.search(r'"branches"\s*\{', text)
    if not match:
        return None
    end = _match_brace(text, match.end() - 1)
    body = text[match.end():end]
    match = re.search(r'"' + re.escape(branch) + r'"\s*\{', body)
    if not match:
        return None
    end = _match_brace(body, match.end() - 1)
    match = re.search(r'"buildid"\s+"(\d+)"', body[match.end():end])
    return match.group(1) if match else None


UPDATE_NOTICE_SECONDS = 60
UPDATE_NOTICE_TIMEOUT = 15


def update_running_worlds():
    return {name: shards for name in cluster_names()
            for shards in [[shard for shard in default_shards(name) if is_running(name, shard)]] if shards}


def send_update_notice(ctx, running):
    pending = {}
    text = u"服务器将在 60 秒后自动保存进度并关闭房间更新游戏，更新完成后自动恢复，请稍后重新连接。"
    for name, shards in running.items():
        for shard in shards:
            path = log_path(name, shard)
            info = os.stat(path)
            marker = "__DSTP_NOTICE_" + uuid.uuid4().hex + ":"
            pending[(name, shard)] = {"path": path, "inode": (info.st_dev, info.st_ino), "offset": info.st_size,
                                      "marker": marker, "buffer": b""}
    for (name, shard), request in pending.items():
        command = ('local ok=pcall(function() c_announce(%s) end) print(%s..(ok and "done" or "error"))'
                   % (lua_string(text), lua_string(request["marker"])))
        code, _output = stuff(name, shard, command)
        if code:
            raise AgentError(u"%s %s 更新预告发送失败，已取消更新" % (name, SCREEN_LABEL[shard]), code="notice_failed")
    deadline = time.monotonic() + UPDATE_NOTICE_TIMEOUT
    while pending and time.monotonic() < deadline:
        for key, request in list(pending.items()):
            info = os.stat(request["path"])
            identity = (info.st_dev, info.st_ino)
            if identity != request["inode"] or info.st_size < request["offset"]:
                request.update(inode=identity, offset=0, buffer=b"")
            with open(request["path"], "rb") as handle:
                handle.seek(request["offset"])
                chunk = handle.read(131072)
            request["offset"] += len(chunk)
            lines = (request["buffer"] + chunk).split(b"\n")
            request["buffer"] = lines.pop()[-131072:]
            for raw in lines:
                line = ONLINE_LOG_PREFIX.sub("", raw.decode("utf-8", "replace").strip())
                if line.startswith(request["marker"]):
                    if line != request["marker"] + "done":
                        raise AgentError(u"更新预告未能在游戏中发送，已取消更新", code="notice_failed")
                    del pending[key]
                    break
        if pending:
            time.sleep(.1)
    if pending:
        raise AgentError(u"等待游戏更新预告确认超时，已取消更新", code="notice_timeout")
    ctx.log(u"所有运行中世界已发送 60 秒更新预告")


def update_and_resume(ctx, targets, beta=None):
    with disk_activity_lock():
        if not os.path.isfile(steamcmd_binary()):
            raise AgentError(u"未安装 SteamCMD", code="no_steamcmd")
        running = update_running_worlds()
        try:
            if running:
                send_update_notice(ctx, running)
                deadline = time.monotonic() + UPDATE_NOTICE_SECONDS
                last = None
                while time.monotonic() < deadline:
                    if ctx.cancelled:
                        raise AgentError(u"游戏更新已取消", code="cancelled")
                    remaining = int(math.ceil(deadline - time.monotonic()))
                    if remaining in (60, 30, 10) and remaining != last:
                        ctx.log(u"将在 %d 秒后自动保存并更新" % remaining)
                        last = remaining
                    time.sleep(min(1, max(0, deadline - time.monotonic())))
                if update_running_worlds() != running:
                    raise AgentError(u"预告期间房间运行状态发生变化，已取消本次更新", code="state_changed")
                for name in running:
                    save_cluster_and_wait(name, ctx)
        except Exception:
            for name, shards in running.items():
                for shard in shards:
                    try:
                        stuff(name, shard, "c_announce(%s)" % lua_string(u"本次游戏更新已取消，房间继续运行。"))
                    except Exception:
                        pass
            raise
        attempted, errors = [], []
        result, failure = None, None
        try:
            for name, shards in running.items():
                attempted.append(name)
                stopped = op_server_stop({"name": name, "shards": shards, "announce": ""}, ctx)
                if any(not item.get("stopped") for item in stopped.get("results", [])):
                    raise AgentError(u"%s 未完全关闭，已取消更新" % name, code="stop_failed")
            result = op_game_update({"beta": beta, "force": False}, ctx)
            if not result.get("ok"):
                raise AgentError(u"服务端更新未完成，请检查日志", code="update")
            for name in targets:
                if name in cluster_names():
                    op_mods_download({"name": name}, ctx)
        except Exception as exc:
            failure = exc
        finally:
            for name in attempted:
                missing = [shard for shard in running[name] if not is_running(name, shard)]
                if not missing:
                    continue
                try:
                    started = op_server_start({"name": name, "shards": missing, "options": {"restartIfRunning": False}}, ctx)
                    if any(item.get("state") == "fail" for item in started.get("results", [])):
                        raise AgentError(u"世界启动失败，请检查日志", code="start_failed")
                except Exception as exc:
                    errors.append(name)
                    ctx.log(u"%s 更新后恢复启动失败：%s" % (name, exc))
        if failure is not None:
            raise failure
        if errors:
            raise AgentError(u"游戏已更新，但以下房间恢复失败：%s" % ", ".join(errors), code="resume_failed")
        return result


def op_game_safeUpdate(params, ctx):
    return update_and_resume(ctx, [], beta=params.get("beta"))


def check_game_update(ctx, targets):
    with disk_activity_lock():
        return check_game_update_locked(ctx, targets)


def check_game_update_locked(ctx, targets):
    current = installed_build_id()
    if not current:
        raise AgentError(u"无法读取已安装游戏的 buildid，请先完成一次服务端更新", code="version")
    command = [steamcmd_binary(), "+login", "anonymous", "+app_info_update", "1", "+app_info_print", DST_APP_ID, "+quit"]
    code, output = ctx.run(command, cwd=steamcmd_dir(), timeout=600, quiet=True)
    latest = branch_build_id(output, "updatebeta" if load_settings().get("beta") else "public")
    if code or not latest:
        raise AgentError(u"未获取到 Steam 最新版本，请检查网络", code="version")
    if latest == current:
        ctx.log(u"游戏已是最新版本（%s）" % current)
        return {"updated": False, "build": current}
    ctx.log(u"检测到游戏新版本 %s → %s，保存并更新房间" % (current, latest))
    update_and_resume(ctx, targets)
    return {"updated": True, "build": latest}


def cron_action(action, cluster, shards, clusters=None):
    if not os.path.isdir(panel_dir()):
        os.makedirs(panel_dir())
    with open(os.path.join(panel_dir(), "cron.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"ok": True, "skipped": u"已有面板定时任务正在执行"}
        return run_cron_action(action, cluster, shards, clusters)


def run_cron_action(action, cluster, shards, clusters=None):
    ctx = Ctx(lambda event: cron_log(event.get("text", "")), 0)
    try:
        if action == "watchdog":
            with disk_activity_lock(blocking=False):
                targets = clusters or load_automation()["watchdog"].get("clusters") or []
                for name in targets:
                    if not os.path.isdir(cluster_dir(name)):
                        continue
                    missing = [shard for shard in default_shards(name) if not is_running(name, shard)]
                    if missing:
                        ctx.log(u"看门狗：%s 的 %s 未运行，尝试重启" % (name, ",".join(missing)))
                        op_server_start({"name": name, "shards": missing}, ctx)
            return {"ok": True}
        if action == "updatecheck":
            targets = clusters or load_automation()["updateCheck"].get("clusters") or cluster_names()
            return {"ok": True, "result": check_game_update(ctx, targets)}
        if not cluster:
            return {"ok": False, "error": u"缺少存档位"}
        if action == "backup":
            with disk_activity_lock():
                mode = "save" if any(is_running(cluster, shard) for shard in default_shards(cluster)) else "saved"
                return {"ok": True, "result": op_backups_create({"name": cluster, "tag": "auto", "mode": mode}, ctx)}
        if action == "restart":
            return {"ok": True, "result": op_server_restart({"name": cluster, "shards": shards}, ctx)}
        if action == "stop":
            return {"ok": True, "result": op_server_stop({"name": cluster, "shards": shards}, ctx)}
        if action == "start":
            return {"ok": True, "result": op_server_start({"name": cluster, "shards": shards}, ctx)}
        if action == "update":
            return {"ok": True, "result": update_and_resume(ctx, [cluster])}
        return {"ok": False, "error": u"未知任务：%s" % action}
    except AgentError as exc:
        if action == "watchdog" and exc.code == "busy":
            ctx.log(u"维护正在进行，暂时跳过看门狗")
            return {"ok": True, "skipped": exc.message}
        ctx.log(u"错误：%s" % exc.message)
        return {"ok": False, "error": exc.message}
    except Exception as exc:  # noqa: BLE001 - 定时任务必须吞掉异常
        ctx.log(u"异常：%s" % exc)
        return {"ok": False, "error": str(exc)}


def op_host_reboot(params, ctx):
    if params.get("confirm") is not True:
        raise AgentError(u"需要确认：confirm 必须为 true", code="confirm")
    ctx.log(u"10 秒后重启服务器主机...")
    run("(sleep 3; %s reboot -h now || %s shutdown -r now) >/dev/null 2>&1 &" % (
        " ".join(sudo_prefix()), " ".join(sudo_prefix())), timeout=10)
    return {"rebooting": True}


def op_logs_recent(params, ctx):
    name = require_cluster(params)
    result = {}
    for shard in param_shards(params, name):
        result[shard] = tail_lines(log_path(name, shard), int(params.get("lines") or 200))
    return {"logs": result}


# --------------------------------------------------------------------------
# JSON-RPC 服务
# --------------------------------------------------------------------------
class Tailer(threading.Thread):
    daemon = True

    def __init__(self, emit, op, path, interval=1.0):
        threading.Thread.__init__(self)
        self.emit = emit
        self.op = op
        self.path = path
        self.interval = interval
        self.stopped = threading.Event()

    def run(self):
        offset = file_offset(self.path)
        while not self.stopped.is_set():
            text, offset = read_from(self.path, offset)
            for line in text.splitlines():
                if line.strip():
                    self.emit({"event": "log", "op": self.op, "text": line, "tail": True})
            self.stopped.wait(self.interval)
        self.emit({"event": "end", "op": self.op})

    def stop(self):
        self.stopped.set()


class Agent(object):
    def __init__(self, emit):
        self.emit = emit
        self.tailers = {}
        self.op_seq = 0
        self.lock = threading.Lock()

    def next_op(self):
        with self.lock:
            self.op_seq += 1
            return self.op_seq

    def respond(self, request_id, data=None, error=None):
        payload = {"id": request_id, "ok": error is None}
        if error is None:
            payload["data"] = data
        else:
            payload["error"] = error
        self.emit(payload)

    def handle(self, request):
        request_id = request.get("id")
        method = str(request.get("method") or "")
        params = request.get("params") or {}
        handler = getattr(self, "m_" + method.replace(".", "_"), None)
        if handler is None:
            handler = globals().get("op_" + method.replace(".", "_"))
        if handler is None:
            self.respond(request_id, error={"code": "unknown_method", "message": u"未知方法：%s" % method})
            return
        ctx = Ctx(self.emit, request_id if request_id is not None else self.next_op())
        try:
            data = handler(params, ctx)
        except AgentError as exc:
            error = {"code": exc.code, "message": exc.message}
            error.update(exc.extra)
            self.respond(request_id, error=error)
        except Exception as exc:  # noqa: BLE001
            self.respond(request_id, error={"code": "internal", "message": u"%s: %s" % (type(exc).__name__, exc)})
        else:
            self.respond(request_id, data=data)
        finally:
            if isinstance(params, dict) and isinstance(params.get("auth"), dict):
                params["auth"]["password"] = ""

    def m_console_tail_start(self, params, ctx):
        name = require_cluster(params)
        shards = param_shards(params, name)
        started = []
        for shard in shards:
            op_id = "tail-%s-%s-%d" % (name, shard, self.next_op())
            path = log_path(name, shard, chat=bool(params.get("chat")))
            tailer = Tailer(self.emit, op_id, path, float(params.get("interval") or 1.0))
            self.tailers[op_id] = tailer
            tailer.start()
            started.append({"op": op_id, "shard": shard, "path": path})
        return {"streams": started}

    def m_console_tail_stop(self, params, ctx):
        targets = params.get("ops") or ([params["op"]] if params.get("op") else list(self.tailers))
        stopped = []
        for op_id in targets:
            tailer = self.tailers.pop(op_id, None)
            if tailer:
                tailer.stop()
                stopped.append(op_id)
        return {"stopped": stopped, "active": list(self.tailers)}

    def m_console_tail_list(self, params, ctx):
        return {"active": list(self.tailers)}


def emit_line(payload):
    try:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except (IOError, ValueError):
        pass


WRITE_LOCK = threading.Lock()


def locked_emit(payload):
    with WRITE_LOCK:
        emit_line(payload)


def serve():
    agent = Agent(locked_emit)
    locked_emit({"event": "hello", "agentVersion": AGENT_VERSION, "python": sys.version.split()[0]})
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            locked_emit({"event": "error", "message": u"无法解析请求"})
            continue
        if request.get("method") == "shutdown":
            break
        threading.Thread(target=agent.handle, args=(request,), daemon=True).start()
    for tailer in list(agent.tailers.values()):
        tailer.stop()


def call_once(request):
    agent = Agent(emit_line)
    agent.handle(request)


def selftest():
    """在临时目录里搭一套假存档，验证解析与生成逻辑。"""
    import tempfile
    root = tempfile.mkdtemp(prefix="dst-agent-selftest-")
    os.environ["DST_AGENT_HOME"] = root
    name = "1"
    ensure_cluster_files(name)
    ensure_shard_dirs(name, "Caves")
    results = {"home": root}
    results["clusters"] = cluster_names()
    results["config"] = op_cluster_config_get({"name": name}, Ctx(lambda e: None, 0))["cluster"]
    op_cluster_config_set({"name": name, "cluster": {"NETWORK.cluster_name": u"测试房间",
                                                     "GAMEPLAY.max_players": 8}}, Ctx(lambda e: None, 0))
    results["after"] = op_cluster_config_get({"name": name}, Ctx(lambda e: None, 0))["cluster"]
    op_cluster_world_set({"name": name, "shards": ["Master"],
                          "preset": "SURVIVAL_TOGETHER",
                          "overrides": {"deerclops": False, "world_size": "huge"}}, Ctx(lambda e: None, 0))
    results["world"] = op_cluster_world_get({"name": name, "shards": ["Master"]}, Ctx(lambda e: None, 0))["worlds"]
    op_mods_set({"name": name, "action": "add", "ids": ["345692228"]}, Ctx(lambda e: None, 0))
    results["mods"] = op_mods_list({"name": name}, Ctx(lambda e: None, 0))["worlds"]["Master"]["mods"]
    print(json.dumps(results, ensure_ascii=False, indent=2))
    shutil.rmtree(root, ignore_errors=True)


def main(argv):
    mode = argv[1] if len(argv) > 1 else "serve"
    if mode == "read-legacy-backup" and len(argv) == 3:
        stream_legacy_backup(argv[2], sys.stdout.buffer)
        return 0
    if mode == "serve":
        serve()
        return 0
    if mode == "call":
        payload = argv[2] if len(argv) > 2 else sys.stdin.read()
        try:
            request = json.loads(payload)
        except ValueError as exc:
            emit_line({"ok": False, "error": {"code": "bad_json", "message": str(exc)}})
            return 2
        request.setdefault("id", 1)
        call_once(request)
        return 0
    if mode == "cron":
        action = argv[2] if len(argv) > 2 else "watchdog"
        cluster = None
        shards = None
        clusters = None
        index = 3
        while index < len(argv):
            flag = argv[index]
            value = argv[index + 1] if index + 1 < len(argv) else ""
            if flag == "--cluster":
                cluster = value
            elif flag == "--shards":
                shards = [item for item in value.split(",") if item in SHARDS]
            elif flag == "--clusters":
                clusters = [item for item in value.split(",") if item]
            index += 2
        result = cron_action(action, cluster, shards, clusters)
        cron_log(u"cron %s -> %s" % (action, json.dumps(result, ensure_ascii=False)[:300]))
        return 0 if result.get("ok") else 1
    if mode == "selftest":
        selftest()
        return 0
    if mode == "version":
        print(AGENT_VERSION)
        return 0
    sys.stderr.write(u"未知模式：%s\n" % mode)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        sys.exit(0)
    except BrokenPipeError:
        sys.exit(0)

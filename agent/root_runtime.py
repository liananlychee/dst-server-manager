#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""root 专用入口；由 root 持有，sudo 只授权此固定入口。"""
import ast
import base64
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile

MAX_SOURCE = 4 * 1024 ** 2
MAX_FILE = 8 * 1024 ** 3


def root_home():
    return pwd.getpwuid(0).pw_dir


def prepare_environment():
    if os.geteuid() != 0:
        raise ValueError("此入口必须以 root 运行")
    home = root_home()
    for key in ("DST_AGENT_HOME", "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD", "LD_LIBRARY_PATH"):
        os.environ.pop(key, None)
    os.environ.update(HOME=home, USER="root", LOGNAME="root",
                      PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    os.chdir(home)
    os.umask(0o077)


def deploy(source):
    if not source or len(source) > MAX_SOURCE:
        raise ValueError("管理脚本大小不正确")
    text = source.decode("utf-8")
    ast.parse(text)
    directory = os.path.join(root_home(), ".dst-panel")
    if os.path.islink(directory):
        raise ValueError("管理目录不能是符号链接")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    destination = os.path.join(directory, "dst_agent.py")
    if os.path.lexists(destination) and not stat.S_ISREG(os.lstat(destination).st_mode):
        raise ValueError("管理脚本路径必须是普通文件")
    fd, temporary = tempfile.mkstemp(prefix=".agent-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(source)
            handle.flush()
            os.fsync(handle.fileno())
        if os.path.exists(destination):
            shutil.copy2(destination, destination + ".bak")
        os.chmod(temporary, 0o700)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"hash": hashlib.sha256(source).hexdigest(), "home": root_home(), "user": "root"}


def transfer_path(path, writing=False):
    home = root_home()
    base = os.path.join(home, ".dst-panel", "uploads") if writing else os.path.join(home, ".klei", "backups")
    if not isinstance(path, str) or os.path.dirname(path) != base:
        raise ValueError("文件不属于面板传输目录")
    if os.path.realpath(base) != base or os.path.realpath(path) != path:
        raise ValueError("传输路径不能包含符号链接")
    if writing and not re.fullmatch(r"[a-f0-9]{32}\.(?:zip|tar\.gz)", os.path.basename(path)):
        raise ValueError("上传文件名不正确")
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (writing and info.st_size > MAX_FILE):
        raise ValueError("传输文件类型或大小不正确")
    return path


def copy_file(path, writing=False):
    path = transfer_path(path, writing)
    flags = (os.O_WRONLY | os.O_TRUNC) if writing else os.O_RDONLY
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0))
    total = 0
    with os.fdopen(fd, "wb" if writing else "rb") as handle:
        source, target = (sys.stdin.buffer, handle) if writing else (handle, sys.stdout.buffer)
        while True:
            chunk = source.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if writing and total > MAX_FILE:
                raise ValueError("传输文件不能超过 8 GiB")
            target.write(chunk)
        target.flush()
        if writing:
            os.fsync(handle.fileno())


def main():
    prepare_environment()
    operation = sys.argv[1] if len(sys.argv) > 1 else ""
    if operation == "info":
        print(json.dumps({"user": "root", "home": root_home(), "protocol": 1}))
    elif operation == "install":
        print(json.dumps(deploy(sys.stdin.buffer.read(MAX_SOURCE + 1))))
    elif operation in ("serve", "version"):
        os.execv(sys.executable, [sys.executable, "-I", os.path.join(root_home(), ".dst-panel", "dst_agent.py"), operation])
    elif operation == "shell" and len(sys.argv) == 3:
        command = base64.b64decode(sys.argv[2], validate=True).decode("utf-8")
        if len(command) > 128 * 1024:
            raise ValueError("命令过长")
        os.execv("/bin/sh", ["/bin/sh", "-lc", command])
    elif operation == "revoke":
        user = os.environ.get("SUDO_USER", "")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*\$?", user, re.I) or user == "root":
            raise ValueError("无法识别要撤销的 SSH 用户")
        policy = "/etc/sudoers.d/linux-dst-panel-" + user
        expected = user + " ALL=(root) NOPASSWD: /usr/local/sbin/linux-dst-panel\n"
        if os.path.islink(policy) or open(policy).read() != expected:
            raise ValueError("授权规则已被外部修改，保留现有规则")
        os.unlink(policy)
        print("root 管理授权已撤销，sudo 和游戏数据保留")
    elif operation in ("read", "write") and len(sys.argv) == 3:
        copy_file(sys.argv[2], writing=operation == "write")
    else:
        raise ValueError("不支持的 root 管理操作")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.stderr.write(str(error) + "\n")
        sys.exit(1)

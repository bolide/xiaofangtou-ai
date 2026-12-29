#!/usr/bin/env python3
"""局域网服务器 SSH 运维助手（只读探查 / 执行远端命令）。

凭据从命令行或环境变量 XFT_SSH_PASS 读取，不写入文件。
用法：
  python deploy/ssh_ctl.py probe --host 192.168.1.202 --user xiaofangtou
  python deploy/ssh_ctl.py run --host 192.168.1.202 --user xiaofangtou --cmd "ip addr"
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import time

import paramiko

DEFAULT_HOST = os.environ.get("XFT_SSH_HOST", "192.168.1.200")
DEFAULT_USER = "xiaofangtou"


def connect(host: str, user: str, password: str, timeout: float = 12.0) -> paramiko.SSHClient:
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(host, port=22, username=user, password=password,
                look_for_keys=False, allow_agent=False,
                timeout=timeout, banner_timeout=timeout, auth_timeout=timeout)
    return cli


def run(cli: paramiko.SSHClient, cmd: str, sudo_password: str | None = None,
        timeout: float = 60.0) -> tuple[int, str, str]:
    """执行命令；含 sudo 时用 -S 从 stdin 喂密码。"""
    feed = bool(sudo_password) and "sudo" in cmd
    full = cmd
    if sudo_password and "sudo" in cmd and "sudo -S" not in cmd and cmd.lstrip().startswith("sudo "):
        full = "sudo -S -p '' " + cmd.lstrip()[5:].lstrip()
    try:
        stdin, stdout, stderr = cli.exec_command(full, timeout=timeout)
        if feed:
            stdin.write((sudo_password or "") + "\n")
            stdin.flush()
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        rc = stdout.channel.recv_exit_status()
        return rc, out, err
    except socket.timeout:
        return -1, "", "command timeout"


PROBE_CMDS = [
    ("hostname / 系统", "hostname; cat /etc/os-release 2>/dev/null | head -6; uname -a"),
    ("IP / 网卡", "ip -brief addr 2>/dev/null || ifconfig -a"),
    ("路由 / 网关", "ip route 2>/dev/null || route -n"),
    ("DNS", "cat /etc/resolv.conf 2>/dev/null | head -12"),
    ("网络管理服务", "for s in NetworkManager systemd-networkd networking dhcpcd; do printf '%s: ' $s; systemctl is-active $s 2>/dev/null || echo n/a; done"),
    ("netplan 配置", "ls -la /etc/netplan/ 2>/dev/null; for f in /etc/netplan/*; do echo \"--- $f\"; cat \"$f\" 2>/dev/null; done"),
    ("interfaces 配置", "cat /etc/network/interfaces 2>/dev/null; ls /etc/network/interfaces.d/ 2>/dev/null"),
    ("NM 连接", "nmcli -t -f NAME,TYPE,DEVICE,AUTOCONNECT con show 2>/dev/null; echo ---; nmcli dev status 2>/dev/null"),
    ("ifcfg 配置", "ls /etc/sysconfig/network-scripts/ 2>/dev/null; for f in /etc/sysconfig/network-scripts/ifcfg-*; do echo \"--- $f\"; cat \"$f\"; done 2>/dev/null"),
    ("dhcpcd 配置", "cat /etc/dhcpcd.conf 2>/dev/null | tail -30"),
    ("sudo 权限", "sudo -n true 2>&1 && echo SUDO_NOPASSWD_OK || echo SUDO_NEEDS_PASSWORD; id"),
    ("开机/SSH", "systemctl is-enabled ssh 2>/dev/null; systemctl is-enabled sshd 2>/dev/null; ss -tlnp 2>/dev/null | grep -E ':22|:80|:8765' | head -10"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["probe", "run"])
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--user", default=DEFAULT_USER)
    ap.add_argument("--password", default=os.environ.get("XFT_SSH_PASS", ""))
    ap.add_argument("--cmd", default="")
    ap.add_argument("--sudo", action="store_true", help="命令使用 sudo 并喂密码")
    ap.add_argument("--timeout", type=float, default=60.0)
    a = ap.parse_args()

    if not a.password:
        print("缺少密码：传 --password 或设 XFT_SSH_PASS", file=sys.stderr)
        return 2

    try:
        cli = connect(a.host, a.user, a.password)
    except Exception as e:
        print("SSH 连接失败: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1

    cmds = PROBE_CMDS if a.action == "probe" else [("cmd", a.cmd)]
    if a.sudo and not a.cmd.lstrip().startswith("sudo"):
        cmds = [("cmd", "sudo " + a.cmd)]
    try:
        for title, cmd in cmds:
            print("\n===== %s =====" % title)
            rc, out, err = run(cli, cmd, a.password if a.sudo or "sudo" in cmd else None, a.timeout)
            if out.strip():
                print(out.rstrip())
            if err.strip() and "[sudo]" not in err:
                print("[stderr] " + err.rstrip()[:600])
            print("[exit %d]" % rc)
    finally:
        cli.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

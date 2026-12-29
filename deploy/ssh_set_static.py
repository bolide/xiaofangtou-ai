#!/usr/bin/env python3
"""把 Ubuntu 22.04 (cloud-init + netplan/systemd-networkd) 的 DHCP 地址改为静态 IPv4。

为什么要额外禁用 cloud-init 网络配置：/etc/netplan/50-cloud-init.yaml 明确标注
"Changes to it will not persist across an instance reboot"，只改它会在重启后被打回 DHCP。

安全设计：
  1. 先由调用方临时 `ip addr add <新IP>` 并验证 SSH 可达（本脚本 assume 已完成）；
  2. 正式切换前用 systemd-run 挂一个 8 分钟自动回滚定时器（断网也能自愈）；
  3. netplan apply 后连新 IP 验证；成功即取消定时器，失败由定时器自动恢复 DHCP。

凭据只从 --password / XFT_SSH_PASS 读取，不落盘。
用法：python deploy/ssh_set_static.py --password xxx [--ip 192.168.1.200/24] [--gateway 192.168.1.1]
"""
from __future__ import annotations

import argparse
import base64
import os
import socket
import sys
import time

import paramiko

DEFAULT_HOST = os.environ.get("XFT_SSH_HOST", "192.168.1.200")
DEFAULT_USER = "xiaofangtou"
IFACE = "ens3"
ROLLBACK_UNIT = "xft-rollback-ip"


def connect(host: str, user: str, password: str, timeout: float = 12.0) -> paramiko.SSHClient:
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cli.connect(host, port=22, username=user, password=password,
                look_for_keys=False, allow_agent=False,
                timeout=timeout, banner_timeout=timeout, auth_timeout=timeout)
    return cli


def run(cli: paramiko.SSHClient, cmd: str, password: str | None = None,
        timeout: float = 90.0) -> tuple[int, str, str]:
    feed = password is not None and "sudo" in cmd
    try:
        stdin, stdout, stderr = cli.exec_command(cmd, timeout=timeout)
        if feed:
            stdin.write((password or "") + "\n")
            stdin.flush()
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        return stdout.channel.recv_exit_status(), out, err
    except (socket.timeout, OSError, paramiko.SSHException) as e:
        return -1, "", "%s: %s" % (type(e).__name__, e)


def sudo(cli: paramiko.SSHClient, cmd: str, password: str,
         timeout: float = 90.0) -> tuple[int, str, str]:
    """单条 sudo -S 命令，密码从 stdin 喂入。"""
    return run(cli, "sudo -S -p '' " + cmd, password, timeout)


def upload(cli: paramiko.SSHClient, remote: str, content: str) -> None:
    b64 = base64.b64encode(content.encode("utf-8")).decode("ascii")
    rc, out, err = run(cli, "echo %s | base64 -d > %s" % (b64, remote))
    if rc != 0:
        raise RuntimeError("上传 %s 失败: %s %s" % (remote, out, err))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--user", default=DEFAULT_USER)
    ap.add_argument("--password", default=os.environ.get("XFT_SSH_PASS", ""))
    ap.add_argument("--ip", default="192.168.1.200/24")
    ap.add_argument("--gateway", default="192.168.1.1")
    ap.add_argument("--iface", default=IFACE)
    ap.add_argument("--rollback-minutes", type=int, default=8)
    a = ap.parse_args()

    if not a.password:
        print("缺少密码：传 --password 或设 XFT_SSH_PASS", file=sys.stderr)
        return 2

    new_ip = a.ip.split("/")[0]
    netplan = f"""network:
  version: 2
  ethernets:
    {a.iface}:
      dhcp4: false
      addresses:
        - {a.ip}
      routes:
        - to: default
          via: {a.gateway}
      nameservers:
        addresses:
          - {a.gateway}
"""
    cloud_disable = "network: {config: disabled}\n"

    apply_sh = f"""#!/bin/bash
set -e
cat > /etc/netplan/99-static.yaml <<'EOF_NETPLAN'
{netplan}EOF_NETPLAN
chmod 600 /etc/netplan/99-static.yaml
cat > /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg <<'EOF_CLOUD'
{cloud_disable}EOF_CLOUD
chmod 644 /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
netplan generate
netplan apply
"""
    rollback_sh = """#!/bin/bash
rm -f /etc/netplan/99-static.yaml /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
netplan generate
netplan apply
"""

    print("目标：%s -> 静态 %s（网关 %s，网卡 %s）" % (a.host, a.ip, a.gateway, a.iface))
    cli = connect(a.host, a.user, a.password)
    try:
        upload(cli, "/tmp/xft_apply_static.sh", apply_sh)
        upload(cli, "/tmp/xft_rollback_static.sh", rollback_sh)
        print("已上传配置脚本")

        # 1) 自动回滚定时器：即使 SSH 断了，8 分钟后也会恢复 DHCP
        rc, out, err = sudo(cli, "systemd-run --unit=%s --on-active=%dmin "
                            "/bin/bash /tmp/xft_rollback_static.sh"
                            % (ROLLBACK_UNIT, a.rollback_minutes), a.password)
        print("回滚定时器: rc=%d %s %s" % (rc, out.strip(), err.strip()[:200]))
        if rc != 0:
            print("无法建立回滚定时器，为安全起见中止切换", file=sys.stderr)
            return 1

        # 2) 正式切换（连接必然断开，忽略异常）
        print("执行 netplan apply ...")
        rc, out, err = sudo(cli, "/bin/bash /tmp/xft_apply_static.sh", a.password, timeout=45)
        print("apply: rc=%d out=%s err=%s" % (rc, out.strip()[:300], err.strip()[:300]))
    finally:
        try:
            cli.close()
        except Exception:
            pass

    # 3) 用新地址验证
    ok = False
    last = ""
    for attempt in range(8):
        time.sleep(3)
        try:
            c = connect(new_ip, a.user, a.password, timeout=6)
        except Exception as e:
            last = "%s: %s" % (type(e).__name__, e)
            print("等待 %s ... (%d/8) %s" % (new_ip, attempt + 1, last[:120]))
            continue
        try:
            rc, out, err = run(c, "ip -brief addr show %s; echo ---; ip route; echo ---; "
                               "cat /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg" % a.iface)
            # root 600 的 netplan 文件单独用 sudo 读
            rc_cfg, cfg_out, cfg_err = sudo(c, "cat /etc/netplan/99-static.yaml", a.password)
            print("\n===== 新地址验证 =====")
            print(out.rstrip())
            print("--- /etc/netplan/99-static.yaml ---")
            print((cfg_out or cfg_err).rstrip())
            if err.strip():
                print("[stderr] " + err.strip()[:300])
            # 只有确认地址与静态路由都到位，才解除自动回滚保护
            ok = (rc == 0 and rc_cfg == 0 and new_ip in out
                  and "proto static" in out and a.ip in cfg_out)
            if ok:
                rc2, out2, err2 = sudo(c, "systemctl stop %s.timer" % ROLLBACK_UNIT, a.password)
                print("\n取消回滚定时器: rc=%d %s" % (rc2, (out2 + err2).strip()[:200]))
                rc3, out3, err3 = sudo(c, "systemctl list-timers %s* --no-pager" % ROLLBACK_UNIT, a.password)
                print("残留定时器: %s" % (out3.strip()[:200] or "无"))
            else:
                print("\n验证未通过，保留回滚定时器以自动恢复 DHCP")
        finally:
            c.close()
        break

    if not ok:
        print("\n新地址验证未通过（%s）。回滚定时器会在 %d 分钟内自动恢复 DHCP，"
              "或可立即从 %s 登录后手动恢复。" % (last[:200], a.rollback_minutes, a.host),
              file=sys.stderr)
        return 1
    print("\n静态 IP 切换完成，回滚保护已解除。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

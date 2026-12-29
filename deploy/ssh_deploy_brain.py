#!/usr/bin/env python3
"""把「小方头 PC 大脑」部署到局域网服务器 192.168.1.200（Ubuntu 22.04）。

用法（密码不落盘，只从环境变量传入）：
  XFT_SSH_PASS='...' python deploy/ssh_deploy_brain.py            # 全量部署
  XFT_SSH_PASS='...' python deploy/ssh_deploy_brain.py --verify   # 只做健康检查

步骤：上传源码/配置/ASR 模型 → venv + pip 依赖 → systemd 开机自启 → /health 验证。
"""
from __future__ import annotations

import argparse
import base64
import os
import posixpath
import sys
import time
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parents[1]
HOST = os.environ.get("XFT_BRAIN_HOST", "192.168.1.200")
USER = os.environ.get("XFT_SSH_USER", "xiaofangtou")
PASS = os.environ.get("XFT_SSH_PASS", "")
REMOTE = os.environ.get("XFT_REMOTE_DIR", "/opt/xft-brain")
SERVICE = "xft-brain.service"

# 需要同步到服务器的源码/配置（不含 android/、deploy/assets 的 1.6GB 模型包）
FILES = [
    "run_brain.py", "requirements.txt", "config.yaml", "config.example.yaml",
]
DIRS = ["brain", "models/paraformer-zh-small", "models/tts-xiaoya", "media"]
SKIP_SUFFIX = (".pyc", ".pyo", ".log", ".db", ".tar.bz2")


def connect(host: str) -> paramiko.SSHClient:
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(host, username=USER, password=PASS, timeout=20, banner_timeout=20)
    return c


def _exec(c: paramiko.SSHClient, full: str, timeout: int, quiet: bool,
          feed_password: bool = False):
    stdin, stdout, stderr = c.exec_command(full, timeout=timeout)
    if feed_password:
        stdin.write(PASS + "\n")
        stdin.flush()
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    rc = stdout.channel.recv_exit_status()
    if not quiet:
        if out.strip():
            print(out.rstrip()[-4000:])
        if err.strip():
            print("[stderr] " + err.rstrip()[-1500:])
    return rc, out, err


def run(c: paramiko.SSHClient, cmd: str, timeout: int = 900, quiet: bool = False):
    """普通命令（不含 sudo）。"""
    return _exec(c, cmd, timeout, quiet)


def sudo_shell(c: paramiko.SSHClient, script: str, timeout: int = 900,
               quiet: bool = False):
    """以 root 执行一段多行脚本：script 用 base64 作为命令行参数传入，
    密码单独从 stdin 喂给 sudo -S，避免管道占用 stdin 导致 'a terminal is required'。"""
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    full = f"sudo -S -p '' bash -c 'echo {b64} | base64 -d | bash'"
    return _exec(c, full, timeout, quiet, feed_password=True)


def sudo_write(c: paramiko.SSHClient, path: str, text: str) -> None:
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    sudo_shell(c, f"mkdir -p {posixpath.dirname(path)}\n"
                  f"echo {b64} | base64 -d > {path}\n"
                  f"chmod 644 {path}\n", quiet=True)


def upload(c: paramiko.SSHClient) -> tuple[int, int]:
    sftp = c.open_sftp()

    def mkdirs(p: str) -> None:
        parts = p.strip("/").split("/")
        cur = ""
        for part in parts:
            cur += "/" + part
            try:
                sftp.stat(cur)
            except IOError:
                sftp.mkdir(cur)

    n = 0
    total = 0
    for rel in FILES:
        p = ROOT / rel
        if not p.exists():
            continue
        mkdirs(posixpath.dirname(posixpath.join(REMOTE, rel)))
        sftp.put(str(p), posixpath.join(REMOTE, rel))
        n += 1
        total += p.stat().st_size
    for d in DIRS:
        src = ROOT / d
        if not src.exists():
            continue
        for p in sorted(src.rglob("*")):
            if not p.is_file() or p.suffix in SKIP_SUFFIX or "__pycache__" in p.parts:
                continue
            rel = p.relative_to(ROOT).as_posix()
            dst = posixpath.join(REMOTE, rel)
            mkdirs(posixpath.dirname(dst))
            sftp.put(str(p), dst)
            n += 1
            total += p.stat().st_size
    sftp.close()
    return n, total


def verify(c: paramiko.SSHClient) -> bool:
    print("\n===== 健康检查 =====")
    rc, out, err = run(c, "systemctl is-active xft-brain; echo ---; "
                          "curl -s -m 5 http://127.0.0.1:8765/health; echo; echo ---; "
                          "curl -s -m 5 http://192.168.1.200:8765/health; echo; echo ---; "
                          "free -m | head -2; echo ---; systemctl show xft-brain -p "
                          "MemoryCurrent -p Restart -p ActiveState --no-pager")
    ok = '"ok":true' in out or '"ok": true' in out
    print("健康判定:", "OK" if ok else "FAIL")
    return ok


UNIT = f"""[Unit]
Description=XiaoFangTou AI Brain (LAN 192.168.1.200:8765)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={USER}
WorkingDirectory={REMOTE}
Environment=XFT_CONFIG={REMOTE}/config.yaml
ExecStart={REMOTE}/.venv/bin/python {REMOTE}/run_brain.py
Restart=always
RestartSec=5
StandardOutput=append:{REMOTE}/brain.log
StandardError=append:{REMOTE}/brain.log

[Install]
WantedBy=multi-user.target
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--skip-pip", action="store_true")
    args = ap.parse_args()
    if not PASS:
        print("错误: 请设置 XFT_SSH_PASS 环境变量", file=sys.stderr)
        raise SystemExit(1)
    c = connect(HOST)
    if args.verify:
        ok = verify(c)
        c.close()
        raise SystemExit(0 if ok else 1)

    print("=== 1/6 上传源码与模型 ===")
    run(c, f"mkdir -p {REMOTE}", quiet=True)
    n, total = upload(c)
    print(f"已上传 {n} 个文件 / {total/1e6:.1f} MB")

    if not args.skip_pip:
        print("\n=== 2/6 安装 python venv / pip ===")
        rc, out, err = run(c, "python3 -m pip --version", quiet=True)
        if rc != 0:
            sudo_shell(c, "apt-get update -qq\n"
                          "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "
                          "python3-pip python3-venv\n", timeout=900)
        run(c, f"python3 -m venv --clear {REMOTE}/.venv", timeout=180)

        print("\n=== 3/6 安装 Python 依赖（可能数分钟） ===")
        pip = f"{REMOTE}/.venv/bin/pip"
        rc, out, err = run(c, f"{pip} install -q --upgrade pip && "
                              f"{pip} install -r {REMOTE}/requirements.txt",
                           timeout=1800, quiet=True)
        if rc != 0:
            print("默认源失败(" + err.strip()[-300:] + ")，改用清华镜像重试")
            rc, out, err = run(c, f"{pip} install -r {REMOTE}/requirements.txt "
                                  "-i https://pypi.tuna.tsinghua.edu.cn/simple",
                              timeout=1800, quiet=True)
            if rc != 0:
                print("依赖安装失败: " + (out + err)[-2000:], file=sys.stderr)
                c.close()
                raise SystemExit(1)
        print("依赖安装完成")
        rc, out, err = run(c, f"{pip} list --format=freeze | "
                              "grep -iE 'fastapi|uvicorn|sherpa|edge|opencv|numpy|yaml|httpx'",
                           quiet=True)
        print(out.strip())

    print("\n=== 4/6 配置 ===")
    run(c, f"mkdir -p {REMOTE}/deploy/memory {REMOTE}/media", quiet=True)
    run(c, f"chmod 600 {REMOTE}/config.yaml", quiet=True)
    sudo_write(c, f"/etc/systemd/system/{SERVICE}", UNIT)

    print("\n=== 5/6 启动 systemd 服务 ===")
    # enable --now 对已在运行的服务不会重启，增量部署必须显式 restart 才能加载新代码
    sudo_shell(c, "systemctl daemon-reload\nsystemctl enable xft-brain\n"
                  "systemctl restart xft-brain\n", timeout=180)
    run(c, "sleep 10; systemctl is-active xft-brain; "
           "systemctl status xft-brain --no-pager -l | tail -12", timeout=180)

    print("\n=== 6/6 验证 ===")
    ok = verify(c)
    if not ok:
        print("\n[日志] " + run(c, f"tail -40 {REMOTE}/brain.log", quiet=True)[1][-3000:])
    c.close()
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""小方头 USB 通道 / PC 大脑开机自愈守护（第 33 章）。

背景：设备端固定走 127.0.0.1 回环，链路依赖
  adb reverse tcp:8765 tcp:8765   （设备访问 PC 大脑）
  adb forward tcp:8899 tcp:8899   （PC 大脑访问设备 XRobotHub）
设备或 PC 重启后两条映射都会消失，PC 大脑也不会自动拉起，于是开机后
「大模型连不上、不能对话」。本守护常驻轮询，自动完成：

  1. 等设备上线（adb devices 出现 device 状态）
  2. 重设 reverse / forward（幂等，串行执行避免 adb 卡死）
  3. 拉起并保活 run_brain.py（进程退出或 /health 失败即重启）
  4. 每轮记录通道与大脑健康状态到 deploy/brain_guard.log

用法：
  python deploy/brain_guard.py                # 常驻守护（前台）
  python deploy/brain_guard.py --once         # 只做一次通道建立 + 拉起大脑
  python deploy/brain_guard.py --no-brain     # 只管通道，不管大脑进程
  python deploy/brain_guard.py --install-startup   # 注册 Windows 登录自启
  python deploy/brain_guard.py --uninstall-startup
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "deploy" / "brain_guard.log"
ADB_ENV = "XFT_ADB"
DEV = Path(os.environ.get("XFT_DEV_DIR", str(Path.home() / "xiaofangtou-dev")))
ADB_FALLBACK = DEV / "android-sdk" / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
STARTUP_NAME = "XiaoFangTouBrainGuard.bat"
BRAIN_GRACE_S = 20.0          # 大脑启动宽限期，实测首次就绪约 10~15s
POLL_S = 8.0
CHANNEL_CHECK_S = 30.0        # 通道正常时的幂等核验间隔，降低 adb 压力
ADB_TIMEOUT = 12.0
SERIAL: str | None = None       # 解析出的设备序列号；带 -s 可避开 adb 多设备/转发卡死


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def find_adb() -> str:
    p = os.environ.get(ADB_ENV)
    if p and Path(p).exists():
        return p
    if ADB_FALLBACK.exists():
        return str(ADB_FALLBACK)
    from shutil import which
    w = which("adb")
    if w:
        return w
    raise FileNotFoundError("找不到 adb，请设置 XFT_ADB 环境变量指向 adb.exe")


def no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def adb_raw(adb_exe: str, *args: str, timeout: float = ADB_TIMEOUT) -> subprocess.CompletedProcess:
    cmd = [adb_exe]
    if SERIAL and args and args[0] != "devices":
        cmd += ["-s", SERIAL]
    cmd += list(args)
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=no_window())


def adb(adb_exe: str, *args: str) -> subprocess.CompletedProcess:
    """串行执行单条 adb 命令；超时即重启 adb server 自愈再重试一次。

    实测 Windows 上 adb 客户端偶发与 server 死锁（forward/reverse --list 尤甚），
    仅杀客户端不够，必须 kill-server 后重建映射。
    """
    try:
        return adb_raw(adb_exe, *args)
    except subprocess.TimeoutExpired:
        log(f"adb 命令超时({args[0] if args else ''})，彻底清理 adb 进程并自愈")
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/IM", "adb.exe"],
                               capture_output=True, timeout=8)
            else:
                subprocess.run(["pkill", "-f", "adb"], capture_output=True, timeout=8)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.0)
        try:
            adb_raw(adb_exe, "start-server", timeout=10)
        except Exception as exc:  # noqa: BLE001
            log(f"adb start-server 异常: {exc}")
        return adb_raw(adb_exe, *args)


def device_online(adb_exe: str) -> bool:
    global SERIAL
    try:
        out = adb(adb_exe, "devices").stdout
    except Exception as exc:  # noqa: BLE001
        log(f"adb devices 异常: {exc}")
        return False
    for ln in out.splitlines()[1:]:
        if "\tdevice" in ln:
            SERIAL = ln.split("\t")[0].strip()
            return True
    SERIAL = None
    return False


def mappings(adb_exe: str) -> tuple[bool, bool]:
    try:
        rev = adb(adb_exe, "reverse", "--list").stdout
        fwd = adb(adb_exe, "forward", "--list").stdout
    except Exception as exc:  # noqa: BLE001
        log(f"查询端口映射异常: {exc}")
        return False, False
    return "tcp:8765" in rev, "tcp:8899" in fwd


def ensure_mappings(adb_exe: str) -> bool:
    """幂等建立两条映射；不依赖 --list 查询（实测建立后立即查询易触发 adb 阻塞）。"""
    ok = True
    for args in (("reverse", "tcp:8765", "tcp:8765"),
                 ("forward", "tcp:8899", "tcp:8899")):
        try:
            r = adb(adb_exe, *args)
            if r.returncode != 0:
                log(f"{args[0]} 失败: {str(r.stderr)[:120]}")
                ok = False
            else:
                log("已确保 adb " + " ".join(args))
        except Exception as exc:  # noqa: BLE001
            log(f"{args[0]} 异常: {exc}")
            ok = False
    return ok


def brain_healthy() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/health", timeout=2.0) as r:
            body = r.read(4096).decode("utf-8", "replace").replace(" ", "")
            return r.status == 200 and '"ok":true' in body
    except Exception:  # noqa: BLE001
        return False


class BrainProcess:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        if not self.enabled:
            return
        self.stop()
        try:
            self.proc = subprocess.Popen(
                [sys.executable, str(ROOT / "run_brain.py")], cwd=str(ROOT),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=no_window())
            self.started_at = time.time()
            log(f"已拉起 PC 大脑 pid={self.proc.pid}")
        except Exception as exc:  # noqa: BLE001
            log(f"拉起大脑失败: {exc}")

    def stop(self) -> None:
        if self.alive():
            try:
                self.proc.terminate()  # type: ignore[union-attr]
                self.proc.wait(timeout=5)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()  # type: ignore[union-attr]
                except Exception:
                    pass
            log("已停止旧大脑进程")
        self.proc = None

    def check(self) -> None:
        if not self.enabled:
            return
        if not self.alive():
            # 守护重启或上次实例残留时，可能已有健康大脑占用 8765；
            # 直接接管即可，避免反复拉起重复进程导致端口争用空转。
            if brain_healthy():
                return
            log("大脑进程已退出，重新拉起")
            self.start()
            return
        if brain_healthy():
            return
        # 宽限期内不判定失败，避免大脑刚启动时反复重启
        if time.time() - self.started_at < BRAIN_GRACE_S:
            return
        log("/health 连续不可用，重启大脑")
        self.start()


def startup_dir() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def install_startup() -> None:
    target = startup_dir() / STARTUP_NAME
    py = sys.executable.replace("\\", "/")
    script = (ROOT / "deploy" / "brain_guard.py").as_posix()
    content = (f'@echo off\r\n'
               f'start "" /min "{py}" "{script}"\r\n')
    target.write_text(content, encoding="ascii")
    log(f"已注册登录自启: {target}")


def uninstall_startup() -> None:
    target = startup_dir() / STARTUP_NAME
    if target.exists():
        target.unlink()
        log(f"已移除登录自启: {target}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="只执行一次然后退出")
    ap.add_argument("--no-brain", action="store_true", help="只管理端口映射")
    ap.add_argument("--install-startup", action="store_true")
    ap.add_argument("--uninstall-startup", action="store_true")
    args = ap.parse_args()
    if args.install_startup:
        install_startup()
        return
    if args.uninstall_startup:
        uninstall_startup()
        return

    adb_exe = find_adb()
    brain = BrainProcess(not args.no_brain)
    log(f"守护启动 adb={adb_exe} brain={'on' if brain.enabled else 'off'}")
    last_state = ""
    channel_ok = False
    last_channel_check = 0.0
    while True:
        try:
            now = time.time()
            if device_online(adb_exe):
                # 通道正常时每 30s 幂等核验一次，避免高频 adb 命令压垮 adbd
                if not channel_ok or now - last_channel_check >= CHANNEL_CHECK_S:
                    channel_ok = ensure_mappings(adb_exe)
                    last_channel_check = now
                if channel_ok:
                    brain.check()
                state = f"device=online channel={'ok' if channel_ok else 'broken'} " \
                        f"brain={'alive' if brain.alive() else 'down'} " \
                        f"health={'ok' if brain_healthy() else 'down'}"
                if state != last_state:
                    log(state)
                    last_state = state
            else:
                channel_ok = False
                if last_state != "device=offline":
                    log("device=offline 等待设备上线")
                    last_state = "device=offline"
                # 设备离线时停掉大脑，避免它反复报 8899 连接失败
                if brain.alive():
                    brain.stop()
        except Exception as exc:  # noqa: BLE001
            log(f"守护轮询异常: {exc}")
        if args.once:
            return
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()

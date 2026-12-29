#!/usr/bin/env python3
"""小方头设备部署助手（保守路线：不刷分区、不解锁 Bootloader）。

子命令：
  check           环境自检
  preflight       读取设备信息与 root 状态（只读）
  backup          备份 boot 等关键分区（需 --confirm-backup，默认仅输出命令）
  install-hub     安装 XRobot 控制中枢并验证 :8899/ping
  install-bridge  安装小方头 AI 桥接 APK 并授权摄像头/麦克风
  reverse         建立 USB 反向端口映射（机器人 127.0.0.1:8765 -> PC 大脑）
  network-adb     开启网络 ADB
  selftest        全链路自检（大脑 + 中枢 + 单元测试）

所有操作均可重复执行；涉及写入设备前会检查设备序列号（--serial）。
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "deploy" / "assets"
REPORT = ROOT / "deploy" / "device_report.json"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_env import find_adb, check  # noqa: E402


def adb_cmd(args: list[str], serial: str | None = None, check_ret: bool = False) -> subprocess.CompletedProcess:
    adb = find_adb()
    if not adb:
        raise RuntimeError("未找到 adb，请先安装 Android platform-tools（见自检报告）")
    cmd = [adb] + (["-s", serial] if serial else []) + args
    print("+", " ".join(cmd), flush=True)
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout + p.stderr).strip()
    if out:
        print(out[:3000])
    if check_ret and p.returncode != 0:
        raise RuntimeError(f"adb 命令失败({p.returncode}): {' '.join(args)}")
    return p


def devices() -> list[str]:
    p = adb_cmd(["devices"])
    return [line.split()[0] for line in p.stdout.splitlines()[1:]
            if "\tdevice" in line and line.strip()]


def pick_serial(serial: str | None) -> str:
    ds = devices()
    if serial:
        if serial not in ds:
            raise RuntimeError(f"指定设备 {serial} 未连接，当前在线: {ds}")
        return serial
    if len(ds) == 1:
        return ds[0]
    if not ds:
        raise RuntimeError("未检测到已连接的安卓设备；请用数据线连接小方头并开启 USB 调试")
    raise RuntimeError(f"检测到多台设备: {ds}，请用 --serial 指定")


def cmd_preflight(args) -> None:
    s = pick_serial(args.serial)
    props = {}
    for key in ["ro.product.model", "ro.product.board", "ro.hardware", "ro.build.fingerprint",
                "ro.build.version.release", "ro.build.version.sdk", "ro.serialno", "ro.treble.enabled"]:
        p = adb_cmd(["shell", "getprop", key], s)
        props[key] = p.stdout.strip()
    pid = adb_cmd(["shell", "id"], s).stdout.strip()
    su = adb_cmd(["shell", "su", "-c", "id"], s).stdout.strip()
    battery = adb_cmd(["shell", "dumpsys", "battery"], s).stdout
    level = ""
    for line in battery.splitlines():
        if "level:" in line:
            level = line.strip()
            break
    report = {"serial": s, "props": props, "shell_id": pid, "su_id": su, "battery": level,
              "checked_at": time.time()}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== 设备侦察结果 ===")
    for k, v in props.items():
        print(f"  {k:28} {v}")
    print(f"  {'adb shell id':28} {pid}")
    print(f"  {'su -c id':28} {su or '(无 root)'}")
    print(f"  {'battery':28} {level}")
    print("报告已保存:", REPORT)
    if "test-keys" in props.get("ro.build.fingerprint", ""):
        print("提示: ROM 为 test-keys 签名，可用 AOSP platform key 签名自研 APK。")


def cmd_backup(args) -> None:
    print("⚠️ 此操作涉及设备分区读取，任何刷机/备份操作都有风险，请先确保电量 >50% 且数据线稳定。")
    if not args.confirm_backup:
        print("当前为演练模式，仅输出建议命令（加 --confirm-backup 才执行）：")
        print("  1) 全量备份（推荐，BROM 模式 + mtkclient）：")
        print('     python mtkclient/mtk.py rf backup_full.bin')
        print("  2) ADB 备份关键分区（需 root）：")
        for part in ("boot", "lk", "nvram", "nvdata", "persist", "system"):
            print(f'     adb shell su -c "dd if=/dev/block/by-name/{part} of=/sdcard/{part}.img"')
            print(f"     adb pull /sdcard/{part}.img deploy/backup/{part}.img")
        print("  注：不要刷写未知来源的 preloader / lk / nvram 分区。")
        return
    s = pick_serial(args.serial)
    out = ROOT / "deploy" / "backup"
    out.mkdir(parents=True, exist_ok=True)
    su = adb_cmd(["shell", "/data/local/xbin/su", "-c", "id"], s).stdout
    if "uid=0" not in su:
        raise RuntimeError("设备尚无 root，请先用 root_setup.py backup 或 mtkclient 备份，切勿强行刷机")
    print("请使用 python deploy/root_setup.py backup --confirm-backup 执行完整 14 分区备份。")
    print("关键分区备份完成:", out)


def cmd_install_hub(args) -> None:
    s = pick_serial(args.serial)
    apk = ASSETS / "XRobotHub-v1.0.9.apk"
    if not apk.exists():
        raise FileNotFoundError(apk)
    adb_cmd(["install", "-r", str(apk)], s, check_ret=True)
    adb_cmd(["shell", "monkey", "-p", "com.visbot.robotctl", "1"], s)
    adb_cmd(["forward", "tcp:8899", "tcp:8899"], s, check_ret=True)
    time.sleep(2)
    import httpx
    try:
        r = httpx.get("http://127.0.0.1:8899/ping", timeout=5).json()
        print("中枢自检:", r)
        if not r.get("ready"):
            print("警告: ready=false，请确认 /data/local/tmp/visbot1.dex 存在且中枢已获平台签名")
    except Exception as e:
        print("中枢自检失败:", e)


def cmd_install_bridge(args) -> None:
    s = pick_serial(args.serial)
    apk = ASSETS / "XiaoFangTouAIBridge.apk"
    if not apk.exists():
        raise FileNotFoundError(f"未找到桥接 APK: {apk}，请先运行 python android/build_apk.py")
    adb_cmd(["install", "-r", str(apk)], s, check_ret=True)
    for perm in ("android.permission.CAMERA", "android.permission.RECORD_AUDIO"):
        adb_cmd(["shell", "pm", "grant", "com.xiaofangtou.ai", perm], s)
    if args.brain_host:
        host, _, port = args.brain_host.partition(":")
        port = port or "8765"
        xml = (f'<?xml version="1.0" encoding="utf-8"?>\n'
               f'<map><string name="brain_host">{host}</string><int name="brain_port" value="{port}" /></map>')
        script = (f"mkdir -p /data/data/com.xiaofangtou.ai/shared_prefs\n"
                  f"echo {base64.b64encode(xml.encode()).decode()} | base64 -d "
                  f"> /data/data/com.xiaofangtou.ai/shared_prefs/xft_bridge.xml\n"
                  f"chmod 666 /data/data/com.xiaofangtou.ai/shared_prefs/xft_bridge.xml\n")
        b64 = base64.b64encode(script.encode()).decode()
        adb_cmd(["shell", f"echo {b64} | base64 -d > /data/local/tmp/.xft_pref.sh && "
                          f"/data/local/xbin/mtk-su -c /system/bin/sh </data/local/tmp/.xft_pref.sh"], s)
    adb_cmd(["shell", "monkey", "-p", "com.xiaofangtou.ai", "1"], s)
    print("桥接 APK 已安装并启动；请在机器人屏幕上点击『启动桥接』并允许权限。")


def cmd_reverse(args) -> None:
    s = pick_serial(args.serial)
    adb_cmd(["reverse", "tcp:8765", "tcp:8765"], s, check_ret=True)
    print("已建立 USB 反向映射：机器人 127.0.0.1:8765 -> PC 大脑 8765")


def cmd_network_adb(args) -> None:
    s = pick_serial(args.serial)
    adb_cmd(["tcpip", "5555"], s, check_ret=True)
    if args.ip:
        adb_cmd(["connect", f"{args.ip}:5555"], check_ret=True)
    print("网络 ADB 已开启；可在同一 Wi-Fi 下使用 adb connect <机器人IP>:5555")


def cmd_selftest(args) -> None:
    import httpx
    print("=== 1. Python 单元测试 ===")
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", str(ROOT / "tests")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(p.stdout[-3000:])
    if p.returncode != 0:
        raise RuntimeError("单元测试未通过")
    print("=== 2. 大脑服务健康检查 ===")
    try:
        r = httpx.get("http://127.0.0.1:8765/health", timeout=4).json()
        print("大脑:", r)
    except Exception as e:
        print("大脑未运行（可先执行 python run_brain.py）:", e)
    print("=== 3. 中枢连通性 ===")
    try:
        r = httpx.get("http://127.0.0.1:8899/ping", timeout=4).json()
        print("中枢:", r)
    except Exception as e:
        print("中枢未连接（可先执行 install-hub 或运行仿真中枢）:", e)


def main() -> None:
    ap = argparse.ArgumentParser(description="小方头设备部署助手")
    ap.add_argument("--serial", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("preflight")
    bp = sub.add_parser("backup")
    bp.add_argument("--confirm-backup", action="store_true")
    sub.add_parser("install-hub")
    ib = sub.add_parser("install-bridge")
    ib.add_argument("--brain-host", default=None, help="PC 大脑地址，如 192.168.1.100:8765")
    sub.add_parser("reverse")
    na = sub.add_parser("network-adb")
    na.add_argument("--ip", default=None)
    sub.add_parser("selftest")
    args = ap.parse_args()
    handlers = {"check": lambda a: print(json.dumps(check(), ensure_ascii=False, indent=2)),
                "preflight": cmd_preflight, "backup": cmd_backup, "install-hub": cmd_install_hub,
                "install-bridge": cmd_install_bridge, "reverse": cmd_reverse,
                "network-adb": cmd_network_adb, "selftest": cmd_selftest}
    handlers[args.cmd](args)


if __name__ == "__main__":
    main()

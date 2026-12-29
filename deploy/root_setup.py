#!/usr/bin/env python3
"""小方头 root 权限与系统控制器直连 / 防待机保活助手（保守、可回退）。

子命令：
  check          只读检查 root / Magisk / 系统控制器 / 防待机状态
  backup         备份 boot 等关键分区（需 --confirm-backup，默认演练）
  flash-boot     校验并刷入本地 Magisk 修补的 root后的boot.bin（需 --confirm-flash --backup-done）
  dex-check      检查 /data/local/tmp/visbot1.dex 并给出提取指引
  install-keeper 安装 Magisk 开机守护模块（防待机/自愈/直连保障）
  apply          立即应用防待机与白名单（不重启）
  status         查看守护状态与日志
  remove-keeper  卸载守护模块并恢复原厂 60s 熄屏
  systemize      将双 APK 装为 /system/priv-app 常驻系统应用（需 --confirm-systemize）

所有写操作都要求设备已 root；刷 boot 前必须先备份。
"""
from __future__ import annotations
import os

import argparse
import base64
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
ASSETS = DEPLOY / "assets"
MODULE = DEPLOY / "magisk" / "xft_ai_keeper"
# 可选的第三方 Root 资料目录（不随仓库分发），与 check_env.py 共用同一环境变量
LOCAL_ROOT = Path(os.environ.get("XFT_ROOT_DOC_DIR", str(ROOT / "third_party" / "root-guide")))
BOOT_IMG = LOCAL_ROOT / "2.小方头root" / "root后的boot.bin"
MAGISK_APK = LOCAL_ROOT / "2.小方头root" / "Magisk-Stable-28100.apk"
UNLOCK_ZIP = LOCAL_ROOT / "2.小方头root" / "解BL工具和刷机驱动.zip"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deploy import adb_cmd, pick_serial  # noqa: E402


BY_NAME = "/dev/block/platform/soc/11120000.mmc/by-name"
SU_BIN = "/data/local/xbin/su"
MTK_SU = "/data/local/xbin/mtk-su"
REMOTE_SCRIPT = "/data/local/tmp/.xft_root_cmd.sh"


def su(args: list[str] | str, serial: str | None = None, check_ret: bool = False) -> subprocess.CompletedProcess:
    """在设备上以 root 执行脚本。

    本机采用 CVE-2020-0069 免解锁 root（mtk-su r23），/data/local/xbin/su 为兼容包装。
    为避免远端 shell 对引号/管道的二次解析，脚本经 base64 写入设备后由 root shell 执行。
    """
    script = args if isinstance(args, str) else "\n".join(args)
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    adb_cmd(["shell", f"echo {b64} | base64 -d > {REMOTE_SCRIPT}"], serial, check_ret=True)
    # CVE-2020-0069 连续触发存在 CMDQ 竞争，失败后稍等重试
    p = None
    for attempt in range(3):
        p = adb_cmd(["shell", f"{MTK_SU} -c /system/bin/sh <{REMOTE_SCRIPT}"],
                    serial, check_ret=False)
        if p.returncode == 0:
            time.sleep(0.25)
            return p
        time.sleep(0.5)
    if check_ret and p is not None and p.returncode != 0:
        raise RuntimeError(f"root 命令失败({p.returncode}): {script[:160]}")
    return p


def require_root(serial: str | None) -> str:
    out = su(["id"], serial).stdout.strip()
    if "uid=0" not in out:
        raise RuntimeError("设备尚无 root 权限；请先按 flash-boot 刷入 root后的boot.bin")
    return out


def verify_boot_image(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"未找到本地 root 镜像: {path}")
    b = path.read_bytes()
    if b[:8] != b"ANDROID!":
        raise ValueError("不是合法的 Android boot 镜像（magic 不为 ANDROID!）")
    (kernel_size, _, ramdisk_size, _, _, _, _, page_size, hdr_ver) = struct.unpack("<IIIIIIIII", b[8:44])
    if kernel_size <= 0 or ramdisk_size <= 0 or page_size <= 0:
        raise ValueError("boot 镜像头字段异常")
    rd_off = page_size + ((kernel_size + page_size - 1) // page_size) * page_size
    if b[rd_off:rd_off + 3] != b"\x1f\x8b\x08":
        raise ValueError("ramdisk 不是 gzip 格式，镜像可能损坏")
    import gzip
    ramdisk = gzip.decompress(b[rd_off:rd_off + ramdisk_size])
    has_magisk = b"magisk" in ramdisk and b"magiskpolicy" in ramdisk
    return {
        "path": str(path), "size": len(b), "page_size": page_size,
        "kernel_size": kernel_size, "ramdisk_size": ramdisk_size,
        "header_version": hdr_ver, "magisk_patched": has_magisk,
        "sha256": hashlib.sha256(b).hexdigest(),
    }


def cmd_check(args) -> None:
    s = pick_serial(args.serial)
    info = {"serial": s}
    info["adb_shell_id"] = adb_cmd(["shell", "id"], s).stdout.strip()
    info["su_id"] = su(["id"], s).stdout.strip()
    info["root"] = "uid=0" in info["su_id"]
    info["root_method"] = "CVE-2020-0069 (mtk-su r23, bootless)" if info["root"] else "未取得"
    info["magisk_version"] = "N/A (bootless root)" if info["root"] else adb_cmd(["shell", "magisk -V"], s).stdout.strip()
    for key in ["ro.build.fingerprint", "ro.build.version.release", "ro.boot.flash.locked", "ro.boot.vbmeta.device_state"]:
        info[key] = adb_cmd(["shell", "getprop", key], s).stdout.strip()
    info["boot_block"] = su([f"ls -l {BY_NAME}/boot"], s).stdout.strip()
    info["screen_off_timeout"] = adb_cmd(["shell", "settings", "get", "system", "screen_off_timeout"], s).stdout.strip()
    info["deviceidle"] = su(["dumpsys deviceidle | grep -E 'mState|whitelist' | head -8"], s).stdout.strip()
    info["visbot1_dex"] = su(["ls -l /data/local/tmp/visbot1.dex"], s).stdout.strip() or "MISSING"
    info["keeper_module"] = su(["ls -d /data/local/xbin/xft_keeper"], s).stdout.strip() or "NOT INSTALLED"
    info["hub_process"] = adb_cmd(["shell", "pidof", "com.visbot.robotctl"], s).stdout.strip() or "DOWN"
    info["bridge_process"] = adb_cmd(["shell", "pidof", "com.xiaofangtou.ai"], s).stdout.strip() or "DOWN"
    print(json.dumps(info, ensure_ascii=False, indent=2))


def cmd_backup(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    parts = ("boot", "lk", "lk2", "seccfg", "nvram", "persist", "proinfo",
             "protect1", "protect2", "tee1", "tee2", "recovery", "logo", "para")
    if not args.confirm_backup:
        print("演练模式（加 --confirm-backup 才执行）。建议备份命令：")
        for part in parts:
            print(f"  dd if={BY_NAME}/{part} of=/data/local/tmp/xft_backup/{part}.img bs=1048576 </dev/null")
        print("  更彻底的 BROM 全量备份：解BL工具和刷机驱动.zip 中的 mtkclient v2.0.exe")
        return
    out = DEPLOY / "backup"
    out.mkdir(parents=True, exist_ok=True)
    su([f"mkdir -p /data/local/tmp/xft_backup; "
        + "; ".join(f"dd if={BY_NAME}/{p} of=/data/local/tmp/xft_backup/{p}.img bs=1048576 </dev/null >/dev/null 2>&1"
                    for p in parts)
        + "; chmod 644 /data/local/tmp/xft_backup/*"], s, check_ret=True)
    adb_cmd(["pull", "/data/local/tmp/xft_backup/.", str(out)], s, check_ret=True)
    print("备份完成:", out)


def cmd_flash_boot(args) -> None:
    meta = verify_boot_image(BOOT_IMG)
    print("本地 root boot 镜像校验:", json.dumps(meta, ensure_ascii=False, indent=2))
    if not meta["magisk_patched"]:
        raise RuntimeError("该 boot 镜像未检出 Magisk 组件，拒绝刷入")
    if not args.confirm_flash:
        print("\n演练模式。刷入前必须：")
        print("  1) 电量 >50%，数据线稳定；2) 已完成全部分区备份（--confirm-backup）；")
        print("  3) 已解锁 Bootloader（本地资料：解BL工具和刷机驱动.zip 内 mtkclient v2.0.exe）。")
        print("  4) 已解 BL 的设备可执行：fastboot flash boot \"root后的boot.bin\" && fastboot reboot")
        print("  确认无误后加 --confirm-flash --backup-done 执行，或用 --flash-cmd 指定 mtkclient 命令。")
        return
    if not args.backup_done:
        raise RuntimeError("必须显式确认已完成备份：--backup-done")
    cmd = args.flash_cmd or f'"{args.fastboot}" flash boot "{BOOT_IMG}"'
    print("⚠️ 即将刷写 boot 分区，执行:", cmd)
    p = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print((p.stdout + p.stderr)[-3000:])
    if p.returncode != 0:
        raise RuntimeError(f"刷入失败({p.returncode})，请保持连接并用备份镜像恢复")
    if not args.no_reboot:
        subprocess.run(f'"{args.fastboot}" reboot', shell=True)
    print("boot 已刷入；开机后安装 Magisk-Stable-28100.apk 完成初始化，再运行 install-keeper。")


def cmd_dex_check(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    out = su(["ls -l /data/local/tmp/visbot1.dex"], s).stdout.strip()
    print("visbot1.dex:", out or "MISSING")
    if not out:
        print("""未找到 SDK dex。中枢需要 /data/local/tmp/visbot1.dex 才能直连底盘 MCU (ttyMT1)：
  1) 多数已 root 的机器该 dex 已就位；若缺失，需从本机 ROM 的 vdex 反优化提取
     （来源：/system/framework/ 或 /data/dalvik-cache/，工具见社区「小方头机器人超级工具箱」ROOT-README.md）。
  2) 仅可使用自己设备 ROM 提取的文件，勿使用第三方分发的 dex。
  3) 放好后执行：adb shell su -c 'chmod 666 /data/local/tmp/visbot1.dex'""")
    else:
        su(["chmod 666 /data/local/tmp/visbot1.dex"], s)
        print("已确保中枢可读 (chmod 666)。")


def cmd_install_keeper(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    remote = "/data/local/xbin/xft_keeper"
    state = f"{remote}/state"
    su([f"rm -rf {remote} && mkdir -p {remote} {state}"], s, check_ret=True)
    for name in ("module.prop", "service.sh", "keeper.sh", "uninstall.sh"):
        local = MODULE / name
        adb_cmd(["push", str(local), f"{remote}/{name}"], s, check_ret=True)
    su([f"chmod 755 {remote}/service.sh {remote}/keeper.sh {remote}/uninstall.sh",
        f"chmod 644 {remote}/module.prop"], s, check_ret=True)
    opts = []
    if args.fake_unplugged:
        opts.append("FAKE_UNPLUGGED=1")
    if args.no_keep_screen:
        opts.append("KEEP_SCREEN=0")
    if args.interval:
        opts.append(f"WATCHDOG_INTERVAL={args.interval}")
    if opts:
        su([f"printf '%s\\n' {' '.join(repr(x) for x in opts)} > {state}/opts.conf"], s)
    su([f"sh {remote}/keeper.sh boot"], s)
    print("防待机守护已安装并立即生效（一次性 root 设置，无常驻 mtk-su 进程）。")
    print("开机自启：由桥接 APK 的 BootReceiver/BridgeService 触发 keeper.sh boot。")


def cmd_apply(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    su(["sh /data/local/xbin/xft_keeper/keeper.sh apply"], s, check_ret=True)
    print("防待机与白名单已立即应用。")


def cmd_status(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    su(["sh /data/local/xbin/xft_keeper/keeper.sh status"], s)


def cmd_remove_keeper(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    su(["sh /data/local/xbin/xft_keeper/uninstall.sh",
        "rm -rf /data/local/xbin/xft_keeper"], s, check_ret=True)
    print("守护模块已卸载，屏幕超时恢复为 60000ms；APK 保留不变。")


def cmd_systemize(args) -> None:
    s = pick_serial(args.serial)
    require_root(s)
    if not args.confirm_systemize:
        print("演练模式。将把两个平台签名的 APK 放入 /system/priv-app 并设为 persistent 常驻系统应用：")
        print("  /system/priv-app/XRobotHub/XRobotHub.apk")
        print("  /system/priv-app/XiaoFangTouAI/XiaoFangTouAI.apk")
        print("加 --confirm-systemize 执行；卸载只需删除对应目录并重启。")
        return
    pairs = [("XRobotHub-v1.0.9.apk", "XRobotHub", "XRobotHub.apk"),
             ("XiaoFangTouAIBridge.apk", "XiaoFangTouAI", "XiaoFangTouAI.apk")]
    # 先以普通方式安装，获取已解析的 APK 路径或直接推送；priv-app 需可读可执行 644
    su(["mount -o remount,rw /system"], s, check_ret=True)
    for asset, folder, target in pairs:
        local = ASSETS / asset
        if not local.exists():
            raise FileNotFoundError(local)
        su([f"mkdir -p /system/priv-app/{folder}"], s, check_ret=True)
        adb_cmd(["push", str(local), f"/system/priv-app/{folder}/{target}"], s, check_ret=True)
        su([f"chmod 644 /system/priv-app/{folder}/{target}"], s, check_ret=True)
    su(["mount -o remount,ro /system"], s)
    print("已安装为系统(priv-app)应用，建议重启后验证 persistent 与 :8899/ping。")


def main() -> None:
    ap = argparse.ArgumentParser(description="小方头 root 与防待机保活助手")
    ap.add_argument("--serial", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    bp = sub.add_parser("backup")
    bp.add_argument("--confirm-backup", action="store_true")
    fp = sub.add_parser("flash-boot")
    fp.add_argument("--confirm-flash", action="store_true")
    fp.add_argument("--backup-done", action="store_true")
    fp.add_argument("--fastboot", default=os.environ.get("XFT_FASTBOOT",
                     str(Path.home() / "xiaofangtou-dev" / "android-sdk" / "platform-tools" / "fastboot.exe")))
    fp.add_argument("--flash-cmd", default=None, help="自定义刷写命令（如 mtkclient 命令行）")
    fp.add_argument("--no-reboot", action="store_true")
    sub.add_parser("dex-check")
    kp = sub.add_parser("install-keeper")
    kp.add_argument("--fake-unplugged", dest="fake_unplugged", action="store_true", default=True,
                    help="伪装未充电（默认开启）：永久关闭原厂充电时不可操作限制")
    kp.add_argument("--keep-charging-mode", dest="fake_unplugged", action="store_false",
                    help="恢复原厂充电模式限制")
    kp.add_argument("--no-keep-screen", action="store_true")
    kp.add_argument("--interval", type=int, default=20)
    sub.add_parser("apply")
    sub.add_parser("status")
    sub.add_parser("remove-keeper")
    sp = sub.add_parser("systemize")
    sp.add_argument("--confirm-systemize", action="store_true")
    args = ap.parse_args()
    handlers = {
        "check": cmd_check, "backup": cmd_backup, "flash-boot": cmd_flash_boot,
        "dex-check": cmd_dex_check, "install-keeper": cmd_install_keeper,
        "apply": cmd_apply, "status": cmd_status, "remove-keeper": cmd_remove_keeper,
        "systemize": cmd_systemize,
    }
    handlers[args.cmd](args)


if __name__ == "__main__":
    main()

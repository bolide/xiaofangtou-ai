#!/usr/bin/env python3
"""部署前环境自检：不改动系统、不接触设备。"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEV = Path(os.environ.get("XFT_DEV_DIR", str(Path.home() / "xiaofangtou-dev")))
ASSETS = ROOT / "deploy" / "assets"

REQUIRED_PKGS = ["fastapi", "uvicorn", "httpx", "pydantic", "numpy", "cv2", "pytest", "yaml", "websockets", "edge_tts"]


def find_adb() -> str | None:
    env = os.environ.get("ADB_PATH")
    if env and Path(env).exists():
        return env
    bundled = ROOT / "third_party" / "platform-tools"
    candidates = [shutil.which("adb"),
                  str(bundled / ("adb.exe" if os.name == "nt" else "adb")),
                  str(DEV / "android-sdk" / "platform-tools" / "adb.exe"),
                  str(DEV / "platform-tools" / "adb.exe"), str(ASSETS / "adb.exe")]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) != 0


def check() -> dict:
    items: list[dict] = []

    def add(name: str, ok: bool, detail: str, level: str = "FAIL"):
        status = "PASS" if ok else level
        items.append({"name": name, "status": status, "detail": detail})

    add("Python", sys.version_info >= (3, 10), f"{sys.version.split()[0]} (需 >=3.10)")
    missing = [p for p in REQUIRED_PKGS if importlib.util.find_spec(p) is None]
    add("Python 依赖", not missing, "全部就绪" if not missing else f"缺失: {', '.join(missing)}")
    adb = find_adb()
    add("ADB 工具", adb is not None, adb or "未找到 adb.exe，请安装 platform-tools", "WARN")
    add("JDK 17", (DEV / "jdk17" / "bin" / "javac.exe").exists(),
        str(DEV / "jdk17"), "WARN")
    add("Android SDK", (DEV / "android-sdk" / "platforms" / "android-27" / "android.jar").exists(),
        str(DEV / "android-sdk"), "WARN")
    add("AOSP platform key", (DEV / "platform.pk8").exists() and (DEV / "platform.x509.pem").exists(),
        "已就绪" if (DEV / "platform.pk8").exists() else "未下载", "WARN")
    add("XRobotHub APK", (ASSETS / "XRobotHub-v1.0.9.apk").exists(),
        str(ASSETS / "XRobotHub-v1.0.9.apk"), "WARN")
    add("桥接 APK", (ASSETS / "XiaoFangTouAIBridge.apk").exists(),
        "已编译" if (ASSETS / "XiaoFangTouAIBridge.apk").exists() else "待编译", "WARN")
    # 可选的第三方 Root 资料目录（不随仓库分发，仅用于本地自检提示）
    root_dir = Path(os.environ.get("XFT_ROOT_DOC_DIR", str(ROOT / "third_party" / "root-guide")))
    add("Magisk root boot", (root_dir / "2.小方头root" / "root后的boot.bin").exists(),
        str(root_dir / "2.小方头root" / "root后的boot.bin"), "WARN")
    add("Magisk App / 解BL包",
        (root_dir / "2.小方头root" / "Magisk-Stable-28100.apk").exists()
        and (root_dir / "2.小方头root" / "解BL工具和刷机驱动.zip").exists(),
        "本地资料已就绪", "WARN")
    add("fastboot", (DEV / "fastboot.exe").exists(), str(DEV / "fastboot.exe"), "WARN")
    add("防待机 Magisk 模块", (ROOT / "deploy" / "magisk" / "xft_ai_keeper" / "service.sh").exists(),
        "deploy/magisk/xft_ai_keeper", "WARN")
    add("大脑端口 8765", port_free(8765), "空闲" if port_free(8765) else "已被占用（可能大脑已在运行）", "WARN")
    add("中枢端口 8899", port_free(8899), "空闲" if port_free(8899) else "已被占用（可能 adb forward 已生效）", "WARN")
    return {"ok": all(i["status"] != "FAIL" for i in items), "items": items, "adb": adb}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    result = check()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print("=== 小方头智能系统 · 部署环境自检 ===")
    for i in result["items"]:
        print(f"[{i['status']:4}] {i['name']:20} {i['detail']}")
    print("\n结论:", "基础运行环境就绪" if result["ok"] else "存在阻塞项，请先修复 FAIL 条目")


if __name__ == "__main__":
    main()

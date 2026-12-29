#!/usr/bin/env python3
"""提交前敏感信息自检：扫描仓库文本，发现疑似密钥/凭据/环境指纹即失败。

用法：
  python scripts/check_secrets.py            # 扫描当前目录（默认仓库根）
  python scripts/check_secrets.py --strict   # 把「示例地址」也视为可疑
CI 中由 .github/workflows/ci.yml 调用。
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules"}
TEXT_EXT = {".py", ".java", ".yaml", ".yml", ".json", ".xml", ".md", ".txt", ".sh",
            ".html", ".cfg", ".ini", ".service", ".gradle", ".properties", ".prop",
            ".rc", ".example", ".gitignore", ""}

# (规则名, 正则, 说明)
RULES = [
    ("api_key", re.compile(r"sk-[A-Za-z0-9_\-]{24,}"), "疑似真实 API Key（示例占位请用 <YOUR_...> 或留空）"),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "私钥内容不得入库"),
    ("device_serial", re.compile(r"\bA10053[A-Z0-9]{10,}\b"), "设备序列号"),
    ("mac_address", re.compile(r"\b(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b"), "真实 MAC 地址（请写 <SERVER_MAC>）"),
    ("windows_home", re.compile(r"C:\\Users\\[A-Za-z0-9_.\-]+"), "硬编码本机 Windows 用户路径"),
    ("drive_abs_path", re.compile(r"[A-Za-z]:\\(?:CODE|Users|Documents|Desktop|Downloads|Projects|work)\\[A-Za-z0-9_.\-]+"),
     "硬编码本机盘符绝对路径（请用环境变量或相对路径）"),
    ("linux_home", re.compile(r"/home/[A-Za-z0-9_.\-]+/"), "硬编码本机 Linux 用户目录"),
    ("ssh_pass_value", re.compile(r"XFT_SSH_PASS\s*=\s*['\"]([^'\"]{4,})['\"]"), "SSH 口令字面值"),
    ("keystore_pass", re.compile(r"(?i)(pass:android|storepass\", \"android)"), "硬编码签名口令（请用 XFT_KEYSTORE_PASS）"),
    ("bearer", re.compile(r"(?i)Authorization:\s*Bearer\s+[A-Za-z0-9._\-]{20,}"), "Bearer Token"),
]

# 允许出现的地址：回环、通用网关、示例地址段（发布快照里已把真实地址替换为这些）
ALLOWED_IPS = {"127.0.0.1", "0.0.0.0", "192.168.1.1",
               "192.168.1.200", "192.168.1.201", "192.168.1.202",
               "192.168.1.203", "192.168.1.204", "192.168.1.205", "192.168.1.100"}
IP_RX = re.compile(r"\b(?:192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)\b")

FORBIDDEN_FILES = ("config.yaml", ".env", "xft_memory.db", "device_report.json",
                   "platform.p12", "platform.pk8", "platform.x509.pem")

# 随仓库分发的第三方二进制资产白名单（与 .gitignore 的 ! 例外保持一致）。
# 这些是模型权重、运行库与官方 adb 工具，许可见 third_party/NOTICE.md；
# 白名单之外的 .onnx/.apk/.exe 等一律视为不该入库的运行期或私有产物。
ALLOWED_BINARY_GLOBS = (
    "models/paraformer-zh-small/*",
    "models/tts-xiaoya/*",
    "deploy/assets/models/*.jar",
    "deploy/assets/models/jni/armeabi-v7a/*.so",
    "deploy/assets/models/standalone/*",
    "deploy/assets/models/standalone/aar_1214/jni/armeabi-v7a/*",
    "deploy/assets/XRobotHub-v1.0.9.apk",
    "third_party/platform-tools/*",
    "android/app/src/main/assets/avatar/*.jpg",
    "android/app/src/main/assets/avatar/*.png",
)


def is_allowed_binary(rel: str) -> bool:
    from fnmatch import fnmatch
    return any(fnmatch(rel, g) for g in ALLOWED_BINARY_GLOBS)


def iter_text_files():
    for root, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            p = Path(root) / name
            rel = p.relative_to(ROOT).as_posix()
            if p.suffix.lower() not in TEXT_EXT and name not in (".env.example", ".gitignore", "LICENSE"):
                continue
            if p.name == "check_secrets.py":
                continue  # 跳过自身，避免规则字面量误报
            yield rel, p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="示例地址也视为可疑")
    args = ap.parse_args()

    problems: list[str] = []
    for rel, p in iter_text_files():
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name, rx, msg in RULES:
            for m in rx.finditer(text):
                snippet = m.group(0)[:40]
                problems.append(f"{rel}: [{name}] {msg} -> {snippet}")
        for ip in IP_RX.findall(text):
            if args.strict or ip not in ALLOWED_IPS:
                problems.append(f"{rel}: [lan_ip] 私有网络地址 {ip}（只允许回环/网关/示例段）")

    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        # 已被 .gitignore 排除的运行期目录/缓存不重复报警，避免跑完测试就误报
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if rel.parts[0] == "media" and p.name != ".gitkeep":
            continue
        if rel.as_posix().startswith("deploy/memory/"):
            continue
        if p.suffix.lower() in (".log", ".out", ".pyc"):  # 由 .gitignore 覆盖
            continue
        blocked = p.suffix.lower() in (
            ".apk", ".p12", ".pk8", ".db", ".onnx", ".so", ".aar", ".wav", ".mp3",
            ".mp4", ".idsig", ".img", ".tflite", ".bz2", ".jar", ".dex", ".class",
            ".exe", ".dll", ".fst",
        ) and not is_allowed_binary(rel.as_posix())
        if p.name in FORBIDDEN_FILES or blocked:
            problems.append(f"{rel.as_posix()}: 运行期/二进制/凭据文件不得入库")

    if problems:
        print("敏感信息自检未通过，共 %d 处：" % len(problems))
        for s in problems[:60]:
            print("  -", s)
        if len(problems) > 60:
            print("  ... 其余 %d 处省略" % (len(problems) - 60))
        return 1
    print("敏感信息自检通过：未发现密钥、凭据、设备标识或私有网络地址。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

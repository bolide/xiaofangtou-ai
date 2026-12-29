#!/usr/bin/env python3
"""把 PC config.yaml 中的 DeepSeek 配置同步到设备端 APK（ Wi-Fi 直连用）。

用法:
  python deploy/setup_standalone.py            # 自动模式，同步密钥与模型
  python deploy/setup_standalone.py --mode wifi  # 强制本机 + Wi-Fi DeepSeek
  python deploy/setup_standalone.py --mode local # 强制纯离线本地模型
  python deploy/setup_standalone.py --lan-host 192.168.1.200  # 指定局域网大脑地址
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from root_setup import su  # noqa: E402
from deploy import adb_cmd  # noqa: E402

XML = "/data/data/com.xiaofangtou.ai/shared_prefs/xft_bridge.xml"
ROOT = Path(__file__).resolve().parent.parent


def read_pc_cfg() -> dict[str, str]:
    text = (ROOT / "config.yaml").read_text(encoding="utf-8")
    out: dict[str, str] = {}
    # 只取 providers.llm 段，避免误读 asr/tts/vlm 的同名键
    m = re.search(r"^providers:\s*\n(?:[ \t]+.*\n)*?^  llm:\s*\n((?:[ \t]+.*\n?)*)", text, re.M)
    block = m.group(1) if m else ""
    for key in ("api_base", "api_key", "model"):
        km = re.search(rf"^\s+{key}:\s*[\"']?([^\"'#\n]+)", block, re.M)
        if km:
            out[key] = km.group(1).strip()
    return out


def xml_set(content: str, key: str, value: str, string: bool = True,
            kind: str = "boolean") -> str:
    escaped = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    # Android SharedPreferences：string 用文本节点，boolean/int/float/long 用 value 属性
    if string:
        tag = f'<string name="{key}">{escaped}</string>'
        pat = re.compile(rf'\s*<string\s+name="{re.escape(key)}"[^>]*>.*?</string>')
    else:
        tag = f'<{kind} name="{key}" value="{value}" />'
        pat = re.compile(rf'\s*<(?:boolean|bool|int|long|float)\s+name="{re.escape(key)}"[^>]*'
                         rf'(?:/>|>.*?</(?:boolean|bool|int|long|float)>)')
    if pat.search(content):
        return pat.sub("\n    " + tag, content)
    return content.replace("</map>", "    " + tag + "\n</map>")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("auto", "local", "wifi"), default=None)
    ap.add_argument("--lan-host", default=None,
                    help="局域网大脑地址（默认 APK 内置 192.168.1.200）")
    ap.add_argument("--lan-port", type=int, default=None)
    ap.add_argument("--brain-port", type=int, default=None,
                    help="USB 回环大脑端口（默认 8765；调试时可改端口模拟断 PC）")
    args = ap.parse_args()

    pc = read_pc_cfg()
    key = pc.get("api_key", "")
    if not key.startswith("sk-"):
        print("警告: config.yaml 未找到可用的 DeepSeek api_key，仅更新模式", file=sys.stderr)

    # 先停服务，避免运行中的 Config.save() 覆写 root 同步的配置
    adb_cmd(["shell", "am", "force-stop", "com.xiaofangtou.ai"], check_ret=False)
    cur = su(["cat", XML]).stdout
    if "uid=0" not in su(["id"]).stdout:
        print("错误: root 不可用", file=sys.stderr)
        raise SystemExit(1)
    content = cur if "<map>" in cur else '<?xml version="1.0" encoding="utf-8"?>\n<map>\n</map>\n'

    if key.startswith("sk-"):
        content = xml_set(content, "llm_api_key", key)
        content = xml_set(content, "llm_api_base", pc.get("api_base", "https://api.deepseek.com"))
        content = xml_set(content, "llm_model", pc.get("model", "deepseek-flash"))
        content = xml_set(content, "remote_llm_enabled", "true", string=False)
    if args.mode:
        content = xml_set(content, "run_mode", args.mode)
    if args.lan_host:
        content = xml_set(content, "lan_brain_host", args.lan_host)
        content = xml_set(content, "lan_brain_enabled", "true", string=False)
    if args.lan_port:
        content = xml_set(content, "lan_brain_port", str(args.lan_port),
                          string=False, kind="int")
    if args.brain_port:
        content = xml_set(content, "brain_port", str(args.brain_port),
                          string=False, kind="int")

    b64 = __import__("base64").b64encode(content.encode("utf-8")).decode("ascii")
    # 自测广播令牌仅存于应用私有目录，供 root/shell 端到端验证使用
    tok_b64 = __import__("base64").b64encode(b"xft-selftest-2026\n").decode("ascii")
    res = su([f"echo {b64} | base64 -d > {XML}", f"chmod 660 {XML}",
              f"echo {tok_b64} | base64 -d > /data/data/com.xiaofangtou.ai/files/.selftest_token",
              "chown u0_a64:u0_a64 /data/data/com.xiaofangtou.ai/files/.selftest_token",
              "chmod 600 /data/data/com.xiaofangtou.ai/files/.selftest_token",
              "grep -c llm_api_key " + XML])
    print("设备端配置已写入:", args.mode or "保持原模式",
          "api_key_set=" + str(key.startswith("sk-")),
          "key_masked=" + (key[:6] + "..." if key.startswith("sk-") else "none"))
    print("verify grep:", res.stdout.strip())


if __name__ == "__main__":
    main()

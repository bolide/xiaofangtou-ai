#!/usr/bin/env python3
"""从本机 ROM 的 vdex 提取 UBTECH SDK dex 并修复校验和，供 XRobotHub 加载。

仅用于用户自己设备上的 ROM 文件，不分发第三方 dex。
用法：
  python deploy/extract_dex.py                       # 自动从已连接设备拉取 vdex 并推送 visbot1.dex
  python deploy/extract_dex.py --vdex path/to.vdex   # 从本地 vdex 提取并推送
  python deploy/extract_dex.py --vdex x.vdex --out visbot1.dex   # 仅本地提取
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import subprocess
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deploy import adb_cmd, pick_serial  # noqa: E402

VDEX_CANDIDATES = [
    "/system/priv-app/visbot_robot_Rosa/oat/arm/visbot_robot_Rosa.vdex",
    "/system/priv-app/Visbot_SpeechService_Rosa/oat/arm/Visbot_SpeechService_Rosa.vdex",
]
TARGET = "/data/local/tmp/visbot1.dex"


def extract(vdex: bytes) -> tuple[bytes, dict]:
    if vdex[:4] != b"vdex":
        raise ValueError("不是 vdex 文件")
    num_dex, dex_size, _, _ = struct.unpack("<IIII", vdex[8:24])
    # Android 8.1 vdex v010 头长 32 字节（末 8 字节为校验字段）
    off = 32
    best = None
    best_score = -1
    meta = {"version": vdex[4:8].decode("ascii", "replace"), "num_dex": num_dex, "candidates": []}
    for i in range(num_dex):
        if vdex[off:off + 4] != b"dex\n":
            break
        size = struct.unpack("<I", vdex[off + 32:off + 36])[0]
        d = bytearray(vdex[off:off + size])
        # 先写 SHA1 签名（基于 offset 32 之后的内容），再写 Adler32 校验和（基于 offset 12 之后）
        d[12:32] = hashlib.sha1(d[32:]).digest()
        d[8:12] = struct.pack("<I", zlib.adler32(d[12:]) & 0xFFFFFFFF)
        score = d.count(b"Lcom/ubtrobot/")
        meta["candidates"].append({"index": i, "size": size, "ubtrobot_refs": score})
        if score > best_score:
            best_score, best = score, bytes(d)
        off = (off + size + 3) & ~3
    if best is None or best_score <= 0:
        raise RuntimeError("vdex 中未找到含 UBTECH SDK 的 dex")
    meta["selected"] = best_score
    return best, meta


def main() -> None:
    ap = argparse.ArgumentParser(description="从本机 vdex 提取 visbot1.dex")
    ap.add_argument("--vdex", default=None, help="本地 vdex 文件路径；默认从设备自动拉取")
    ap.add_argument("--out", default=None, help="仅保存到本地该路径，不推送设备")
    ap.add_argument("--serial", default=None)
    args = ap.parse_args()
    s = None if args.out else pick_serial(args.serial)

    if args.vdex:
        raw = Path(args.vdex).read_bytes()
    else:
        import tempfile
        s = pick_serial(args.serial)
        with tempfile.TemporaryDirectory() as td:
            picked = None
            for remote in VDEX_CANDIDATES:
                local = Path(td) / Path(remote).name
                p = adb_cmd(["pull", remote, str(local)], s)
                if p.returncode == 0 and local.exists():
                    picked = local.read_bytes()
                    break
            if picked is None:
                raise RuntimeError("无法从设备拉取 vdex，请确认已连接且可读系统分区")
            raw = picked

    dex, meta = extract(raw)
    if args.out:
        Path(args.out).write_bytes(dex)
        print("saved:", args.out, len(dex), "bytes", meta)
        return
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        local_dex = Path(td) / "visbot1.dex"
        local_dex.write_bytes(dex)
        adb_cmd(["push", str(local_dex), TARGET], s, check_ret=True)
    adb_cmd(["shell", f"chmod 666 {TARGET}"], s, check_ret=True)
    print("extracted & pushed:", TARGET, len(dex), "bytes", meta)


if __name__ == "__main__":
    main()

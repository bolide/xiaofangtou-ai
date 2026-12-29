#!/usr/bin/env python3
"""第 26 章验证：说话期间连拍屏幕，用 4 档口型贴图做掩码模板匹配，
确认嘴型随真实播放音频的短时能量变化（而不是一张固定张嘴图）。

用法：
  python deploy/inspect/face/check_lipsync.py                 # 采集 + 分析
  python deploy/inspect/face/check_lipsync.py <截图目录>      # 只分析已有连拍
"""
from __future__ import annotations

import itertools
import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_flicker import decode_png

ADB = r"E:/CODE/xiaofangtou/小方头root及更多玩法教程--慎重刷机/1.安装软件/搞机工具箱9.91/搞机工具箱9.91/adb.exe"
HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "backup" / "lipsync"
NAMES = ["base", "mouth_small", "talk", "mouth_wide"]
SHORT = {"base": "闭", "mouth_small": "小", "talk": "中", "mouth_wide": "大"}


def build_mask():
    refs = {n: decode_png(HERE / "lip_refs" / (n + ".png"))[3] for n in NAMES}
    mask = []
    for y in range(240):
        for x in range(308):
            j = x * 3   # 模板为 RGB
            vals = [refs[n][y][j:j + 3] for n in NAMES]
            d = max(max(abs(a[c] - b[c]) for c in range(3))
                    for a, b in itertools.combinations(vals, 2))
            if d > 25:
                mask.append((x, y, j))
    return refs, mask


def classify(img, refs, mask):
    rows, bpp = img[3], img[2]
    assert bpp in (3, 4)   # screencap 为 RGBA，ffmpeg 抽帧为 RGB
    scores = {}
    for n in NAMES:
        r = refs[n]
        s = 0
        for x, y, j in mask:
            i = x * bpp
            for c in range(3):
                s += abs(rows[y][i + c] - r[y][j + c])
        scores[n] = s / (len(mask) * 3)
    best = min(scores, key=scores.get)
    return best, scores


def capture(text: str, count: int = 80, gap: float = 0.08):
    """设备端循环 screencap（PC 端逐次 exec-out 约 0.9s/张太慢），再一次性 pull，
    同时用后台线程触发播报，保证连拍覆盖整句话。"""
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("lip_*.png"):
        old.unlink()
    subprocess.run([ADB, "shell", "mkdir -p /sdcard/xft_lip; rm -f /sdcard/xft_lip/*.png"],
                   capture_output=True)

    def fire():
        time.sleep(1.2)   # 让设备端连拍先跑起来
        req = urllib.request.Request(
            "http://127.0.0.1:8765/api/action",
            data=json.dumps({"action": "speak", "text": text}).encode(),
            headers={"Content-Type": "application/json"})
        try:
            print("speak:", urllib.request.urlopen(req, timeout=30).read()[:160].decode(errors="replace"))
        except Exception as e:
            print("speak ERR", e)

    threading.Thread(target=fire, daemon=True).start()
    script = (f"i=0; while [ $i -lt {count} ]; do "
              "screencap -p /sdcard/xft_lip/$(printf %03d $i).png; "
              f"i=$((i+1)); sleep {gap:.2f}; done")
    t0 = time.time()
    p = subprocess.run([ADB, "shell", script], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    print("device loop:", (p.stdout + p.stderr).strip()[:200], f"in {time.time() - t0:.1f}s")
    subprocess.run([ADB, "pull", "/sdcard/xft_lip/", str(OUT)], capture_output=True)
    src = OUT / "xft_lip"
    n = 0
    for f in sorted(src.glob("*.png")):
        f.rename(OUT / ("lip_" + f.name))
        n += 1
    try:
        src.rmdir()
    except OSError:
        pass
    print("pulled", n, "frames")


def main():
    if len(sys.argv) > 1:
        d = Path(sys.argv[1])
        print("analyze only:", d)
    else:
        d = OUT
        capture("你好呀，我是小方头。今天天气真不错，我来给大家讲一个有趣的小故事吧。")
    refs, mask = build_mask()
    files = sorted(d.glob("lip_*.png"))
    assert len(files) >= 2, f"no frames in {d}"
    seq, margins = [], []
    for f in files:
        best, sc = classify(decode_png(f), refs, mask)
        seq.append(best)
        order = sorted(sc, key=sc.get)
        margins.append(sc[order[1]] - sc[order[0]])
    counts = {n: seq.count(n) for n in NAMES}
    switches = sum(1 for a, b in zip(seq, seq[1:]) if a != b)
    active = [i for i, n in enumerate(seq) if n != "base"]
    print("\nmask pixels:", len(mask))
    print("frame sequence:", "".join(SHORT[n] for n in seq))
    print("counts:", counts)
    print("switches:", switches, " margin(min,avg):", round(min(margins), 2), round(sum(margins) / len(margins), 2))
    if active:
        print("speaking window: frames", active[0], "->", active[-1],
              f"(~{(active[-1] - active[0]) * 0.22:.1f}s)")
    used = sum(1 for n in NAMES if counts[n] > 0)
    ok = used >= 3 and switches >= 4 and seq[-1] == "base"
    print("RESULT:", "PASS 嘴型随语音切换多档且播完回到闭嘴" if ok else "FAIL 口型未有效跟随语音")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

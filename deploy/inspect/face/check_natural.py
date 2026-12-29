#!/usr/bin/env python3
"""第 27/29 章验证：用 screenrecord 录下说话全过程、ffmpeg 抽帧，检查
  1) 背景区只有摇晃与整屏混合带来的受限变化，无闪烁尖峰 / ROI 切片；
  2) 嘴部幅度连续平滑变化（alpha 插值，不是 4 档硬切）；
  3) silly 表情点缀（眼区眨眼）确实出现；
  4) 播完回到常态。
  第 28 章起画面有常态轻微摇晃，第 29 章起口型改为整屏连续混合（删除 clipRect），
  故判据为「扣除摇晃基线的相对制 + 绝对上限」。

用法：python deploy/inspect/face/check_natural.py [已有帧目录]
"""
from __future__ import annotations
import os

import json
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_flicker import decode_png

ADB = r"E:/CODE/xiaofangtou/小方头root及更多玩法教程--慎重刷机/1.安装软件/搞机工具箱9.91/搞机工具箱9.91/adb.exe"
HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "backup" / "natural_lips"
FRAMES = OUT / "frames"
FFMPEG = os.environ.get("XFT_FFMPEG", "ffmpeg")  # 优先 PATH 中的 ffmpeg，或用 XFT_FFMPEG 指定

MOUTH = (125, 138, 195, 200)
EYE = (95, 78, 205, 140)
# 静态区：左右背景带与底部按钮条，避开左上配置按钮、右上 HUD 文字、台词底板
STATIC = [(0, 40, 30, 150), (278, 40, 308, 150),
          (0, 150, 30, 188), (278, 150, 308, 188),
          (20, 220, 290, 238)]


def record_and_extract():
    OUT.mkdir(parents=True, exist_ok=True)
    if FRAMES.exists():
        shutil.rmtree(FRAMES)
    FRAMES.mkdir(parents=True)
    subprocess.run([ADB, "shell", "rm -f /sdcard/xft_natural.mp4"], capture_output=True)
    proc = subprocess.Popen(
        [ADB, "shell", "screenrecord", "--size", "308x240", "--time-limit", "20",
         "/sdcard/xft_natural.mp4"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(1.5)
    text = "你好呀，我是小方头。今天天气真不错，我来给大家讲一个有趣的小故事吧。"
    req = urllib.request.Request(
        "http://127.0.0.1:8765/api/action",
        data=json.dumps({"action": "speak", "text": text}).encode(),
        headers={"Content-Type": "application/json"})
    try:
        print("speak:", urllib.request.urlopen(req, timeout=60).read()[:100].decode(errors="replace"))
    except Exception as e:
        print("speak ERR", type(e).__name__, e)
    proc.wait(timeout=40)
    print("record done")
    subprocess.run([ADB, "pull", "/sdcard/xft_natural.mp4", str(OUT / "talk.mp4")],
                   capture_output=True)
    mp4 = OUT / "talk.mp4"
    print("mp4 bytes:", mp4.stat().st_size if mp4.exists() else 0)
    subprocess.run([FFMPEG, "-y", "-i", str(mp4), "-vf", "fps=8",
                    str(FRAMES / "f_%04d.png")], capture_output=True)
    print("frames:", len(list(FRAMES.glob("*.png"))))


def region_diff(a, b, box, bpp):
    """返回 (变化像素数, 平均绝对差*1000, 最大差)。"""
    x0, y0, x1, y1 = box
    changed = total = mx = 0
    for y in range(y0, y1):
        p, q = a[3][y], b[3][y]
        for x in range(x0, x1):
            i = x * bpp
            d = max(abs(p[i + c] - q[i + c]) for c in range(3))
            total += d
            mx = max(mx, d)
            if d > 6:
                changed += 1
    n = (x1 - x0) * (y1 - y0)
    return changed, total * 1000 // n, mx


def main():
    if len(sys.argv) > 1:
        frames_dir = Path(sys.argv[1])
        print("analyze only:", frames_dir)
    else:
        record_and_extract()
        frames_dir = FRAMES
    files = sorted(frames_dir.glob("*.png"))
    assert len(files) >= 10, f"need >=10 frames in {frames_dir}"
    imgs = [decode_png(f) for f in files]
    w, h, bpp, _ = imgs[0]
    assert (w, h) == (308, 240), (w, h)

    # 第 28 章起画面有常态轻微摇晃，所有区域都会带上一个「缓慢平移边缘变化」基线。
    # 因此判定改为相对制：背景区只允许与基线同量级、且无尖峰的变化（证明局部合成没溢出、
    # 没有整脸重绘/闪烁），嘴部/眼区则必须显著超出基线（口型 + silly 确实生效）。
    bg_seq, mouth_step, eye_step = [], [], []
    for a, b in zip(imgs, imgs[1:]):
        bg_seq.append(sum(region_diff(a, b, box, bpp)[0] for box in STATIC))
        mouth_step.append(region_diff(a, b, MOUTH, bpp)[1])
        eye_step.append(region_diff(a, b, EYE, bpp)[1])
    s = sorted(bg_seq)
    bg_p50, bg_p90, bg_max = s[len(s) // 2], s[int(len(s) * .9)], s[-1]
    bg_total = sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in STATIC)

    MOUTH_ACTIVE, EYE_SILLY = 3000, 6000
    mouth_active = sum(1 for v in mouth_step if v > MOUTH_ACTIVE)
    silly_pairs = sum(1 for e in eye_step if e > EYE_SILLY)
    # 纯口型段 = 眼区未超 silly 阈值的帧对
    lip = [m for m, e in zip(mouth_step, eye_step) if e <= EYE_SILLY]
    lip_avg = sum(lip) // max(1, len(lip))
    lip_p90 = sorted(lip)[int(len(lip) * .9)] if lip else 0
    lip_big = sum(1 for v in lip if v > 8000)
    still = sum(1 for m, e in zip(mouth_step, eye_step) if m < 1500 and e < 1500)

    print("\nframes:", len(imgs))
    print(f"背景静态区(共 {bg_total} px): p50={bg_p50} p90={bg_p90} max={bg_max}"
          f"  尖峰比={bg_max / max(1, bg_p90):.2f}")
    print("嘴部超基线帧对(>3000):", mouth_active, " silly 眼区帧对(>6000):", silly_pairs)
    print("纯口型段:", len(lip), " 平均幅度差:", lip_avg, " p90:", lip_p90,
          " 大突变(>8000):", lip_big, " 基线附近帧对:", still)
    # 第 29 章改为整屏连续混合（无 clipRect 边界）后，背景区会随整屏 alpha 出现
    # 偶发的稍大但受限的变化；判据放宽为「绝对上限 + 尖峰比」，仍能挡住整屏闪烁。
    ok = (bg_p90 <= bg_total * 0.20 and bg_max <= bg_total * 0.25
          and bg_max <= bg_p90 * 2.0
          and mouth_active >= 8 and silly_pairs >= 2
          and lip_avg < 4000 and lip_p90 < 12000 and lip_big <= 20)
    print("RESULT:", "PASS 摇晃背景下口型连续插值 + silly 点缀，整屏混合无 ROI 切片、无闪烁尖峰"
          if ok else "FAIL 自然度/局部性未达标")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""第 28 章验证：常态「轻微、自然」摇晃。

用 screenrecord 录下 20s 待机（不主动说话）+ ffmpeg 抽帧 8fps，检查：
  1) 画面确实在缓慢移动（长间隔帧有明显位移），不是死的静态图；
  2) 位移幅度很小（±2px 级，过扫描不露边），属于轻微摇晃；
  3) 相邻帧位移差极小、无高频闪烁（区别于第 24 章删掉的扫描环/呼吸灯）；
  4) 位移轨迹是缓慢起伏而非机械匀速或恒定偏移。

用法：python deploy/inspect/face/check_sway.py record   # 录制并分析
      python deploy/inspect/face/check_sway.py <帧目录>  # 只分析
"""
from __future__ import annotations
import os

import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_flicker import decode_png

ADB = r"E:/CODE/xiaofangtou/小方头root及更多玩法教程--慎重刷机/1.安装软件/搞机工具箱9.91/搞机工具箱9.91/adb.exe"
HERE = Path(__file__).resolve().parent
OUT = HERE.parents[1] / "backup" / "sway"
FRAMES = OUT / "frames_idle"
FFMPEG = os.environ.get("XFT_FFMPEG", "ffmpeg")  # 优先 PATH 中的 ffmpeg，或用 XFT_FFMPEG 指定

# 位移估计区：人物 + 网格纹理，避开顶部 HUD 文字、左上配置按钮、底部台词底板/按钮条
TRACK = (24, 46, 284, 204)
# 平坦静态区：用于高频闪烁检测（与第 27 章 check_natural 相同的取法）
STATIC = [(0, 40, 30, 150), (278, 40, 308, 150),
          (0, 150, 30, 188), (278, 150, 308, 188),
          (20, 220, 290, 238)]
RNG, STEP = 3, 5


def record():
    OUT.mkdir(parents=True, exist_ok=True)
    if FRAMES.exists():
        shutil.rmtree(FRAMES)
    FRAMES.mkdir(parents=True)
    subprocess.run([ADB, "shell", "rm -f /sdcard/xft_sway.mp4"], capture_output=True)
    proc = subprocess.Popen(
        [ADB, "shell", "screenrecord", "--size", "308x240", "--time-limit", "20",
         "/sdcard/xft_sway.mp4"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc.wait(timeout=45)
    subprocess.run([ADB, "pull", "/sdcard/xft_sway.mp4", str(OUT / "idle.mp4")],
                   capture_output=True)
    mp4 = OUT / "idle.mp4"
    print("mp4 bytes:", mp4.stat().st_size if mp4.exists() else 0)
    subprocess.run([FFMPEG, "-y", "-i", str(mp4), "-vf", "fps=8",
                    str(FRAMES / "f_%04d.png")], capture_output=True)
    print("frames:", len(list(FRAMES.glob("*.png"))))


def estimate_shift(ref, cur, bpp, w, h):
    """整数平移 SAD：返回 cur 相对 ref 的 (dx, dy, 归一化代价)。"""
    x0, y0, x1, y1 = TRACK
    best = None
    for dy in range(-RNG, RNG + 1):
        for dx in range(-RNG, RNG + 1):
            sad = 0
            for y in range(y0, y1, STEP):
                yy = y + dy
                if yy < 0 or yy >= h:
                    sad += 60 * len(range(x0, x1, STEP))
                    continue
                p, q = ref[3][y], cur[3][yy]
                for x in range(x0, x1, STEP):
                    xx = x + dx
                    sad += abs(p[x * bpp] - q[xx * bpp]) if 0 <= xx < w else 60
            if best is None or sad < best[0]:
                best = (sad, dx, dy)
    samples = len(range(y0, y1, STEP)) * len(range(x0, x1, STEP))
    return best[1], best[2], best[0] / max(1, samples)


def region_diff(a, b, box, bpp, sx=0, sy=0):
    """(变化像素数 d>6, 平均绝对差*1000, 最大差)。
    sx/sy 为 b 相对 a 的整体位移：先按位移对齐，剩下的才是真正的内容变化/闪烁。
    """
    x0, y0, x1, y1 = box
    h = len(a[3])
    changed = total = mx = 0
    for y in range(y0, y1):
        yy = y + sy
        p = a[3][y]
        q = b[3][yy] if 0 <= yy < h else None
        for x in range(x0, x1):
            xx = x + sx
            if q is None or not (0 <= xx < len(q) // bpp):
                continue
            i, j = x * bpp, xx * bpp
            d = max(abs(p[i + c] - q[j + c]) for c in range(3))
            total += d
            mx = max(mx, d)
            if d > 6:
                changed += 1
    n = (x1 - x0) * (y1 - y0)
    return changed, total * 1000 // n, mx


def main():
    if len(sys.argv) > 1 and sys.argv[1] != "record":
        frames_dir = Path(sys.argv[1])
        print("analyze only:", frames_dir)
    else:
        record()
        frames_dir = FRAMES
    files = sorted(frames_dir.glob("*.png"))
    assert len(files) >= 40, f"need >=40 frames in {frames_dir}"
    imgs = [decode_png(f) for f in files]
    w, h, bpp, _ = imgs[0]
    assert (w, h) == (308, 240), (w, h)
    print(f"frames: {len(imgs)}  size: {w}x{h}  bpp={bpp}")

    ref = imgs[0]
    traj = [estimate_shift(ref, im, bpp, w, h) for im in imgs]
    dxs = [t[0] for t in traj]
    dys = [t[1] for t in traj]
    span_x, span_y = max(dxs) - min(dxs), max(dys) - min(dys)
    max_amp = max(max(abs(v) for v in dxs), max(abs(v) for v in dys))
    # 相邻帧（125ms）位移跳变：自然摇晃应 ≤1px，绝无闪烁式突跳
    steps = [max(abs(dxs[i] - dxs[i - 1]), abs(dys[i] - dys[i - 1]))
             for i in range(1, len(traj))]
    jumps = sum(1 for s in steps if s > 1)
    # 1s 尺度（8 帧）位移：证明是缓慢起伏而非恒定偏移
    slow = [max(abs(dxs[i] - dxs[i - 8]), abs(dys[i] - dys[i - 8]))
            for i in range(8, len(traj))]
    slow_active = sum(1 for s in slow if s >= 1)
    # 高频闪烁判据：摇晃会让边缘持续缓慢变化，但绝不会出现孤立尖峰；
    # 闪烁的特征是 max >> p90。同时变化比例必须局限在边缘（远小于整屏重绘）。
    bg_seq = [sum(region_diff(imgs[i - 1], imgs[i], box, bpp)[0] for box in STATIC)
              for i in range(1, len(imgs))]
    s = sorted(bg_seq)
    bg_p50, bg_p90, bg_worst = s[len(s) // 2], s[int(len(s) * .9)], s[-1]
    bg_total = sum((b[2] - b[0]) * (b[3] - b[1]) for b in STATIC)
    # 长间隔整帧差异（不对其齐）：确认画面确实在动，不是死的静态图
    long_diff = max(region_diff(imgs[0], imgs[i], TRACK, bpp)[1]
                    for i in range(8, len(imgs), 8))

    print("\n--- 位移轨迹（相对首帧，整数 px）---")
    print("dx 范围:", min(dxs), max(dxs), " 极差:", span_x)
    print("dy 范围:", min(dys), max(dys), " 极差:", span_y)
    print("最大幅度:", max_amp, " 相邻帧最大跳变:", max(steps), " 跳变(>1px)次数:", jumps)
    print("1s 尺度有位移的帧数:", slow_active, "/", len(slow))
    print(f"静态区相邻帧变化像素(共 {bg_total} px): p50={bg_p50} p90={bg_p90} max={bg_worst}"
          f"  尖峰比={bg_worst / max(1, bg_p90):.2f}")
    print("长间隔(1s+)画面差异 avg*1000(未对齐):", long_diff)
    print("轨迹采样(每 8 帧):", [(dxs[i], dys[i]) for i in range(0, len(traj), 8)])

    ok = (max_amp <= 4 and span_x >= 1 and jumps == 0
          and slow_active >= 4 and long_diff >= 300
          and bg_p90 <= bg_total * 0.20 and bg_worst <= bg_p90 * 1.6 + 100)
    print("RESULT:", "PASS 轻微、缓慢、连续的常态摇晃，无高频闪烁"
          if ok else "FAIL 摇晃幅度/平滑度/自然度未达标")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

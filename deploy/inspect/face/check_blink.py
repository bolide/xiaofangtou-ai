#!/usr/bin/env python3
"""第 29 章验证：常态轻微眨眼 + 嘴部无切片。

三组检查：
  1) 眨眼脉冲：16fps 常态录屏中，眼区相邻帧差出现短簇（200ms 级）、间隔不规则，
     且幅度显著高于摇晃基线；背景静态区仍无闪烁尖峰。
  2) 无切片（离线精确模拟）：用 8 张贴图按旧 clipRect 方案与新整屏混合方案各渲染一帧，
     比较旧 ROI 边界内外的像素不连续性与 ROI 外环带残留的「原心情帧」像素量。
  3) 说话态：复用 check_natural.py 的摇晃基线判据（口型连续插值 + silly 点缀 + 无尖峰）。

用法：python deploy/inspect/face/check_blink.py [idle帧目录] [talk帧目录]
"""
from __future__ import annotations
import os

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_flicker import decode_png

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FFMPEG = os.environ.get("XFT_FFMPEG", "ffmpeg")  # 优先 PATH 中的 ffmpeg，或用 XFT_FFMPEG 指定
W, H, BPP = 308, 240, 3
EYE = (95, 78, 205, 140)
OLD_MOUTH = (125, 138, 195, 200)
STATIC = [(0, 40, 30, 150), (278, 40, 308, 150),
          (0, 150, 30, 188), (278, 150, 308, 188),
          (20, 220, 290, 238)]
FPS_IDLE = 16          # 62.5ms / 帧，能分辨 200ms 眨眼包络
RAW = ROOT / "deploy" / "inspect" / "avatar" / "raw"
AVATAR = ROOT / "android" / "app" / "src" / "main" / "assets" / "avatar"


def load(d):
    fs = sorted(Path(d).glob("*.png"))
    assert len(fs) >= 40, f"need >=40 frames in {d}"
    return [decode_png(f) for f in fs]


def region_avg(a, b, box, bpp=BPP):
    x0, y0, x1, y1 = box
    t = 0
    for y in range(y0, y1):
        p, q = a[3][y], b[3][y]
        for x in range(x0, x1):
            i = x * bpp
            t += max(abs(p[i + c] - q[i + c]) for c in range(3))
    return t * 1000 // ((x1 - x0) * (y1 - y0))


def changed_px(a, b, box, bpp=BPP):
    x0, y0, x1, y1 = box
    ch = 0
    for y in range(y0, y1):
        p, q = a[3][y], b[3][y]
        for x in range(x0, x1):
            i = x * bpp
            if max(abs(p[i + c] - q[i + c]) for c in range(3)) > 6:
                ch += 1
    return ch


def check_blink(idle_dir):
    imgs = load(idle_dir)
    bpp = imgs[0][2]
    sig = [region_avg(imgs[i], imgs[i + 1], EYE, bpp) for i in range(len(imgs) - 1)]
    s = sorted(sig)
    base, p90, mx = s[len(s) // 2], s[int(len(s) * .9)], s[-1]
    th = base * 2 + 500
    clusters, cur = [], []
    for i, v in enumerate(sig):
        if v > th:
            cur.append(i)
        elif cur:
            clusters.append(cur)
            cur = []
    if cur:
        clusters.append(cur)
    # 间隔 <0.5s 的簇视作同一次眨眼（包络中途采样断开）
    merged = []
    for c in clusters:
        if merged and (c[0] - merged[-1][-1]) * (1 / FPS_IDLE) < 0.5:
            merged[-1] = merged[-1] + c
        else:
            merged.append(list(c))
    gaps = [(merged[i + 1][0] - merged[i][-1]) * (1 / FPS_IDLE)
            for i in range(len(merged) - 1)]
    durations = [(c[-1] - c[0] + 1) * (1 / FPS_IDLE) for c in merged]
    bg = [sum(changed_px(imgs[i], imgs[i + 1], box, bpp) for box in STATIC)
          for i in range(len(imgs) - 1)]
    bs = sorted(bg)
    bg_p50, bg_p90, bg_max = bs[len(bs) // 2], bs[int(len(bs) * .9)], bs[-1]
    bg_total = sum((b[2] - b[0]) * (b[3] - b[1]) for b in STATIC)

    print("=== 常态眨眼 ===")
    print(f"眼区相邻帧差(x1000): p50={base} p90={p90} max={mx} 阈值={th:.0f} 幅度比={mx / max(1, base):.1f}x")
    print("眨眼脉冲:", len(merged), " 时长(s):", [round(d, 3) for d in durations])
    print("间隔(s):", [round(g, 2) for g in gaps])
    print(f"背景静态区: p50={bg_p50} p90={bg_p90} max={bg_max} 尖峰比={bg_max / max(1, bg_p90):.2f}")
    ok = (3 <= len(merged) <= 9 and mx > base * 4
          and all(d <= 0.45 for d in durations)
          and all(1.5 <= g <= 7.0 for g in gaps)
          and bg_p90 <= bg_total * 0.20 and bg_max <= bg_p90 * 2.0)
    print("  →", "PASS 短促、不规则间隔的轻微眨眼，背景无闪烁尖峰" if ok else "FAIL 眨眼/无闪烁未达标")
    return ok


def ensure_raw():
    need = ["base", "smile", "mouth_small", "talk", "mouth_wide"]
    RAW.mkdir(parents=True, exist_ok=True)
    for n in need:
        out = RAW / (n + ".raw")
        if out.exists() and out.stat().st_size == W * H * BPP:
            continue
        subprocess.run([FFMPEG, "-y", "-i", str(AVATAR / (n + ".jpg")),
                        "-vf", f"scale={W}:{H}", "-pix_fmt", "rgb24",
                        "-f", "rawvideo", str(out)], capture_output=True)
    return {n: (RAW / (n + ".raw")).read_bytes() for n in need}


def check_seam():
    im = ensure_raw()
    base, sm, ms, talk = im["base"], im["smile"], im["mouth_small"], im["talk"]
    X0, Y0, X1, Y1 = OLD_MOUTH

    def px(buf, x, y):
        i = (y * W + x) * BPP
        return buf[i:i + BPP]

    def blend(a, b, t):
        return bytes(int(a[i] * (1 - t) + b[i] * t) for i in range(3))

    full = bytearray(W * H * BPP)
    for y in range(H):
        for x in range(W):
            i = (y * W + x) * BPP
            full[i:i + BPP] = blend(px(ms, x, y), px(talk, x, y), 0.5)
    full = bytes(full)
    old = bytearray(sm)
    for y in range(Y0, Y1):
        for x in range(X0, X1):
            i = (y * W + x) * BPP
            old[i:i + BPP] = full[i:i + BPP]
    old = bytes(old)

    def seam(buf):
        vals = []
        for y in range(Y0, Y1):
            for x in (X0, X1):
                a = px(buf, x, y)
                b = px(buf, x - 1 if x == X0 else x + 1, y)
                vals.append(max(abs(a[c] - b[c]) for c in range(3)))
        for x in range(X0, X1):
            for y in (Y0, Y1):
                a = px(buf, x, y)
                b = px(buf, x, y - 1 if y == Y0 else y + 1)
                vals.append(max(abs(a[c] - b[c]) for c in range(3)))
        return sum(vals) / len(vals)

    a, b = seam(old), seam(full)
    ring = [(x, y) for y in range(Y0 - 16, Y1 + 16) for x in range(X0 - 16, X1 + 16)
            if not (X0 <= x < X1 and Y0 <= y < Y1)]
    residual = 0
    for x, y in ring:
        i = (y * W + x) * BPP
        if max(abs(old[i + c] - full[i + c]) for c in range(3)) > 18:
            residual += 1
    print("\n=== 嘴部切片（离线精确模拟）===")
    print(f"旧 ROI 边界内外像素差: 旧(clipRect)={a:.2f} 新(整屏混合)={b:.2f} 降低={a / max(b, .01):.2f}x")
    print(f"旧版 ROI 外环带残留的『原心情帧』差异像素: {residual} / {len(ring)}")
    ok = a / max(b, .01) >= 1.5 and residual >= 300
    print("  →", "PASS 旧方案确有可见边界伪影，新方案整屏混合无 ROI 边界" if ok else "FAIL 切片判定异常")
    return ok


def main():
    idle = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "deploy" / "backup" / "blink" / "frames_idle"
    talk = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "deploy" / "backup" / "blink" / "frames_talk"
    ok1 = check_blink(idle)
    ok2 = check_seam()
    # 说话态沿用第 28/29 章的摇晃基线判据
    from check_natural import main as natural_main
    sys.argv = ["check_natural.py", str(talk)]
    print("\n=== 说话态（check_natural.py）===")
    try:
        ok3 = natural_main() == 0
    except SystemExit as e:
        ok3 = e.code == 0
    print("\nRESULT:", "PASS 常态轻微眨眼 + 嘴部无切片 + 口型自然"
          if (ok1 and ok2 and ok3) else "FAIL 第 29 章验证未全部达标")
    return 0 if (ok1 and ok2 and ok3) else 1


if __name__ == "__main__":
    raise SystemExit(main())

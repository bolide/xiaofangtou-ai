#!/usr/bin/env python3
"""校验可爱版脸蛋：背景与状态点必须完全静态（不闪），变化只允许出现在五官区域。

用 Python 标准库解 adb screencap -p 的 PNG（RGBA/RGB 8bit，filter 0-4）。
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path


def decode_png(path: Path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"not png: {path}"
    pos, idat, ihdr = 8, b"", None
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif typ == b"IDAT":
            idat += body
        elif typ == b"IEND":
            break
        pos += 12 + ln
    w, h, depth, ctype, comp, filt, inter = ihdr
    assert depth == 8 and inter == 0 and ctype in (2, 6), ihdr
    bpp = 4 if ctype == 6 else 3
    raw = zlib.decompress(idat)
    stride = w * bpp
    rows, prev, off = [], bytearray(stride), 0
    for _ in range(h):
        f = raw[off]
        line = bytearray(raw[off + 1:off + 1 + stride])
        off += 1 + stride
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 1:
                line[i] = (line[i] + a) & 0xFF
            elif f == 2:
                line[i] = (line[i] + b) & 0xFF
            elif f == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 0xFF
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        rows.append(bytes(line))
        prev = line
    return w, h, bpp, rows


def diff_region(a, b, x0, y0, x1, y1):
    wa, _, bpp, ra = a
    wb, _, _, rb = b
    assert (wa, len(ra)) == (wb, len(rb))
    changed = 0
    maxd = 0
    for y in range(y0, y1):
        p, q = ra[y], rb[y]
        for x in range(x0, x1):
            i = x * bpp
            for ch in range(3):
                d = abs(p[i + ch] - q[i + ch])
                if d:
                    changed += 1
                    maxd = max(maxd, d)
                if d:
                    break
    return changed, maxd


def main():
    d = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "backup" / "cute_face"
    files = sorted(d.glob("face_[0-9]*.png"))   # 只取编号连拍，排除表情/台词单张截图
    assert len(files) >= 2, f"need >=2 screenshots in {d}"
    imgs = [decode_png(p) for p in files]
    w, h, _, _ = imgs[0]
    print(f"screens: {len(files)}  size: {w}x{h}")
    # 四角 + 顶部/底部装饰区：应完全静态
    m = 26
    regions = {
        "左上背景": (0, 0, m, m),
        "右上背景": (w - m, 0, w, m),
        "左下背景": (0, h - m, m, h),
        "右下背景": (w - m, h - m, w, h),
        "背景顶部中段(避开HUD)": (int(w * .40), int(h * .10), int(w * .60), int(h * .18)),
        "背景左侧中段": (int(w * .02), int(h * .35), int(w * .12), int(h * .65)),
        "背景右侧中段": (int(w * .88), int(h * .35), int(w * .98), int(h * .65)),
        "底部装饰": (int(w * .2), h - 24, int(w * .8), h - 10),
    }
    worst = 0
    for name, box in regions.items():
        ch = mx = 0
        for i in range(1, len(imgs)):
            c, x = diff_region(imgs[0], imgs[i], *box)
            ch += c
            mx = max(mx, x)
        worst = max(worst, ch)
        print(f"  {name:14s} changed_px={ch:4d} max_delta={mx}")
    # 五官区允许少量缓动变化（眨眼/目光/口型）
    face_ch = 0
    for i in range(1, len(imgs)):
        c, _ = diff_region(imgs[0], imgs[i], int(w * .25), int(h * .25), int(w * .75), int(h * .75))
        face_ch += c
    hud_ch = 0
    for i in range(1, len(imgs)):
        c, _ = diff_region(imgs[0], imgs[i], int(w * .30), 0, int(w * .70), int(h * .12))
        hud_ch += c
    print(f"  五官区域(允许缓动) changed_px={face_ch}")
    print(f"  HUD 文字区(允许状态文本更新) changed_px={hud_ch}")
    print("RESULT:", "PASS 脸与背景完全静态，无闪烁" if worst == 0 else "FAIL 背景存在闪烁")
    return 0 if worst == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

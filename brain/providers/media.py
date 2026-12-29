"""多元素材库：按主题检索并缓存图片，供设备端全屏展示。

检索源为必应图片搜索（国内可直连），优先使用其 CDN 缩略图 turl
（稳定、体积小、尺寸约 474×315，正好适配小方头屏幕），原图 murl 作为
高清候选并发竞争。下载后在 PC 侧统一解码、缩放、重编码为 JPEG 缓存到
media/library/，设备端只需从大脑的 /media/ 拉取，不依赖外网。

素材命中顺序：本地预置素材（library/<主题>.jpg）→ 已缓存 → 联网检索。
"""
from __future__ import annotations

import asyncio
import hashlib
import html as html_lib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import cv2
import httpx
import numpy as np

from ..config import settings

MEDIA_DIR = Path(__file__).resolve().parents[2] / "media"
LIB_DIR = MEDIA_DIR / "library"
IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def normalize_query(q: str) -> str:
    """归一主题词，用于本地素材匹配与缓存键。"""
    return re.sub(r"[\s，,。!！?？、~～:：;；'\"（）()]+", "", (q or "")).strip().lower()


def guess_media_type(raw: bytes) -> str:
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return ""


class MediaLibrary:
    def __init__(self, cfg: dict[str, Any] | None = None):
        self.cfg = cfg or settings.section("media")
        LIB_DIR.mkdir(parents=True, exist_ok=True)
        self.timeout = float(self.cfg.get("timeout_s", 8))
        self.max_candidates = int(self.cfg.get("max_candidates", 8))
        self.max_bytes = int(self.cfg.get("max_bytes", 3_000_000))
        self.max_side = int(self.cfg.get("max_side", 800))
        self.duration_s = float(self.cfg.get("duration_s", 4))
        self.enabled = bool(self.cfg.get("enabled", True))
        self.last: dict[str, Any] = {}

    def as_dict(self) -> dict[str, Any]:
        files = [p.name for p in LIB_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXTS]
        return {"ok": True, "enabled": self.enabled, "duration_s": self.duration_s,
                "library_files": len(files), "last": self.last}

    def _local(self, query: str) -> Path | None:
        """离线预置素材：把图片命名为「西瓜.jpg」放进 library/ 即可被优先命中。"""
        n = normalize_query(query)
        for p in LIB_DIR.iterdir():
            if p.is_file() and p.suffix.lower() in IMG_EXTS and normalize_query(p.stem) == n:
                return p
        return None

    def cached_path(self, query: str) -> Path:
        key = hashlib.sha1(normalize_query(query).encode("utf-8")).hexdigest()[:16]
        return LIB_DIR / f"{key}.jpg"

    # ── 必应图片搜索候选 ─────────────────────────────────────────
    async def _candidates(self, client: httpx.AsyncClient, query: str) -> list[tuple[str, str, str]]:
        url = "https://cn.bing.com/images/search?q=" + quote(query)
        try:
            r = await client.get(url, headers={"User-Agent": UA}, timeout=self.timeout)
        except Exception:
            return []
        if r.status_code != 200:
            return []
        out: list[tuple[str, str, str]] = []
        for m in re.findall(r'class="iusc"[^>]*\sm="([^"]+)"', r.text)[:self.max_candidates]:
            try:
                d = json.loads(html_lib.unescape(m))
            except Exception:
                continue
            title = str(d.get("t") or "")
            # turl 优先：Bing CDN 稳定且尺寸适配；murl 为原图高清候选
            for key in ("turl", "murl"):
                u = str(d.get(key) or "")
                if u.startswith("http"):
                    out.append((key, u, title))
        return out

    async def _try_download(self, client: httpx.AsyncClient,
                            item: tuple[str, str, str]) -> dict[str, Any] | None:
        kind, url, title = item
        try:
            r = await client.get(url, timeout=self.timeout, follow_redirects=True,
                                 headers={"User-Agent": UA, "Referer": "https://cn.bing.com/"})
            if r.status_code != 200:
                return None
            data = r.content
            if len(data) < 2000 or len(data) > self.max_bytes or not guess_media_type(data):
                return None
            im = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if im is None:
                return None
            h, w = im.shape[:2]
            if min(h, w) < 120:
                return None
            if max(h, w) > self.max_side:
                s = self.max_side / max(h, w)
                im = cv2.resize(im, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
                h, w = im.shape[:2]
            ok, buf = cv2.imencode(".jpg", im, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if not ok:
                return None
            return {"bytes": buf.tobytes(), "width": w, "height": h,
                    "source": kind, "title": title, "origin": url}
        except Exception:
            return None

    async def _fetch_remote(self, query: str) -> dict[str, Any] | None:
        async with httpx.AsyncClient() as client:
            cands = await self._candidates(client, query)
            if not cands:
                return None
            tasks = [asyncio.create_task(self._try_download(client, c)) for c in cands]
            pending = set(tasks)
            found: dict[str, Any] | None = None
            try:
                while pending:
                    done, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_COMPLETED, timeout=self.timeout)
                    for t in done:
                        try:
                            r = t.result()
                        except Exception:
                            continue
                        if r:
                            found = r
                            break
                    if found or not done:
                        break
            finally:
                for t in pending:
                    t.cancel()
            return found

    # ── 对外：取一张可直接展示的素材 ──────────────────────────────
    async def fetch(self, query: str) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            return {"ok": False, "msg": "没有给出展示主题"}
        if not self.enabled:
            return {"ok": False, "msg": "素材展示当前被关闭了"}

        local = self._local(q)
        if local:
            raw = local.read_bytes()
            info = {"ok": True, "query": q, "filename": local.name,
                    "url": "/media/library/" + local.name, "cached": True, "source": "local",
                    "bytes": len(raw), "title": q, "duration_s": self.duration_s}
            self.last = info
            return info

        path = self.cached_path(q)
        if path.exists():
            info = {"ok": True, "query": q, "filename": path.name,
                    "url": "/media/library/" + path.name, "cached": True, "source": "cache",
                    "bytes": path.stat().st_size, "title": q, "duration_s": self.duration_s}
            self.last = info
            return info

        got = await self._fetch_remote(q)
        if not got:
            return {"ok": False, "msg": "没找到这个主题的图片"}
        path.write_bytes(got["bytes"])
        info = {"ok": True, "query": q, "filename": path.name,
                "url": "/media/library/" + path.name, "cached": False,
                "source": got["source"], "origin": got["origin"],
                "width": got["width"], "height": got["height"],
                "bytes": len(got["bytes"]), "title": got["title"] or q,
                "duration_s": self.duration_s, "fetched_at": time.time()}
        self.last = info
        return info

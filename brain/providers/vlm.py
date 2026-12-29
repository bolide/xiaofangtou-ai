"""视觉理解：多模态大模型 + OpenCV 本地轻量分析（颜色/人脸/帧差运动）。"""
from __future__ import annotations

import base64
from typing import Any

import cv2
import httpx
import numpy as np

from ..config import settings

# 开放词表识别：一次调用同时拿「短物体名」与「颜色/形状/特征短句」，
# 突破端侧 COCO 80 类限制（魔方、乐高、遥控器等词表外物体也能说清）。
OPEN_VOCAB_PROMPT = (
    "看画面里最靠近镜头、被人拿在手里的物体，严格用两行中文回答：\n"
    "第一行：只写物体名称，不超过12字；\n"
    "第二行：用一句完整中文补充它的颜色、配色、形状或明显特征，不超过30字；\n"
    "确实看不出就只写『看不清』，不要输出其他内容。"
)
# 场景描述：比旧的「一句话描述画面」多要求颜色/配色与方位细节。
SCENE_PROMPT = (
    "用一句中文描述这台小机器人摄像头看到的画面："
    "说出主要物体、它的颜色或配色，以及相对方位（左/中/右），不超过50字。"
)


def local_vision(frame_jpeg: bytes, prev_gray: np.ndarray | None = None) -> dict[str, Any]:
    """离线轻量视觉：2MP 摄像头 + MT8167S 上只做低成本分析，重识别交给云端 VLM。"""
    arr = np.frombuffer(frame_jpeg, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        return {"ok": False, "error": "无法解码 JPEG"}
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    result: dict[str, Any] = {"ok": True, "width": bgr.shape[1], "height": bgr.shape[0]}

    # 颜色目标占比与中心方位（与 XRobot /detect 三色保持一致）
    ranges = {
        "red": ((0, 100, 100), (10, 255, 255)),
        "green": ((35, 60, 60), (85, 255, 255)),
        "blue": ((95, 60, 60), (135, 255, 255)),
    }
    colors: dict[str, Any] = {}
    for name, (lo, hi) in ranges.items():
        mask = cv2.inRange(hsv, np.array(lo), np.array(hi))
        area = int(cv2.countNonZero(mask))
        ratio = area / max(1, bgr.shape[0] * bgr.shape[1])
        if ratio > 0.01:
            ys, xs = np.where(mask > 0)
            cx = float(np.mean(xs)) / bgr.shape[1] if xs.size else 0.5
            colors[name] = {
                "ratio": round(ratio, 4),
                "center_x": round(cx, 3),
                "bearing": "左" if cx < 0.4 else ("右" if cx > 0.6 else "正前方"),
            }
    result["colors"] = colors

    # 运动检测（帧差）
    if prev_gray is not None and prev_gray.shape == gray.shape:
        diff = cv2.absdiff(prev_gray, gray)
        motion_ratio = float(np.mean(cv2.threshold(diff, 25, 255, cv2.THRESH_BINARY)[1] > 0))
        result["motion_ratio"] = round(motion_ratio, 4)
    result["gray"] = gray
    return result


def frame_metrics(frame_jpeg: bytes) -> dict[str, Any]:
    """画面质量/近障启发式诊断：清晰度用于自动对焦闭环，中央下方 ROI 用于近障兜底。

    - sharpness: 拉普拉斯方差（对焦评价函数），并按亮度归一避免暗画面误判
    - front_fill: 中央下方 ROI 的边缘密度，近距离大物体会显著抬高
    """
    arr = np.frombuffer(frame_jpeg, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        return {"ok": False, "error": "无法解码 JPEG"}
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    # 统一到 320x240 基准尺度再评价，保证换预览分辨率后阈值仍可比
    base = cv2.resize(gray, (320, 240), interpolation=cv2.INTER_AREA) \
        if (w, h) != (320, 240) else gray
    lap = float(cv2.Laplacian(base, cv2.CV_64F).var())
    brightness = float(base.mean())
    # 近处大物体：中央下方区域的边缘密度 + 与整体亮度的偏离
    roi = base[int(240 * 0.35):int(240 * 0.95), int(320 * 0.20):int(320 * 0.80)]
    edges = cv2.Canny(roi, 60, 160)
    edge_ratio = float(np.mean(edges > 0))
    roi_std = float(roi.std())
    return {
        "ok": True, "width": w, "height": h,
        "sharpness": round(lap, 1),
        "sharpness_norm": round(lap / max(1.0, brightness), 2),
        "brightness": round(brightness, 1),
        "front_edge_ratio": round(edge_ratio, 4),
        "roi_std": round(roi_std, 1),
        "jpeg_bytes": len(frame_jpeg),
    }


def heuristic_obstacle(metrics: dict[str, Any], edge_threshold: float = 0.16) -> bool:
    """纯图像启发式：中央下方出现密集边缘/复杂纹理时认为有近障（端侧小模型不可用时的兜底）。"""
    return bool(metrics.get("ok") and metrics.get("front_edge_ratio", 0) >= edge_threshold)


class MockVLM:
    """离线视觉描述：结合本地颜色/运动分析生成可读描述。"""

    def __init__(self, cfg: dict[str, Any] | None = None):
        self.cfg = cfg or settings.provider("vlm")
        self.prev_gray: np.ndarray | None = None

    async def describe(self, frame_jpeg: bytes, question: str = "") -> dict[str, Any]:
        info = local_vision(frame_jpeg, self.prev_gray)
        if not info.get("ok"):
            return {"ok": False, "description": "摄像头画面不可用", "raw": info}
        self.prev_gray = info.pop("gray")
        colors = info.get("colors") or {}
        parts = []
        if colors:
            for name, c in colors.items():
                zh = {"red": "红色", "green": "绿色", "blue": "蓝色"}[name]
                parts.append(f"{zh}物体在{c['bearing']}")
        else:
            parts.append("视野里没有明显的红绿蓝高饱和目标")
        if info.get("motion_ratio", 0) > 0.03:
            parts.append("画面中有东西在移动")
        desc = "，".join(parts) + "。（离线视觉模式，接入多模态模型后可执行细粒度识别）"
        return {"ok": True, "description": desc, "raw": info, "colors": colors}


class OpenAIVLM:
    def __init__(self, cfg: dict[str, Any]):
        self.api_base = str(cfg.get("api_base", "https://dashscope.aliyuncs.com/compatible-mode/v1")).rstrip("/")
        self.api_key = str(cfg.get("api_key", ""))
        self.model = str(cfg.get("model", "qwen-vl-max-latest"))
        self.max_bytes = int(settings.get("vision.vlm_max_bytes", 400000))
        self.timeout = 45.0
        self.prev_gray: np.ndarray | None = None

    async def describe(self, frame_jpeg: bytes, question: str = "") -> dict[str, Any]:
        local = local_vision(frame_jpeg, self.prev_gray)
        if not local.get("ok"):
            return {"ok": False, "description": "摄像头画面不可用", "raw": local}
        self.prev_gray = local.pop("gray")
        # 压缩到限额内，避免 1GB 内存设备与接口带宽压力
        if len(frame_jpeg) > self.max_bytes:
            arr = np.frombuffer(frame_jpeg, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            scale = (self.max_bytes / len(frame_jpeg)) ** 0.5
            small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            ok, frame_jpeg = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            frame_jpeg = frame_jpeg.tobytes()
        b64 = base64.b64encode(frame_jpeg).decode("ascii")
        prompt = question or "用一句简洁的中文描述这台小机器人摄像头看到的画面，重点说明物体及其相对方位（左/中/右），不超过50字。"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self.api_base}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    # DeepSeek 的视觉模型默认走思考模式，content 会为空、答案在 reasoning_content 里；
                    # 显式关闭 thinking 才能拿到可直接播报的短句。
                    json={"model": self.model, "max_tokens": 200,
                          "thinking": {"type": "disabled"},
                          "messages": [{"role": "user", "content": [
                              {"type": "text", "text": prompt},
                              {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                          ]}]},
                )
                resp.raise_for_status()
                msg = resp.json()["choices"][0]["message"]
                desc = str(msg.get("content") or msg.get("reasoning_content") or "").strip()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "description": "云端视觉暂不可用", "error": str(exc)[:200], "raw": local}
        if not desc:
            return {"ok": False, "description": "云端视觉返回为空", "raw": local}
        return {"ok": True, "description": desc, "raw": local, "colors": local.get("colors") or {}}


def build_vlm(cfg: dict[str, Any] | None = None) -> MockVLM | OpenAIVLM:
    cfg = cfg or settings.provider("vlm")
    if cfg.get("type") == "openai" and cfg.get("api_key"):
        return OpenAIVLM(cfg)
    return MockVLM(cfg)

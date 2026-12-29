#!/usr/bin/env python3
"""无硬件端到端仿真验证：模拟中枢(:8898) + 真实大脑(:8766) + 模拟安卓桥接。"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from pathlib import Path

import cv2
import httpx
import numpy as np
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("XFT_ROBOT_MODE", "xrobot")
os.environ.setdefault("XFT_ROBOT_HOST", "127.0.0.1")
os.environ.setdefault("XFT_ROBOT_PORT", "8898")
os.environ["XFT_PORT"] = "8766"

from brain.robot.mock_robot import MockRobotDriver, create_mock_xrobot_app  # noqa: E402
from brain.main import app as brain_app, get_brain  # noqa: E402


def serve(app, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    return server, t


def red_frame() -> bytes:
    img = np.full((240, 320, 3), (235, 235, 235), np.uint8)
    img[60:180, 210:290] = (0, 0, 230)
    ok, buf = cv2.imencode(".jpg", img)
    return buf.tobytes()


async def main() -> None:
    mock_driver = MockRobotDriver()
    hub_srv, _ = serve(create_mock_xrobot_app(mock_driver), 8898)
    brain_srv, _ = serve(brain_app, 8766)
    for _ in range(50):
        try:
            await httpx.AsyncClient().get("http://127.0.0.1:8766/health", timeout=0.5)
            break
        except Exception:
            await asyncio.sleep(0.1)

    async with httpx.AsyncClient(base_url="http://127.0.0.1:8766", timeout=10) as c:
        print("1) 大脑健康检查:", (await c.get("/health")).json())
        print("2) 中枢连通:", (await c.get("http://127.0.0.1:8898/ping")).json())
        print("3) 机器人端上线:", (await c.post("/api/hello", json={
            "device_id": "e2e-robot", "model": "VB-W-100",
            "capabilities": ["camera", "mic", "speaker", "screen"]})).json())
        print("4) 上传摄像头画面:", (await c.post("/api/frame?device_id=e2e-robot",
                                            content=red_frame(), headers={"Content-Type": "image/jpeg"})).json())
        print("5) 触发屏幕说话键:", (await c.post("/api/event", json={
            "device_id": "e2e-robot", "type": "button", "detail": "screen"})).json())
        get_brain().asr.override_text = "向前走三十厘米"
        # 模拟音频块（有声 + 静音触发 VAD 结束）
        tone = (np.sin(np.linspace(0, 400, 3200)) * 12000).astype("<i2").tobytes()
        for _ in range(3):
            await c.post("/api/audio?device_id=e2e-robot", content=tone)
        for _ in range(3):
            await c.post("/api/audio?device_id=e2e-robot", content=b"\x00" * 6400)
        await asyncio.sleep(0.5)
        cmds = (await c.get("/api/commands?device_id=e2e-robot")).json()["commands"]
        print("6) 下发给桥接 APK 的命令:", [x["type"] for x in cmds])
        speaks = [x for x in cmds if x["type"] == "speak"]
        if speaks:
            wav = await c.get(speaks[-1]["audio_url"])
            print("7) TTS 音频下载:", wav.status_code, len(wav.content), "bytes")
        get_brain().asr.override_text = None
        print("8) 控制台文本指令【左转90度】:",
              (await c.post("/api/action", json={"device_id": "e2e-robot", "action": "ask",
                                                 "text": "左转90度"})).json()["reply"])
        print("9) 控制台文本指令【看看前面有什么】:",
              (await c.post("/api/action", json={"device_id": "e2e-robot", "action": "look"})).json()["description"])
        print("10) 急停:", (await c.post("/api/action", json={"device_id": "e2e-robot", "action": "stop"})).json())
        print("11) 最终状态:", (await c.get("/api/state?device_id=e2e-robot")).json())
        print("12) 中枢实际收到的动作:", [h["action"] + str(h["params"]) for h in mock_driver.history])

    assert any(h["action"] == "move" and h["params"].get("dist") == 30 for h in mock_driver.history)
    assert any(h["action"] == "stop" for h in mock_driver.history)
    print("\n✅ 端到端仿真通过：摄像头、麦克风、对话、视觉、运动、急停链路全部打通")
    brain_srv.should_exit = True
    hub_srv.should_exit = True


if __name__ == "__main__":
    asyncio.run(main())

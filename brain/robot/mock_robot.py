"""本地仿真驱动与 XRobot 兼容 HTTP 仿真服务，用于无硬件阶段的全链路验证。"""
from __future__ import annotations

import asyncio
import copy
import time
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from .xrobot import RobotCommandResult, RobotDriver


class MockRobotDriver(RobotDriver):
    """记录所有动作并维护虚拟位姿，行为与真实 XRobot 中枢接口一致。"""

    def __init__(self, execute: bool = True):
        self.execute = execute
        self.history: list[dict[str, Any]] = []
        self.x_cm = 0.0
        self.y_cm = 0.0
        self.heading_deg = 0.0  # 0=正前方，正=左
        self.head_deg = 0.0
        self.busy = False
        self.pending = 0
        self.executed = 0
        self.started_at = time.time()
        self._lock = asyncio.Lock()

    def _record(self, action: str, params: dict[str, Any], ok: bool = True, msg: str = "") -> RobotCommandResult:
        entry = {
            "action": action,
            "params": params,
            "ok": ok,
            "msg": msg,
            "at": time.time(),
            "pose": {"x_cm": round(self.x_cm, 2), "y_cm": round(self.y_cm, 2),
                     "heading_deg": round(self.heading_deg, 1), "head_deg": round(self.head_deg, 1)},
        }
        self.history.append(entry)
        return RobotCommandResult(ok=ok, action=action, params=params, raw=entry, msg=msg)

    async def _enqueue(self, action: str, params: dict[str, Any]) -> RobotCommandResult:
        self.pending += 1
        async with self._lock:
            self.pending -= 1
            if not self.execute:
                return self._record(action, params, ok=True, msg="no_hardware 模式：仅记录")
            self.busy = True
            try:
                await asyncio.sleep(0.05)
                if action == "move":
                    dist = float(params["dist"])
                    rad = self.heading_deg * 3.141592653589793 / 180.0
                    self.x_cm += dist * __import__("math").cos(rad)
                    self.y_cm += dist * __import__("math").sin(rad)
                elif action in ("turn", "rawTurn"):
                    self.heading_deg = (self.heading_deg + float(params["angle"])) % 360
                elif action == "head":
                    self.head_deg = float(params["angle"])
                self.executed += 1
                return self._record(action, params)
            finally:
                self.busy = False

    async def ping(self) -> dict[str, Any]:
        return {"ok": True, "driver": "visbot", "ready": True, "name": "优必选 小方头(仿真)", "drivers": "visbot"}

    async def capabilities(self) -> list[str]:
        return ["move", "turn", "head", "vision", "status"]

    async def status(self) -> dict[str, Any]:
        return {"ok": True, "driver": "visbot",
                "status": f"x={self.x_cm:.1f}cm y={self.y_cm:.1f}cm heading={self.heading_deg:.0f}° head={self.head_deg:.0f}°",
                "pose": {"x_cm": self.x_cm, "y_cm": self.y_cm, "heading_deg": self.heading_deg, "head_deg": self.head_deg}}

    async def queue(self) -> dict[str, Any]:
        return {"ok": True, "pending": self.pending, "busy": self.busy, "gap_ms": 300, "executed": self.executed}

    async def move(self, dist: float = 30, speed: float = 8, wait: bool = True) -> RobotCommandResult:
        return await self._enqueue("move", {"dist": float(dist), "speed": float(speed)})

    async def turn(self, angle: float = 90, speed: float = 60, wait: bool = True) -> RobotCommandResult:
        return await self._enqueue("turn", {"angle": float(angle), "speed": float(speed)})

    async def head(self, angle: float = 0, speed: float = 0, wait: bool = True) -> RobotCommandResult:
        return await self._enqueue("head", {"angle": float(angle), "speed": float(speed)})

    async def detect(self, color: str = "red", wait: bool = True) -> RobotCommandResult:
        return await self._enqueue("detect", {"color": str(color)})

    async def goto(self, color: str = "red", wait: bool = True) -> RobotCommandResult:
        return await self._enqueue("goto", {"color": str(color)})

    async def stop(self) -> RobotCommandResult:
        return self._record("stop", {})


def create_mock_xrobot_app(driver: MockRobotDriver | None = None) -> FastAPI:
    """生成与 XRobotHub 接口兼容的 HTTP 仿真服务（供机器人端 APK 联调）。"""
    app = FastAPI(title="XRobot Mock Hub")
    bot = driver or MockRobotDriver()

    @app.get("/ping")
    async def ping():
        return await bot.ping()

    @app.get("/capabilities")
    async def capabilities():
        return {"ok": True, "capabilities": await bot.capabilities()}

    @app.get("/status")
    async def status():
        return await bot.status()

    @app.get("/info")
    async def info():
        return {"ok": True, "info": "XRobot 仿真中枢 · 优必选 小方头"}

    @app.get("/queue")
    async def queue():
        return await bot.queue()

    @app.get("/move")
    async def move(dist: float = 30, speed: float = 8, wait: int = 1):
        res = await bot.move(dist, speed, bool(wait))
        return res.raw

    @app.get("/turn")
    async def turn(angle: float = 90, speed: float = 60, wait: int = 1):
        res = await bot.turn(angle, speed, bool(wait))
        return res.raw

    @app.get("/rawTurn")
    async def raw_turn(angle: float = 90, speed: float = 60, wait: int = 1):
        res = await bot.turn(angle, speed, bool(wait))
        return res.raw

    @app.get("/head")
    async def head(angle: float = 0, speed: float = 0, wait: int = 1):
        res = await bot.head(angle, speed, bool(wait))
        return res.raw

    @app.get("/detect")
    async def detect(color: str = "red", wait: int = 1):
        res = await bot.detect(color, bool(wait))
        return res.raw

    @app.get("/goto")
    async def goto(color: str = "red", wait: int = 1):
        res = await bot.goto(color, bool(wait))
        return res.raw

    @app.get("/stop")
    async def stop():
        res = await bot.stop()
        return {"ok": True, "cleared": len(bot.history), **res.raw}

    @app.post("/{path:path}")
    async def post_fallback(path: str, request: Request):
        raw = await request.body()
        body = await request.json() if raw else {}
        return JSONResponse({"ok": True, "path": path, "received": body})

    return app

"""安全策略层：所有物理动作必须经过此处，禁止越界、超时与危险组合。"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..config import settings
from .xrobot import RobotCommandResult, RobotDriver


class SafetyViolation(Exception):
    """动作被安全策略拒绝。"""


class SafeRobot:
    def __init__(self, driver: RobotDriver, cfg: dict[str, Any] | None = None):
        self.driver = driver
        self.cfg = cfg or settings.section("safety")
        self._lock = asyncio.Lock()
        self.session_distance_cm = 0.0
        self.actions_executed = 0
        self.last_action_at = 0.0
        self.emergency_until = 0.0
        self.history: list[dict[str, Any]] = []

    def reset_session(self) -> None:
        self.session_distance_cm = 0.0
        self.actions_executed = 0

    def clamp_move(self, dist: float, speed: float) -> tuple[float, float]:
        max_dist = float(self.cfg.get("max_move_cm", 60))
        max_speed = float(self.cfg.get("max_speed_cm_s", 12))
        if not -max_dist <= dist <= max_dist:
            dist = max(-max_dist, min(max_dist, dist))
        if speed == 0:
            speed = 8.0
        speed = max(-max_speed, min(max_speed, float(speed)))
        if abs(dist) > self.session_budget_left():
            dist = self.session_budget_left() * (1 if dist > 0 else -1)
        return round(dist, 2), round(speed, 2)

    def clamp_turn(self, angle: float, speed: float) -> tuple[float, float]:
        max_angle = float(self.cfg.get("max_turn_deg", 180))
        max_speed = float(self.cfg.get("max_turn_speed_deg_s", 90))
        angle = max(-max_angle, min(max_angle, float(angle)))
        speed = max(-max_speed, min(max_speed, float(speed) or 60.0))
        return round(angle, 2), round(speed, 2)

    def clamp_head(self, angle: float) -> float:
        lo = float(self.cfg.get("head_min_deg", -25))
        hi = float(self.cfg.get("head_max_deg", 23))
        return round(max(lo, min(hi, float(angle))), 2)

    def session_budget_left(self) -> float:
        return max(0.0, float(self.cfg.get("max_session_distance_cm", 300)) - self.session_distance_cm)

    def is_stop_keyword(self, text: str) -> bool:
        low = (text or "").strip().lower()
        return any(k.lower() in low for k in self.cfg.get("stop_keywords", ["停下", "停", "别动", "急停", "stop"]))

    async def _guard(self, action: str) -> str | None:
        if time.time() < self.emergency_until:
            return "急停冷却中，拒绝执行移动动作"
        max_per_utt = int(self.cfg.get("max_actions_per_utterance", 6))
        if self.actions_executed >= max_per_utt:
            return f"单条指令动作数已达上限({max_per_utt})"
        return None

    async def _run(self, action: str, params: dict[str, Any], coro_factory) -> RobotCommandResult:
        async with self._lock:
            reason = await self._guard(action)
            if reason:
                res = RobotCommandResult(ok=False, action=action, params=params, msg=reason, blocked=True)
                self._log(res)
                return res
            res = await coro_factory()
            self._log(res)
            if res.ok and action in ("move", "goto"):
                self.session_distance_cm += abs(float(params.get("dist", 0)))
            if res.ok:
                self.actions_executed += 1
                self.last_action_at = time.time()
            return res

    def _log(self, res: RobotCommandResult) -> None:
        self.history.append({"action": res.action, "params": res.params, "ok": res.ok,
                             "blocked": res.blocked, "msg": res.msg, "at": time.time()})
        if len(self.history) > 200:
            del self.history[:100]

    async def move(self, dist: float = 30, speed: float = 8, wait: bool = True) -> RobotCommandResult:
        # XRobotHub 约定：distance 必须为正，后退用负速度。
        # 上层（本地规则引擎 / 远程 LLM / 手动接口）常用负距离表达后退，这里统一归一。
        if dist < 0:
            dist = -dist
            speed = -abs(speed or 8)
        d, s = self.clamp_move(dist, speed)
        params = {"dist": d, "speed": s}
        if abs(d) < 0.1:
            return RobotCommandResult(ok=False, action="move", params=params,
                                      msg="本次会话移动预算已用尽，请重启会话或急停重置", blocked=True)
        return await self._run("move", params, lambda: self.driver.move(d, s, wait))

    async def turn(self, angle: float = 90, speed: float = 60, wait: bool = True) -> RobotCommandResult:
        a, s = self.clamp_turn(angle, speed)
        params = {"angle": a, "speed": s}
        return await self._run("turn", params, lambda: self.driver.turn(a, s, wait))

    async def head(self, angle: float = 0, speed: float = 0, wait: bool = True) -> RobotCommandResult:
        a = self.clamp_head(angle)
        params = {"angle": a}
        return await self._run("head", params, lambda: self.driver.head(a, speed, wait))

    async def detect(self, color: str = "red", wait: bool = True) -> RobotCommandResult:
        color = str(color).lower()
        if color not in ("red", "green", "blue"):
            return RobotCommandResult(ok=False, action="detect", params={"color": color},
                                      msg="仅支持 red/green/blue 颜色检测", blocked=True)
        return await self._run("detect", {"color": color}, lambda: self.driver.detect(color, wait))

    async def goto(self, color: str = "red", wait: bool = True) -> RobotCommandResult:
        color = str(color).lower()
        if color not in ("red", "green", "blue"):
            return RobotCommandResult(ok=False, action="goto", params={"color": color},
                                      msg="仅支持 red/green/blue 颜色追踪", blocked=True)
        return await self._run("goto", {"color": color}, lambda: self.driver.goto(color, wait))

    async def stop(self, cooldown_s: float = 1.5) -> RobotCommandResult:
        async with self._lock:
            self.emergency_until = time.time() + cooldown_s
            res = await self.driver.stop()
            self._log(res)
            return res

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_distance_cm": round(self.session_distance_cm, 2),
            "budget_left_cm": round(self.session_budget_left(), 2),
            "actions_executed": self.actions_executed,
            "last_action_at": self.last_action_at,
            "emergency_active": time.time() < self.emergency_until,
        }

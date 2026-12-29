"""导航与避障：把「步数 / 方向 / 一直走到碰到东西」拆成分段移动。

每一段移动之前，先用设备端 EfficientDet-Lite0 扫描正前方（obstacle_scan），
发现障碍立即停下；allow_avoid 时按障碍方位做蛇形绕行。端侧扫描超时则用
PC 侧 OpenCV 启发式兜底。所有物理动作仍经过 SafeRobot 安全层。
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any

from ..config import settings
from ..models import Command
from ..providers.vlm import frame_metrics, heuristic_obstacle
from .safety import SafeRobot

DIRECTIONS = ("forward", "back", "left", "right")
DIR_ZH = {"forward": "往前", "back": "往后", "left": "往左", "right": "往右"}


class Navigator:
    def __init__(self, safe: SafeRobot, cfg: dict[str, Any] | None = None):
        self.safe = safe
        self.cfg = cfg or settings.section("navigation")
        self.last: dict[str, Any] = {}
        self.active = False

    def step_s(self) -> float:
        """一步的时长（秒）。默认 1.0，即「一秒一步」。"""
        try:
            val = float(self.cfg.get("step_s", 1.0))
        except (TypeError, ValueError):
            val = 1.0
        return max(0.2, min(10.0, val))

    def step_cm(self) -> float:
        """一步的距离（厘米）= 名义速度 × 一步时长。

        现场标定后可在配置里显式写 step_cm 覆盖换算结果（例如实测一步走了
        11cm 就填 11），这样「一秒一步」与真实位移可以同时对齐。
        """
        try:
            explicit = float(self.cfg.get("step_cm") or 0)
        except (TypeError, ValueError):
            explicit = 0.0
        if explicit > 0:
            return round(explicit, 2)
        try:
            speed = float(self.cfg.get("speed_cm_s", 8))
        except (TypeError, ValueError):
            speed = 8.0
        return round(max(1.0, abs(speed) * self.step_s()), 2)

    def as_dict(self) -> dict[str, Any]:
        return {"active": self.active, "last": self.last,
                "step_s": self.step_s(), "step_cm": self.step_cm(),
                "segment_cm": self.step_cm(),
                "max_segments": int(self.cfg.get("max_segments", 14))}

    # ── 前方障碍扫描 ────────────────────────────────────────────
    async def check_front(self, sess: Any) -> dict[str, Any]:
        """下发扫描命令并等设备端上报；超时/异常时用本地图像启发式兜底。"""
        timeout = float(self.cfg.get("scan_timeout_s", 3.0))
        ev = sess.obstacle_event
        ev.clear()
        sess.last_obstacle = {}
        sess.push(Command(type="obstacle_scan"))
        try:
            await asyncio.wait_for(ev.wait(), timeout)
            r = dict(sess.last_obstacle)
            if r.get("ok"):
                return {"obstacle": bool(r.get("obstacle")), "source": "on-device",
                        "label": str(r.get("label_zh") or "东西"),
                        "bearing": str(r.get("bearing") or "正前方"),
                        "ratio": float(r.get("ratio") or 0), "raw": r}
        except Exception:
            pass
        m = getattr(sess, "frame_metrics", None) or {}
        if not m and sess.latest_frame:
            m = frame_metrics(sess.latest_frame)
        return {"obstacle": heuristic_obstacle(m), "source": "heuristic",
                "label": "东西", "bearing": "正前方",
                "ratio": float(m.get("front_edge_ratio", 0)), "metrics": m}

    # ── 分段移动 + 避障 ──────────────────────────────────────────
    async def travel(self, sess: Any, direction: str = "forward", steps: int = 0,
                     until_obstacle: bool = False, avoid: bool = True) -> dict[str, Any]:
        direction = direction if direction in DIRECTIONS else "forward"
        # 一秒一步：一步 = step_s 秒的行走，换算成厘米后每段（=一步）恰好执行这么远。
        step_s = self.step_s()
        step_cm = self.step_cm()
        seg_cm = step_cm
        max_segments = int(self.cfg.get("max_segments", 14))
        max_cm = float(self.cfg.get("max_travel_cm", 200))
        max_avoid = int(self.cfg.get("max_avoid_tries", 2))
        deadline = time.time() + float(self.cfg.get("timeout_s", 90))
        speed = float(self.cfg.get("speed_cm_s", 8))
        started = time.time()

        if self.active:  # 事件循环内检查+置位之间无 await，天然互斥，避免两条指令并发驱动轮子
            return {"ok": False, "msg": "正在导航中，先等这一趟走完", "moved_cm": 0.0}
        total = max_cm if until_obstacle else max(0.0, float(steps) * step_cm)
        total = min(total, max_cm, max(0.0, self.safe.session_budget_left()))
        if total < 1:
            return {"ok": False, "msg": "移动预算已用尽或没有指定步数", "moved_cm": 0.0}

        # 段长固定为「一步」，不再把总距离平均摊到段里，保证每段都是一秒一步
        segments = min(max_segments, max(1, math.ceil(total / max(1.0, step_cm))))
        seg = round(step_cm, 2)
        planned_cm = round(seg * segments, 2)
        moved = 0.0
        stopped = False
        avoids = 0
        notes: list[str] = []
        self.active = True

        # 左/右横移：小方头只有两轮，靠「转向 90° → 前进 → 转回」实现
        heading = 0.0
        if direction == "left":
            heading = 90.0
        elif direction == "right":
            heading = -90.0
        if heading:
            await self.safe.turn(heading, 60)

        try:
            for i in range(segments):
                if time.time() > deadline:
                    notes.append("时间到，先停一下")
                    break
                # 后退时摄像头看不到行进方向，跳过视觉避障（仍受安全层约束）
                if direction != "back" and self.cfg.get("check_before_segment", True):
                    front = await self.check_front(sess)
                    if front.get("obstacle"):
                        # 只清动作队列，不加急停冷却，否则紧接着的绕行会被 _guard 拒绝
                        await self.safe.stop(cooldown_s=0.0)
                        stopped = True
                        notes.append(f"前面有{front.get('label', '东西')}（{front.get('bearing', '正前方')}），我停下了")
                        if avoid and avoids < max_avoid:
                            # 障碍在左就往右绕，在右就往左绕，正前方默认往右
                            bearing = front.get("bearing", "正前方")
                            turn = -55.0 if bearing == "左" else 55.0
                            await self.safe.turn(turn, 60)
                            await self.safe.move(min(25.0, seg_cm * 2), speed)
                            await self.safe.turn(-turn, 60)
                            avoids += 1
                            notes.append("我绕过去啦")
                            stopped = False
                            continue
                        break
                dist = seg
                spd = -abs(speed) if direction == "back" else abs(speed)
                res = await self.safe.move(dist, spd)
                if not res.ok:
                    notes.append("这一步没动成")
                    break
                moved += dist
                if until_obstacle and i + 1 >= segments:
                    notes.append("走到安全上限啦")
        finally:
            if heading and self.cfg.get("restore_heading", True):
                await self.safe.turn(-heading, 60)
            self.active = False

        summary = {
            "ok": True, "direction": direction, "direction_zh": DIR_ZH.get(direction, direction),
            "steps": steps, "until_obstacle": until_obstacle, "avoid": avoid,
            "step_s": step_s, "step_cm": step_cm, "segment_cm": seg,
            "moved_cm": round(moved, 1), "planned_cm": planned_cm,
            "moved_steps": int(round(moved / step_cm)), "elapsed_s": round(time.time() - started, 2),
            "segments": segments,
            "avoid_tries": avoids, "stopped_by_obstacle": stopped,
            "notes": notes,
        }
        self.last = summary
        return summary

    @staticmethod
    def note(summary: dict[str, Any], step_cm: float = 8.0) -> str:
        """生成给用户听的中文短句（不暴露参数/JSON）。步长按「一秒一步」换算。"""
        parts = []
        if summary.get("stopped_by_obstacle"):
            parts.append("前面有东西，我停下啦")
        if summary.get("avoid_tries"):
            parts.append("我绕了一下")
        if summary.get("moved_cm"):
            cm = float(summary["moved_cm"])
            unit = max(1.0, float(step_cm or 8.0))
            n = int(round(cm / unit))
            parts.append(f"{summary.get('direction_zh', '往前')}走了{n}步" if n > 0
                         else f"{summary.get('direction_zh', '往前')}挪了一点点")
        for n in summary.get("notes", []):
            if "走到安全上限" in n or "时间到" in n:
                parts.append(n)
        return "，".join(parts) or "好～"

    # ── 自动聚焦闭环（画面糊时前后微调找最清晰位置） ──────────────
    async def auto_focus(self, sess: Any) -> dict[str, Any]:
        """等待连续对焦；仍不清晰则前后小幅移动，按清晰度选最优位置。"""
        settle = float(self.cfg.get("focus_settle_s", 1.2))
        micro_cm = float(self.cfg.get("focus_micro_cm", 8))
        min_sharp = float(self.cfg.get("focus_min_sharpness", 2.0))
        before = float(getattr(sess, "frame_metrics", {}).get("sharpness_norm", 0) or 0)

        async def wait_frame(timeout: float = 2.0) -> float:
            fid = sess.frame_id
            end = time.time() + timeout
            while time.time() < end and sess.frame_id == fid:
                await asyncio.sleep(0.15)
            m = getattr(sess, "frame_metrics", None) or {}
            return float(m.get("sharpness_norm", 0) or 0)

        best = before
        await asyncio.sleep(settle)
        best = max(best, await wait_frame())
        adjustments: list[dict[str, Any]] = []
        if best < min_sharp:
            # 先后退再前进，覆盖「太近」和「太远」两种失焦原因
            for dist in (-micro_cm, micro_cm * 2):
                await self.safe.move(abs(dist), -8 if dist < 0 else 8)
                s = await wait_frame()
                adjustments.append({"cm": dist, "sharpness_norm": s})
                if s > best * 1.15:
                    best = s
                else:
                    # 没变好就退回这一步，停在更清晰的位置
                    await self.safe.move(abs(dist), 8 if dist < 0 else -8)
                    break
        result = {"ok": True, "before": round(before, 2), "after": round(best, 2),
                  "adjustments": adjustments, "improved": best > before * 1.1}
        return result

"""AI 智能体定时任务：到点主动触发播报（例如『20分钟后告诉我饭煮好了』）。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

PERSIST = Path(__file__).resolve().parent.parent / "media" / "timers.json"


@dataclass
class Timer:
    id: str
    text: str
    due_at: float
    created_at: float
    device_id: str = "xiaofangtou-01"

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text,
                "remaining_s": max(0, int(self.due_at - time.time())),
                "due_at": self.due_at, "device_id": self.device_id}


class TimerScheduler:
    def __init__(self, on_fire: Callable[[Timer], Awaitable[None]]):
        self.timers: dict[str, Timer] = {}
        self.on_fire = on_fire
        self.task: asyncio.Task | None = None
        self._load()

    def _load(self) -> None:
        try:
            if PERSIST.exists():
                data = json.loads(PERSIST.read_text(encoding="utf-8"))
                now = time.time()
                for d in data:
                    t = Timer(**d)
                    if t.due_at > now:  # 过期任务不恢复，避免开机后集中轰炸
                        self.timers[t.id] = t
        except Exception:
            pass

    def _save(self) -> None:
        try:
            PERSIST.parent.mkdir(parents=True, exist_ok=True)
            PERSIST.write_text(json.dumps([asdict(t) for t in self.timers.values()],
                                         ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def schedule(self, text: str, seconds: float, device_id: str = "xiaofangtou-01") -> Timer:
        seconds = max(1.0, min(float(seconds), 7 * 86400))
        t = Timer(id=uuid.uuid4().hex[:10], text=str(text)[:100],
                  due_at=time.time() + seconds, created_at=time.time(), device_id=device_id)
        self.timers[t.id] = t
        self._save()
        return t

    def cancel(self, timer_id: str) -> bool:
        if timer_id in self.timers:
            del self.timers[timer_id]
            self._save()
            return True
        return False

    def list(self) -> list[dict[str, Any]]:
        return sorted((t.public() for t in self.timers.values()), key=lambda x: x["due_at"])

    def start(self) -> None:
        if self.task is None or self.task.done():
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                # 同步构造（pytest fixture / 无事件循环）时由 lifespan 稍后启动
                return
            self.task = asyncio.create_task(self._loop(), name="xft-timer-loop")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            now = time.time()
            due = [t for t in list(self.timers.values()) if t.due_at <= now]
            for t in due:
                self.timers.pop(t.id, None)
                self._save()
                try:
                    await self.on_fire(t)
                except Exception as exc:  # noqa: BLE001
                    print(f"[定时任务] 触发失败: {exc}")

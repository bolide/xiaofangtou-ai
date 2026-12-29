"""XRobot 控制中枢 HTTP 客户端（对应 jingrongx/xrobotctl v1.0.x）。"""
from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class RobotCommandResult:
    ok: bool
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    msg: str = ""
    blocked: bool = False


class RobotDriver(ABC):
    """统一驱动接口，真实中枢与仿真器实现一致。"""

    @abstractmethod
    async def ping(self) -> dict[str, Any]: ...

    @abstractmethod
    async def capabilities(self) -> list[str]: ...

    @abstractmethod
    async def status(self) -> dict[str, Any]: ...

    @abstractmethod
    async def queue(self) -> dict[str, Any]: ...

    @abstractmethod
    async def move(self, dist: float = 30, speed: float = 8, wait: bool = True) -> RobotCommandResult: ...

    @abstractmethod
    async def turn(self, angle: float = 90, speed: float = 60, wait: bool = True) -> RobotCommandResult: ...

    @abstractmethod
    async def head(self, angle: float = 0, speed: float = 0, wait: bool = True) -> RobotCommandResult: ...

    @abstractmethod
    async def detect(self, color: str = "red", wait: bool = True) -> RobotCommandResult: ...

    @abstractmethod
    async def goto(self, color: str = "red", wait: bool = True) -> RobotCommandResult: ...

    @abstractmethod
    async def stop(self) -> RobotCommandResult: ...

    async def close(self) -> None:
        return None


class XRobotDriver(RobotDriver):
    """通过 HTTP 调用机器人端 8899 端口的 XRobot 中枢。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 8899,
                 timeout: float = 15.0, hosts: list[str] | None = None):
        # 多候选地址：USB(adb forward) 与 Wi-Fi 直连并存，断数据线后自动切换
        self.hosts = [str(h) for h in (hosts or [host]) if h] or [host]
        self.host = self.hosts[0]
        self.port = port
        self.base_url = f"http://{self.host}:{port}"
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout)
        return self._client

    async def _switch_host(self) -> bool:
        """当前中枢地址不通时切到下一个候选，并重建 HTTP 客户端。"""
        if len(self.hosts) < 2:
            return False
        i = self.hosts.index(self.host) if self.host in self.hosts else 0
        self.host = self.hosts[(i + 1) % len(self.hosts)]
        self.base_url = f"http://{self.host}:{self.port}"
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        return True

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        last = ""
        for _ in range(max(1, len(self.hosts))):
            try:
                resp = await self._get_client().get(path, params=params)
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    return {"ok": False, "msg": f"非 JSON 响应: {resp.text[:120]}"}
                return data  # 成功即锁定当前地址，避免每次请求都重复探测
            except (httpx.HTTPError, ValueError) as exc:
                last = f"XRobot 连接失败 ({self.base_url}{path}): {exc}"
                if not await self._switch_host():
                    break
        return {"ok": False, "msg": last}

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()

    async def ping(self) -> dict[str, Any]:
        return await self._get("/ping")

    async def capabilities(self) -> list[str]:
        data = await self._get("/capabilities")
        caps = data.get("capabilities") or []
        return [str(c) for c in caps]

    async def status(self) -> dict[str, Any]:
        return await self._get("/status")

    async def queue(self) -> dict[str, Any]:
        return await self._get("/queue")

    async def _action(self, name: str, params: dict[str, Any]) -> RobotCommandResult:
        q = {k: v for k, v in params.items() if v is not None}
        q["wait"] = "1" if params.get("wait", True) else "0"
        data = await self._get(f"/{name}", q)
        return RobotCommandResult(
            ok=bool(data.get("ok")),
            action=name,
            params={k: v for k, v in q.items() if k != "wait"},
            raw=data,
            msg=str(data.get("msg", "")),
        )

    async def move(self, dist: float = 30, speed: float = 8, wait: bool = True) -> RobotCommandResult:
        return await self._action("move", {"dist": dist, "speed": speed, "wait": wait})

    async def turn(self, angle: float = 90, speed: float = 60, wait: bool = True) -> RobotCommandResult:
        return await self._action("turn", {"angle": angle, "speed": speed, "wait": wait})

    async def head(self, angle: float = 0, speed: float = 0, wait: bool = True) -> RobotCommandResult:
        return await self._action("head", {"angle": angle, "speed": speed, "wait": wait})

    async def detect(self, color: str = "red", wait: bool = True) -> RobotCommandResult:
        return await self._action("detect", {"color": color, "wait": wait})

    async def goto(self, color: str = "red", wait: bool = True) -> RobotCommandResult:
        return await self._action("goto", {"color": color, "wait": wait})

    async def stop(self) -> RobotCommandResult:
        data = await self._get("/stop")
        return RobotCommandResult(ok=bool(data.get("ok")), action="stop", raw=data, msg=str(data.get("msg", "")))


def build_driver(cfg: dict[str, Any]) -> RobotDriver:
    mode = str(cfg.get("mode", "mock")).lower()
    if mode == "mock":
        from .mock_robot import MockRobotDriver
        return MockRobotDriver()
    if mode in ("xrobot", "real"):
        hosts = [str(h) for h in (cfg.get("xrobot_hosts") or []) if h]
        if not hosts:
            hosts = [str(cfg.get("xrobot_host", "127.0.0.1"))]
        return XRobotDriver(
            host=hosts[0], hosts=hosts,
            port=int(cfg.get("xrobot_port", 8899)),
            timeout=float(cfg.get("timeout", 15.0)),
        )
    if mode == "no_hardware":
        from .mock_robot import MockRobotDriver
        return MockRobotDriver(execute=False)
    raise ValueError(f"未知机器人模式: {mode}")

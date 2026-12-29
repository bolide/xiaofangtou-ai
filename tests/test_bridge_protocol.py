import httpx
import pytest

from brain.main import app, get_brain
from brain.robot.mock_robot import MockRobotDriver


@pytest.mark.asyncio
async def test_android_bridge_protocol():
    """验证机器人端 APK 使用的全部 HTTP 接口契约（隔离实机连接）。"""
    b = get_brain()
    b.mode = "mock"
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(base_url="http://brain", transport=transport) as c:
        r = await c.post("/api/hello", json={"device_id": "d1", "model": "VB-W-100",
                                             "capabilities": ["camera", "mic", "speaker", "screen"]})
        assert r.status_code == 200 and r.json()["ok"]
        assert r.json()["config"]["sample_rate"] == 16000

        r = await c.post("/api/event", json={"device_id": "d1", "type": "button", "detail": "screen"})
        assert r.json()["state"] == "LISTENING"
        cmds = (await c.get("/api/commands?device_id=d1")).json()["commands"]
        assert any(x["type"] == "display" and x["state"] == "LISTENING" for x in cmds)

        r = await c.post("/api/action", json={"device_id": "d1", "action": "move", "dist": 999, "speed": 99})
        assert r.json()["ok"] and r.json()["params"]["dist"] == 60

        r = await c.post("/api/action", json={"device_id": "d1", "action": "stop"})
        assert r.json()["ok"]

        state = (await c.get("/api/state?device_id=d1")).json()
        assert state["state"] == "IDLE"
        assert state["safety"]["emergency_active"] is True

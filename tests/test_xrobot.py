import httpx
import pytest

from brain.robot.xrobot import XRobotDriver
from brain.robot.mock_robot import MockRobotDriver, create_mock_xrobot_app


@pytest.mark.asyncio
async def test_xrobot_http_contract():
    driver = MockRobotDriver()
    app = create_mock_xrobot_app(driver)
    transport = httpx.ASGITransport(app=app)
    client = XRobotDriver("127.0.0.1", 8899)
    client._client = httpx.AsyncClient(base_url="http://mock", transport=transport)

    ping = await client.ping()
    assert ping["ok"] and ping["ready"] is True
    assert "move" in await client.capabilities()
    assert (await client.move(30, 8)).ok
    assert (await client.turn(90, 60)).ok
    assert (await client.head(20)).ok
    assert (await client.detect("red")).ok
    assert (await client.goto("green")).ok
    assert (await client.stop()).ok
    actions = [h["action"] for h in driver.history]
    assert actions[:5] == ["move", "turn", "head", "detect", "goto"]
    assert driver.heading_deg == 90.0
    assert driver.head_deg == 20.0
    assert driver.x_cm == pytest.approx(30.0, abs=0.01)
    assert driver.y_cm == pytest.approx(0.0, abs=0.01)
    await client.close()

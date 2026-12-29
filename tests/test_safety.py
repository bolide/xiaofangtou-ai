import asyncio
import pytest

from brain.robot.mock_robot import MockRobotDriver
from brain.robot.safety import SafeRobot


@pytest.mark.asyncio
async def test_clamp_move_and_speed():
    safe = SafeRobot(MockRobotDriver(), {"max_move_cm": 60, "max_speed_cm_s": 12,
                                         "max_session_distance_cm": 100, "max_actions_per_utterance": 6,
                                         "stop_keywords": ["停", "stop"]})
    assert safe.clamp_move(30, 8) == (30.0, 8.0)
    assert safe.clamp_move(999, 50) == (60.0, 12.0)
    assert safe.clamp_move(-999, -50) == (-60.0, -12.0)
    res = await safe.move(999, 100)
    assert res.ok and res.params["dist"] == 60 and res.params["speed"] == 12


@pytest.mark.asyncio
async def test_backward_move_normalized():
    """XRobotHub 要求距离恒正、后退靠负速度；负距离输入必须被归一。"""
    safe = SafeRobot(MockRobotDriver(), {"max_move_cm": 60, "max_speed_cm_s": 12,
                                         "max_session_distance_cm": 300, "max_actions_per_utterance": 6,
                                         "stop_keywords": ["停"]})
    res = await safe.move(-20, 8)
    assert res.ok and res.params == {"dist": 20.0, "speed": -8.0}
    res2 = await safe.move(20, -8)
    assert res2.ok and res2.params == {"dist": 20.0, "speed": -8.0}


@pytest.mark.asyncio
async def test_session_budget():
    safe = SafeRobot(MockRobotDriver(), {"max_move_cm": 60, "max_speed_cm_s": 12,
                                         "max_session_distance_cm": 100, "max_actions_per_utterance": 10,
                                         "stop_keywords": ["停"]})
    await safe.move(60, 8)
    await safe.move(60, 8)
    res = await safe.move(60, 8)
    assert res.blocked and "预算" in res.msg
    assert safe.session_distance_cm == 100


@pytest.mark.asyncio
async def test_head_and_turn_limits():
    safe = SafeRobot(MockRobotDriver(), {"max_turn_deg": 180, "max_turn_speed_deg_s": 90,
                                         "head_min_deg": -25, "head_max_deg": 23,
                                         "max_actions_per_utterance": 10, "stop_keywords": ["停"]})
    assert (await safe.turn(720, 300)).params == {"angle": 180.0, "speed": 90.0}
    assert (await safe.head(100)).params["angle"] == 23.0
    assert (await safe.head(-100)).params["angle"] == -25.0
    assert (await safe.detect("yellow")).blocked


@pytest.mark.asyncio
async def test_emergency_stop_blocks_until_cooldown():
    driver = MockRobotDriver()
    safe = SafeRobot(driver, {"max_move_cm": 60, "max_speed_cm_s": 12,
                              "max_session_distance_cm": 300, "max_actions_per_utterance": 10,
                              "stop_keywords": ["停", "停下", "stop"]})
    assert safe.is_stop_keyword("请停下！")
    assert safe.is_stop_keyword("STOP")
    assert not safe.is_stop_keyword("向前走")
    assert (await safe.stop(cooldown_s=5)).ok
    res = await safe.move(10)
    assert res.blocked and "急停" in res.msg
    assert any(h["action"] == "stop" for h in driver.history)

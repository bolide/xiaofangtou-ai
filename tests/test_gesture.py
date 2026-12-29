"""拟人动作语音指令：无物理左右手时诚实说明，可动部件（头+左右轮）由 AI 语音驱动。"""
import asyncio

import pytest

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import (CAPABILITIES, TOOL_SCHEMAS, MockLLM, build_persona,
                                 parse_gesture, parse_rules)
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.state import GESTURES, RobotBrain


@pytest.fixture
def brain(tmp_path):
    cfg = Settings(raw={
        "robot": {"mode": "mock"},
        "providers": {"asr": {"type": "mock"}, "llm": {"type": "mock"},
                      "tts": {"type": "mock"}, "vlm": {"type": "mock"}},
        "navigation": {"step_s": 1.0, "speed_cm_s": 8, "check_before_segment": False},
        "triggers": {},
        "audio": {"echo_tail_s": 0.25, "require_wake_word": False,
                  "prefer_local": True, "remote_budget_s": 0.2},
        "safety": {"max_actions_per_utterance": 30, "head_min_deg": -25, "head_max_deg": 23},
    }, config_path=tmp_path / "config.yaml")
    b = RobotBrain(cfg)
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    b.asr = MockASR()
    b.llm = MockLLM()
    b.tts = MockTTS()
    b.media_dir = tmp_path / "media"
    b.media_dir.mkdir(exist_ok=True)
    return b


@pytest.mark.parametrize("text,name", [
    ("点点头", "nod"), ("摇摇头", "shake"), ("鞠个躬", "bow"),
    ("挥挥手", "greet"), ("打个招呼", "greet"),
    ("左右看看", "look_around"), ("东张西望", "look_around"),
    ("跳个舞", "dance"), ("转个圈", "spin"),
])
def test_parse_gesture_keywords(text, name):
    reply, tools = parse_rules(text)
    assert reply and len(tools) == 1
    assert tools[0]["name"] == "gesture" and tools[0]["arguments"]["name"] == name
    assert parse_gesture(text)[1]["arguments"]["name"] == name


@pytest.mark.parametrize("text", ["动动左手", "右手抬起来", "挥动你的手臂", "抬起小手"])
def test_no_physical_arms_is_honest(text):
    """明确要求动手臂时不伪造动作，也不下发任何工具调用。"""
    reply, tools = parse_rules(text)
    assert tools == []
    assert "没有" in reply and ("小手" in reply or "手臂" in reply or "手" in reply)


@pytest.mark.parametrize("text,expected", [
    ("看看前面有什么", "describe_scene"),
    ("左转90度", "turn"),
    ("往前走一步", "navigate"),
    ("抬头", "head"),
    ("停下来", "stop"),
])
def test_gesture_does_not_steal_existing_intents(text, expected):
    _, tools = parse_rules(text)
    assert [t["name"] for t in tools] == [expected]


def test_gesture_registered_in_capabilities_tools_and_persona():
    assert any(c["name"] == "gesture" for c in CAPABILITIES)
    schema = next(t for t in TOOL_SCHEMAS if t["function"]["name"] == "gesture")
    assert set(schema["function"]["parameters"]["properties"]["name"]["enum"]) == set(GESTURES)
    persona = build_persona()
    assert "gesture" in persona and "没有" in persona and "手臂" in persona


def test_gesture_sequences_only_use_available_hardware():
    """动作编排只使用头部舵机与轮子，角度/距离都在安全层限幅内。"""
    for name, seq in GESTURES.items():
        assert seq and len(seq) <= 8
        for action, params in seq:
            assert action in ("head", "turn", "move")
            if action == "head":
                assert -25 <= params[0] <= 23
            elif action == "turn":
                assert abs(params[0]) <= 180
            else:
                assert 0 < params[0] <= 60 and abs(params[1]) <= 12
    assert "arm" not in GESTURES and "hand" not in GESTURES


@pytest.mark.asyncio
async def test_voice_gesture_is_non_blocking_and_drives_hardware(brain):
    """语音『摇摇头』立即返回，动作在后台经安全层串行下发，不占用麦克风。"""
    sess = brain.get_session("d1")
    r = await brain.handle_text(sess, "摇摇头")
    assert r["ok"] and any(c["name"] == "gesture" for c in r["tools"])
    assert r["reply"]
    for _ in range(30):  # 后台动作序列跑完（每个动作间有 50ms 让出）
        if len(brain.safe.history) >= len(GESTURES["shake"]):
            break
        await asyncio.sleep(0.05)
    acts = [h["action"] for h in brain.safe.history]
    assert acts.count("turn") == len(GESTURES["shake"])
    assert all(h["ok"] for h in brain.safe.history)
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_new_instruction_and_emergency_stop_cancel_gesture(brain):
    sess = brain.get_session("d1")
    await brain.handle_text(sess, "跳个舞")
    assert "d1" in brain._gesture_tasks and not brain._gesture_tasks["d1"].done()
    await brain.emergency_stop(sess, "语音急停")
    await asyncio.sleep(0.15)
    assert brain._gesture_tasks.get("d1") is None or brain._gesture_tasks["d1"].done()
    await asyncio.sleep(0)

    await brain.handle_text(sess, "转个圈")
    spinning = brain._gesture_tasks["d1"]
    assert not spinning.done()
    await brain.handle_text(sess, "你好")  # 新一句话让旧动作让位（任务被 pop 并 cancel）
    await asyncio.sleep(0.15)
    assert "d1" not in brain._gesture_tasks
    assert spinning.cancelled() or spinning.done()


@pytest.mark.asyncio
async def test_manual_gesture_action(brain):
    r = await brain.manual_action("d1", "gesture", name="nod")
    assert r["ok"] and r["gesture"] == "nod" and r["steps"] == len(GESTURES["nod"])
    assert "无物理手臂" in r["hardware"]
    bad = await brain.manual_action("d1", "gesture", name="raise_arm")
    assert bad["ok"] is False and "nod" in bad["available"]
    await asyncio.sleep(0.35)
    await asyncio.sleep(0)

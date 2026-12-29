"""V2 新能力：双引擎并行、能力清单、主动触发、定时任务、心情表情。"""
import asyncio

import pytest

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import CAPABILITIES, MockLLM, parse_rules, parse_timer
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain


@pytest.fixture
def brain():
    b = RobotBrain(Settings.load())
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    b.tts = MockTTS()
    b.asr = MockASR()                 # 测试不加载 82MB 本地 ASR 模型
    b.llm = MockLLM()                 # 测试与真实远程大模型配置隔离
    b.scheduler.timers.clear()        # 忽略实机持久化下来的定时任务
    return b


def test_parse_timer_natural_language():
    sec, text = parse_timer("20分钟后告诉我饭煮好了")
    assert sec == 1200
    assert "饭煮好了" in text
    assert parse_timer("半小时后提醒我喝水")[0] == 1800
    assert parse_timer("30秒后提醒我")[0] == 30


def test_local_rules_timer_tool():
    reply, tools = parse_rules("20分钟后提醒我饭煮好了")
    assert any(t["name"] == "schedule_timer" for t in tools)
    assert "20" in reply


def test_capabilities_cover_all_actions():
    names = {c["name"] for c in CAPABILITIES}
    assert {"move", "turn", "head", "speak", "listen", "describe_scene",
            "capture_and_recognize", "set_mood", "schedule_timer",
            "proximity_trigger", "wake_word"} <= names


@pytest.mark.asyncio
async def test_timer_scheduled_and_fires(brain):
    sess = brain.get_session("d1")
    res = await brain.handle_text(sess, "20分钟后告诉我饭煮好了")
    assert res["ok"]
    timers = brain.scheduler.list()
    assert len(timers) == 1 and "饭煮好了" in timers[0]["text"]
    # 到期触发（直接调用回调）
    t = next(iter(brain.scheduler.timers.values()))
    await brain._on_timer_fire(t)
    assert any(c.type == "speak" for c in sess.commands)
    brain.scheduler.cancel(t.id)


@pytest.mark.asyncio
async def test_proximity_trigger_speaks(brain):
    sess = brain.get_session("d1")
    r = await brain.on_event("d1", "proximity", '{"label_zh":"杯子","area_ratio":0.3}')
    assert r["ok"]
    await asyncio.sleep(0.05)
    assert any("杯子" in (c.text or "") or c.type == "speak" for c in sess.commands)


@pytest.mark.asyncio
async def test_mood_command_pushed(brain):
    sess = brain.get_session("d1")
    await brain.handle_text(sess, "给我做个鬼脸")
    assert any(c.type == "mood" for c in sess.commands)
    assert sess.mood in ("silly", "happy", "excited")


@pytest.mark.asyncio
async def test_settings_hot_update(brain, tmp_path, monkeypatch):
    cfg = brain.cfg
    monkeypatch.setattr(cfg, "config_path", tmp_path / "config.yaml")
    (tmp_path / "config.yaml").write_text("server:\n  port: 8765\n", encoding="utf-8")
    res = brain.apply_settings({"remote_llm_enabled": True, "llm_api_base": "https://example.com/v1",
                                "llm_api_key": "sk-test", "llm_model": "gpt-x",
                                "trigger_timer": True, "wake_word": "小方头"})
    assert res["ok"]
    assert brain.llm.model == "gpt-x"
    assert brain.wake_word == "小方头"
    assert brain.capabilities()["engine"].startswith("本地小模型 + 远程大模型")


@pytest.mark.asyncio
async def test_dual_engine_parallel(brain):
    """远程不可用时应回退本地，且两路工具调用合并去重。"""
    sess = brain.get_session("d1")
    res = await brain.handle_text(sess, "向前走三十厘米")
    # 默认开启「语音优先本地大模型」：远程不可用时标签为 local-first，关闭时仍为 local
    assert res["ok"] and res["engine"] in ("local", "local-first")
    assert any(h["action"] == "move" for h in brain.driver.history)

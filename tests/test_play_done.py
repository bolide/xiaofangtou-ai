"""播放结束即交流：play_done 事件驱动、短回声尾巴、后台播报可打断、导航台词精简。"""
import asyncio
import json
import time

import pytest

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain


@pytest.fixture
def brain(tmp_path):
    cfg = Settings(raw={
        "robot": {"mode": "mock"},
        "providers": {"asr": {"type": "mock"}, "llm": {"type": "mock"},
                      "tts": {"type": "mock"}, "vlm": {"type": "mock"}},
        "navigation": {"step_s": 1.0, "speed_cm_s": 8, "check_before_segment": False},
        "triggers": {},
        "audio": {"echo_tail_s": 0.25, "require_wake_word": False},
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


@pytest.mark.asyncio
async def test_speak_command_carries_id_and_short_echo_tail(brain):
    sess = brain.get_session("d1")
    t0 = time.time()
    await brain.speak(sess, "好嘞，往后退一步")
    speaks = [c for c in sess.commands if c.type == "speak"]
    assert len(speaks) == 1
    assert speaks[0].speak_id and speaks[0].speak_id == sess.last_speak_id
    assert sess.state == "SPEAKING"
    # 不再是「估算时长 + 1s」的长尾，只剩很短的回声衰减兜底
    assert sess.mute_until - t0 < 1.5
    assert brain._echo_tail() == 0.25


@pytest.mark.asyncio
async def test_play_done_ends_speaking_immediately(brain):
    """设备端播完上报后，即使 PC 侧估算的屏蔽时间还很长也要立刻回到交流态。"""
    sess = brain.get_session("d1")
    await brain.speak(sess, "好，我往后退一步～")
    sid = sess.last_speak_id
    sess.mute_until = time.time() + 10  # 模拟估算偏长
    r = await brain.on_event("d1", "play_done",
                             json.dumps({"speak_id": sid, "duration_ms": 1800}))
    assert r["state"] == "IDLE" and sess.state == "IDLE"
    assert sess.mute_until - time.time() <= 0.3
    assert sess.vad.enabled is True
    assert brain.audio_stats["play_done_count"] == 1
    assert any(c.type == "display" and c.state == "IDLE" for c in sess.commands)


@pytest.mark.asyncio
async def test_stale_play_done_does_not_interrupt_new_turn(brain):
    sess = brain.get_session("d1")
    await brain.speak(sess, "第一句")
    old = sess.last_speak_id
    await brain.speak(sess, "第二句")
    new = sess.last_speak_id
    assert old != new
    sess.mute_until = time.time() + 5
    await brain.on_event("d1", "play_done", json.dumps({"speak_id": old}))
    assert brain.audio_stats["play_done_count"] == 0
    assert sess.mute_until - time.time() > 4
    assert sess.state == "SPEAKING"
    await brain.on_event("d1", "play_done", json.dumps({"speak_id": new}))
    assert sess.state == "IDLE" and brain.audio_stats["play_done_count"] == 1


@pytest.mark.asyncio
async def test_audio_fallback_clears_stuck_speaking(brain):
    """play_done 丢失（旧 APK / 网络抖动）时，估算时间一到也要自己恢复交流态。"""
    sess = brain.get_session("d1")
    sess.state = "SPEAKING"
    sess.mute_until = 0.0
    await brain.on_audio("d1", b"\x00" * 6400)
    assert sess.state == "IDLE"


@pytest.mark.asyncio
async def test_navigate_note_not_duplicated_in_reply(brain, monkeypatch):
    """已有台词时不再叠加「往后走了N步」，动作完成后播报尽快收尾。"""
    sess = brain.get_session("d1")

    async def fake_local(ctx, have_frame=False):
        return {"reply": "好嘞，往后退一步～",
                "tool_calls": [{"name": "navigate",
                                "arguments": {"direction": "back", "steps": 1}}]}

    async def fake_travel(sess, **kw):
        return {"ok": True, "direction": "back", "direction_zh": "往后",
                "moved_cm": 8.0, "moved_steps": 1, "segments": 1,
                "avoid_tries": 0, "stopped_by_obstacle": False, "notes": []}

    monkeypatch.setattr(brain.local_llm, "chat", fake_local)
    monkeypatch.setattr(brain.navigator, "travel", fake_travel)
    r = await brain.handle_text(sess, "往后退一步")
    assert "好嘞" in r["reply"]
    assert "往后走了1步" not in r["reply"]
    assert any(e["text"] == "导航结果" for e in sess.transcript)  # 诊断记录仍保留


@pytest.mark.asyncio
async def test_speak_async_drops_stale_line_when_user_interrupts(brain, monkeypatch):
    """在线 TTS 慢时不能占用麦克风；用户开口后过期台词要作废。"""
    gate = asyncio.Event()

    async def slow(text):
        await gate.wait()
        return b"RIFF" + b"\x00" * 100

    monkeypatch.setattr(brain.tts, "synthesize", slow)
    sess = brain.get_session("d1")
    brain.speak_async(sess, "旧台词")
    await asyncio.sleep(0)
    assert sess.state == "IDLE"                       # 合成期间保持交流态
    assert not [c for c in sess.commands if c.type == "speak"]
    sess.turn_id += 1                                  # 模拟用户开始说话
    gate.set()
    await asyncio.sleep(0.05)
    assert not [c for c in sess.commands if c.type == "speak"]


@pytest.mark.asyncio
async def test_speak_async_delivers_when_no_new_turn(brain, monkeypatch):
    gate = asyncio.Event()

    async def slow(text):
        await gate.wait()
        return b"RIFF" + b"\x00" * 100

    monkeypatch.setattr(brain.tts, "synthesize", slow)
    sess = brain.get_session("d1")
    brain.speak_async(sess, "新台词")
    await asyncio.sleep(0)
    gate.set()
    await asyncio.sleep(0.05)
    assert any(c.type == "speak" and c.speak_id for c in sess.commands)
    assert sess.state == "SPEAKING"


@pytest.mark.asyncio
async def test_handle_text_returns_idle_without_waiting_tts(brain, monkeypatch):
    gate = asyncio.Event()

    async def slow(text):
        await gate.wait()
        return b"RIFF" + b"\x00" * 100

    async def fake_local(ctx, have_frame=False):
        return {"reply": "好呀～", "tool_calls": []}

    monkeypatch.setattr(brain.tts, "synthesize", slow)
    monkeypatch.setattr(brain.local_llm, "chat", fake_local)
    sess = brain.get_session("d1")
    r = await brain.handle_text(sess, "你好")
    assert r["state"] == "IDLE" and sess.state == "IDLE"
    gate.set()


@pytest.mark.asyncio
async def test_edge_tts_cache_hit():
    from brain.providers.tts import EdgeTTS
    t = EdgeTTS({})
    t._cache["好嘞"] = b"cached"
    assert await t.synthesize("好嘞") == b"cached"   # 命中缓存，不再联网


def test_echo_tail_hot_update(brain):
    assert brain._echo_tail() == 0.25
    brain.apply_settings({"echo_tail_s": 0.5})
    assert brain._echo_tail() == 0.5
    assert brain.audio_stats["echo_tail_s"] == 0.5
    brain.apply_settings({"echo_tail_s": 99})
    assert brain._echo_tail() == 2.0

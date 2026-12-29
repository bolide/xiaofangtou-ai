"""离线开机自愈与无外网本地应答回归（第 33 章）。

覆盖：
- EdgeTTS 断网限时 + 离线冷却，不再长时间挂住对话
- 大脑 offline_mode 暴露到 /health 与 /api/settings
- 离线时跳过远程大模型任务，本地引擎直接应答
- brain_guard 端口映射自愈（纯函数级，不接触真实 adb）
"""
from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path

import httpx
import pytest
import sys

from brain.config import Settings
from brain.main import app, get_brain
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM, OpenAILLM
from brain.providers.tts import EdgeTTS, MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain

ROOT = Path(__file__).resolve().parent.parent


class CountingRemoteLLM(OpenAILLM):
    def __init__(self):
        super().__init__({"api_key": "x", "model": "count-remote",
                          "api_base": "http://example.invalid"}, "test persona")
        self.invoked = 0

    async def chat(self, ctx, have_frame=False):
        self.invoked += 1
        await asyncio.sleep(0.5)
        return {"reply": "云端回复", "tool_calls": []}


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


def load_guard():
    path = ROOT / "deploy" / "brain_guard.py"
    spec = importlib.util.spec_from_file_location("brain_guard", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["brain_guard"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio
async def test_edge_tts_offline_fast_fallback(monkeypatch):
    """断网时 2 次限时合成失败即回落离线提示音，并进入冷却不再重试联网。"""
    import edge_tts

    calls = []

    class BrokenCommunicate:
        def __init__(self, text, voice):
            calls.append(text)

        async def save(self, path):
            raise OSError("network unreachable")

    monkeypatch.setattr(edge_tts, "Communicate", BrokenCommunicate)
    tts = EdgeTTS({})
    t0 = time.time()
    wav = await tts.synthesize("你好呀")
    assert time.time() - t0 < 3.0, "离线合成不应长时间阻塞"
    assert wav[:4] == b"RIFF" and len(wav) > 44
    assert tts.offline is True and len(calls) == 2
    wav2 = await tts.synthesize("再说一句")
    assert wav2[:4] == b"RIFF" and len(calls) == 2, "冷却期内不应再次触网"


@pytest.mark.asyncio
async def test_offline_mode_exposed_by_health_and_settings(brain, monkeypatch):
    tts = EdgeTTS({})
    tts.offline = True
    brain.tts = tts
    assert brain.offline_mode() is True
    assert brain.capabilities()["offline_mode"] is True
    monkeypatch.setattr("brain.main.get_brain", lambda: brain)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(base_url="http://brain", transport=transport) as c:
        h = (await c.get("/health")).json()
        s = (await c.get("/api/settings")).json()
    assert h["offline_mode"] is True and s["offline_mode"] is True


@pytest.mark.asyncio
async def test_offline_skips_remote_llm(brain):
    """远程大模型自身进入离线冷却时不创建远程任务，本地引擎直接应答。"""
    brain._mark_llm_offline()
    remote = CountingRemoteLLM()
    brain.llm = remote
    sess = brain.get_session("d1")
    r = await brain.handle_text(sess, "你好，小方头")
    assert r["ok"] and r["reply"]
    assert remote.invoked == 0
    assert r["engine"] == "local-first"


@pytest.mark.asyncio
async def test_tts_offline_does_not_block_open_qa(brain):
    """第 35 章：在线 TTS 离线不得误屏蔽云端问答，且播报改用设备端 Piper 朗读文本。"""
    tts = EdgeTTS({})
    tts.offline = True
    async def fake_synth(_text):
        return b"RIFF" + b"\x00" * 100
    tts.synthesize = fake_synth
    brain.tts = tts
    brain.audio_cfg["remote_budget_s"] = 2.0
    remote = CountingRemoteLLM()
    brain.llm = remote
    sess = brain.get_session("d1")
    r = await brain.handle_text(sess, "西瓜的英语怎么说")
    assert r["ok"] and r["reply"] == "云端回复"
    assert remote.invoked == 1
    await asyncio.sleep(0.05)
    speak = [c for c in sess.commands if getattr(c, "type", "") == "speak" and c.text == "云端回复"]
    assert speak and getattr(speak[-1], "local_tts", False) is True


@pytest.mark.asyncio
async def test_local_intent_still_fast_with_remote_available(brain):
    """第 35 章：本地确定性命中动作时只留极短云端合并窗口，不拖慢移动。"""
    remote = CountingRemoteLLM()
    brain.llm = remote
    sess = brain.get_session("d2")
    t0 = time.time()
    r = await brain.handle_text(sess, "向前走一步")
    assert r["ok"] and r["reply"]
    assert time.time() - t0 < 0.35
    assert any(c.get("name") == "navigate" for c in r["tools"])


def test_sanitize_keeps_mixed_chinese_english_answer():
    """第 35 章：英语读音/翻译类正常中英混排不得被当成代码丢弃。"""
    from brain.state import sanitize_reply
    assert sanitize_reply("西瓜的英语是 watermelon，念“沃特梅隆”～")
    assert "沃特梅隆" in sanitize_reply("西瓜英语是 watermelon（沃特梅隆）哦～")
    assert sanitize_reply("Java 里 IllegalArgumentException 是参数错误") == ""


def test_guard_rebuilds_missing_mappings(monkeypatch):
    """设备上线但 reverse/forward 丢失时，守护会串行重建两条映射。"""
    guard = load_guard()
    issued: list[tuple[str, ...]] = []
    listed = {"n": 0}

    class R:
        def __init__(self, stdout=""):
            self.stdout = stdout
            self.stderr = ""
            self.returncode = 0

    def fake_adb(_exe, *args):
        issued.append(args)
        if args and args[0] == "reverse" and args[1] == "--list":
            listed["n"] += 1
            return R("tcp:8765 tcp:8765" if listed["n"] > 1 else "")
        if args and args[0] == "forward" and args[1] == "--list":
            seen = any(a == ("forward", "tcp:8899", "tcp:8899") for a in issued)
            return R("A10053 tcp:8899 tcp:8899" if seen else "")
        return R("")

    monkeypatch.setattr(guard, "adb", fake_adb)
    ok = guard.ensure_mappings("fake-adb")
    assert ("reverse", "tcp:8765", "tcp:8765") in issued
    assert ("forward", "tcp:8899", "tcp:8899") in issued
    assert ok is True


def test_guard_detects_device_online(monkeypatch):
    guard = load_guard()

    class R:
        stdout = "List of devices attached\nA10053\tdevice product:x\n"

    monkeypatch.setattr(guard, "adb", lambda *_a, **_k: R())
    assert guard.device_online("fake-adb") is True

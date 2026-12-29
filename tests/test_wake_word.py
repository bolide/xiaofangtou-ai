"""唤醒词链路：同音容错、聆听窗口、设备反馈、门控模式。"""
import time

import pytest

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain, match_wake_word


class FixedASR:
    def __init__(self, text: str):
        self.text = text

    async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
        return self.text


@pytest.fixture
def brain(tmp_path):
    b = RobotBrain(Settings.load())
    b.media_dir = tmp_path / "media"       # 隔离唤醒语缓存文件
    b.media_dir.mkdir(exist_ok=True)
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    b.tts = MockTTS()
    b.asr = MockASR()                 # 默认不加载 82MB 本地 ASR 模型
    b.llm = MockLLM()
    b.scheduler.timers.clear()
    return b


def test_match_wake_word_aliases_and_strip():
    words = ["小方头", "你好小方", "嘿小方", "xiaofangtou"]
    assert match_wake_word("小方头", words, "小方头")[0]
    assert match_wake_word("小芳头", words, "小方头")[0]      # 同音误识别
    assert match_wake_word("小 方 头，前进", words, "小方头")[1] == "前进"
    assert match_wake_word("嗯，小房头，后退二十厘米", words, "小方头")[1] == "后退二十厘米"
    assert match_wake_word("XiaoFangTou", words, "小方头")[0]
    hit, rest = match_wake_word("小方头，往前走一点", words, "小方头")
    assert hit and rest == "往前走一点"
    assert not match_wake_word("向前走三十厘米", words, "小方头")[0]
    # ASR 插入/替换一个字（实测「小方头」被听成「小方心头」）
    hit, rest = match_wake_word("小方心头", words, "小方头")
    assert hit and rest == ""
    hit, rest = match_wake_word("小方心头，后退", words, "小方头")
    assert hit and rest == "后退"


def test_custom_wake_word_no_alias_false_positive():
    hit, rest = match_wake_word("小方头前进", [], "小机器人")
    assert not hit and rest == "小方头前进"
    assert match_wake_word("小机器人后退", [], "小机器人")[1] == "后退"


@pytest.mark.asyncio
async def test_wake_word_greets_and_pushes_device_commands(brain):
    sess = brain.get_session("d1")
    brain.asr = FixedASR("小方头")
    await brain._process_utterance(sess, b"pcm")
    types = [c.type for c in sess.commands]
    assert "display" in types and "speak" in types
    assert any("我在呢" in (c.text or "") for c in sess.commands)
    assert sess.wake_until > time.time()
    assert brain.audio_stats["wake_count"] == 1
    assert sess.last_asr == "小方头"          # 单独唤醒词不进入对话引擎
    assert not sess.history


@pytest.mark.asyncio
async def test_wake_word_with_command_executes_action(brain):
    sess = brain.get_session("d1")
    brain.asr = FixedASR("小方头，后退")
    await brain._process_utterance(sess, b"pcm")
    assert any(c.type == "display" and c.state == "LISTENING" for c in sess.commands)
    assert not any("我在呢" in (c.text or "") for c in sess.commands)  # 有指令时不啰嗦
    assert any(h["action"] == "move" and h["params"]["speed"] < 0 for h in brain.driver.history)
    assert sess.last_asr == "后退"


@pytest.mark.asyncio
async def test_require_wake_word_gate(brain, tmp_path, monkeypatch):
    monkeypatch.setattr(brain.cfg, "config_path", tmp_path / "config.yaml")
    (tmp_path / "config.yaml").write_text("server:\n  port: 8765\n", encoding="utf-8")
    brain.apply_settings({"require_wake_word": True, "wake_word": "小方头"})
    assert brain.audio_cfg["require_wake_word"] is True

    sess = brain.get_session("d1")
    brain.asr = FixedASR("后退")
    await brain._process_utterance(sess, b"pcm")
    assert not any(h["action"] == "move" for h in brain.driver.history)
    assert any(t["role"] == "system" and "未检测到唤醒词" in t["text"] for t in sess.transcript)

    brain.asr = FixedASR("小方头")
    await brain._process_utterance(sess, b"pcm")
    assert brain.audio_stats["wake_count"] == 1

    brain.asr = FixedASR("后退")            # 聆听窗口内无需重复喊词
    await brain._process_utterance(sess, b"pcm")
    assert any(h["action"] == "move" for h in brain.driver.history)


@pytest.mark.asyncio
async def test_partial_settings_keeps_remote_llm(brain, tmp_path, monkeypatch):
    """只调唤醒词/门控时，不能把已配置的远程大模型降级成 MockLLM。"""
    from brain.providers.llm import OpenAILLM
    monkeypatch.setattr(brain.cfg, "config_path", tmp_path / "config.yaml")
    (tmp_path / "config.yaml").write_text("server:\n  port: 8765\n", encoding="utf-8")
    brain.llm = OpenAILLM({"type": "openai", "api_base": "https://api.deepseek.com",
                           "api_key": "sk-test", "model": "deepseek-flash"}, brain.persona)
    brain.apply_settings({"require_wake_word": False, "wake_word": "小方头"})
    assert isinstance(brain.llm, OpenAILLM)
    assert brain.llm.api_key == "sk-test"
    assert brain.audio_cfg["require_wake_word"] is False


@pytest.mark.asyncio
async def test_wake_event_gives_feedback(brain):
    sess = brain.get_session("d1")
    r = await brain.on_event("d1", "wake_word", "小方头")
    assert r["ok"] and r["state"] != "ERROR"
    assert any(c.type == "speak" and "我在呢" in (c.text or "") for c in sess.commands)
    assert sess.wake_until > time.time()

import asyncio
import numpy as np
import cv2
import pytest

from brain.config import Settings
from brain.state import RobotBrain
from brain.providers.asr import MockASR
from brain.providers.audio_util import pcm16_to_wav, wav_to_pcm16
from brain.providers.llm import MockLLM
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver


def make_frame_with_red_object() -> bytes:
    img = np.zeros((240, 320, 3), dtype=np.uint8)
    img[:] = (230, 230, 230)
    img[60:180, 190:280] = (0, 0, 220)  # BGR 红色方块在右侧
    ok, buf = cv2.imencode(".jpg", img)
    return buf.tobytes()


@pytest.fixture
def brain():
    cfg = Settings.load()
    b = RobotBrain(cfg)
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    b.tts = MockTTS()  # 测试不依赖外部 TTS 服务
    b.asr = MockASR()  # 测试不加载 82MB 本地 ASR 模型
    b.llm = MockLLM()  # 测试与真实远程大模型配置隔离
    b.scheduler.timers.clear()
    return b


@pytest.mark.asyncio
@pytest.mark.parametrize("text,expected", [
    ("向前走三十厘米", ("move", {"dist": 30.0})),
    ("向后退二十厘米", ("move", {"dist": 20.0, "speed": -8})),  # 距离恒正、后退靠负速度
    ("左转90度", ("turn", {"angle": 90.0})),
    ("右转45度", ("turn", {"angle": -45.0})),
    ("抬头", ("head", {"angle": 15.0})),
    ("向前走999厘米", ("move", {"dist": 60.0})),  # 安全上限
])
async def test_voice_command_to_action(brain, text, expected):
    sess = brain.get_session("test-dev")
    res = await brain.handle_text(sess, text)
    assert res["ok"]
    hits = [h for h in brain.driver.history if h["action"] == expected[0]]
    assert hits, f"未触发动作 {expected[0]}, history={brain.driver.history}"
    for k, v in expected[1].items():
        assert hits[-1]["params"][k] == v


@pytest.mark.asyncio
async def test_stop_keyword_and_vision(brain):
    sess = brain.get_session("test-dev")
    await brain.on_frame("test-dev", make_frame_with_red_object())
    res = await brain.handle_text(sess, "看看前面有什么")
    assert "红色" in res["reply"] and "右" in res["reply"]
    assert await brain.describe_scene(sess) != ""
    res2 = await brain.handle_text(sess, "停下来")
    assert any(h["action"] == "stop" for h in brain.driver.history)


@pytest.mark.asyncio
async def test_audio_vad_to_tts_command(brain):
    # 先点屏幕说话键（8 秒内免唤醒词），再发送语音块，触发 VAD -> ASR -> LLM -> TTS
    await brain.on_event("test-dev", "button", "screen")
    tone = (np.sin(np.linspace(0, 400, int(16000 * 0.2))) * 12000).astype("<i2").tobytes()
    for _ in range(4):
        await brain.on_audio("test-dev", tone)
    # 静音块触发 utterance 结束
    for _ in range(4):
        await brain.on_audio("test-dev", b"\x00" * (int(16000 * 0.2) * 2))
    await asyncio.sleep(0.3)
    sess = brain.get_session("test-dev")
    cmds = (await brain.poll_commands("test-dev"))["commands"]
    assert any(c["type"] == "speak" for c in cmds)
    speak = [c for c in cmds if c["type"] == "speak"][-1]
    assert (brain.media_dir / speak["audio_url"].split("/")[-1]).exists()
    wav = (brain.media_dir / speak["audio_url"].split("/")[-1]).read_bytes()
    pcm, rate, ch = wav_to_pcm16(wav)
    assert rate == 16000 and ch == 1 and len(pcm) > 100

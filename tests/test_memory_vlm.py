"""第 32 章：长期记忆/用户画像 + 云端开放词表识别与别名回填。"""
import cv2
import numpy as np
import pytest

from brain.config import Settings
from brain.memory import MemoryStore
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM
from brain.providers.tts import MockTTS
from brain.providers.vlm import MockVLM, OpenAIVLM, OPEN_VOCAB_PROMPT, SCENE_PROMPT
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain


def tiny_frame():
    ok, buf = cv2.imencode(".jpg", np.full((64, 64, 3), 180, dtype=np.uint8))
    assert ok
    return buf.tobytes()


@pytest.fixture
def brain(tmp_path):
    cfg = Settings(raw={"robot": {"mode": "mock"},
                        "memory": {"db_path": str(tmp_path / "mem.db")},
                        "providers": {"asr": {"type": "mock"}, "llm": {"type": "mock"},
                                     "tts": {"type": "mock"}, "vlm": {"type": "mock"}},
                        "navigation": {"focus_min_sharpness": 1.0},
                        "triggers": {}, "audio": {}}, config_path=tmp_path / "config.yaml")
    b = RobotBrain(cfg)
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    b.asr = MockASR()
    b.llm = MockLLM()
    b.tts = MockTTS()
    b.media_dir = tmp_path / "media"
    b.media_dir.mkdir(exist_ok=True)
    b.vlm = OpenAIVLM({"api_base": "https://api.deepseek.com", "api_key": "test",
                       "model": "deepseek-flash"})
    sess = b.get_session("xiaofangtou-01")
    sess.latest_frame = tiny_frame()
    sess.frame_metrics = {"ok": True, "sharpness_norm": 4.26, "front_edge_ratio": 0.09}
    return b


# ── 长期记忆 ────────────────────────────────────────────────────
def test_store_turns_and_context(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    for i in range(4):
        m.record_turn("d1", "user", f"问题{i}")
        m.record_turn("d1", "assistant", f"回答{i}")
    assert len(m.recent_turns("d1", 3)) == 3
    assert m.recent_turns("d1", 3)[-1]["content"] == "回答3"
    assert m.stats("d1")["turns"] == 8
    assert m.context("d1") == ""          # 没有画像/摘要时不注入空上下文

    m.save_fact("d1", "user_name", "小明", "用户称呼")
    m.save_fact("d1", "likes", "恐龙", "喜好")
    text = m.context("d1")
    assert "长期记忆" in text and "小明" in text and "恐龙" in text
    assert len(text) <= 460


def test_extract_facts_and_single_value_override(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    assert ("user_name", "小明", "用户称呼") in m.extract_facts("我叫小明，你好呀")
    assert ("likes", "魔方", "喜好") in m.extract_facts("我最喜欢魔方")
    assert m.extract_facts("我是想问个问题") == []   # 不做猜测式画像
    m.save_fact("d1", "last_object", "杯子", "最近看到的物体")
    m.save_fact("d1", "last_object", "魔方", "最近看到的物体")
    vals = [f["value"] for f in m.facts("d1") if f["key"] == "last_object"]
    assert vals == ["魔方"]
    assert m.forget("d1", "last_object") == 1
    m.reset("d1")
    assert m.stats("d1")["facts"] == 0


def test_summarize_every_20_turns(tmp_path):
    m = MemoryStore(tmp_path / "m.db")
    for i in range(40):
        m.record_turn("d1", "user", f"聊点什么{i}")
    assert m.stats("d1")["summaries"] >= 1
    assert "之前聊过" in m.context("d1")


@pytest.mark.asyncio
async def test_history_restores_after_brain_restart(tmp_path):
    """模拟 PC 大脑重启：新 RobotBrain + 设备重新 hello，对话史应回来。"""
    cfg = Settings(raw={"robot": {"mode": "mock"},
                        "memory": {"db_path": str(tmp_path / "mem.db")},
                        "providers": {}, "triggers": {}, "audio": {}},
                   config_path=tmp_path / "config.yaml")
    b1 = RobotBrain(cfg)
    s1 = b1.get_session("d1")
    b1._remember_turn(s1, "user", "我叫小明")
    b1._remember_turn(s1, "assistant", "记住啦")
    assert b1.memory.facts("d1")[0]["value"] == "小明"

    b2 = RobotBrain(cfg)                      # 新的大脑实例（等价于重启进程）
    s2 = b2.get_session("d1")
    assert s2.history == []
    n = b2.restore_memory(s2)
    assert n == 2 and s2.history[0]["content"] == "我叫小明"
    assert "小明" in b2.memory.context("d1")


# ── 云端开放词表识别 ────────────────────────────────────────────
@pytest.mark.asyncio
async def test_open_vocab_two_lines_enrich_reply_and_memory(brain, monkeypatch):
    prompts = []

    async def fake_describe(frame, question=""):
        prompts.append(question)
        return {"ok": True, "description": "三阶魔方\n它是蓝红白配色的立方体，每面有九个小方块。"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)
    events = []

    async def fake_broadcast(ev):
        events.append(ev)
    monkeypatch.setattr(brain, "broadcast", fake_broadcast)

    r = await brain.on_vision_result({"ok": True, "label": "airplane", "label_zh": "飞机",
                                      "score": 0.42, "votes": 3})
    assert "三阶魔方" in r["reply"] and "蓝红白配色" in r["reply"]
    assert "飞机" not in r["reply"]
    assert OPEN_VOCAB_PROMPT in prompts
    vis = [e for e in events if e.get("type") == "vision"]
    assert vis[-1]["cloud_object"] == "三阶魔方" and vis[-1]["cloud_detail"]
    assert [f["value"] for f in brain.memory.facts(brain.get_session("xiaofangtou-01").device_id)
            if f["key"] == "last_object"] == ["三阶魔方（它是蓝红白配色的立方体，每面有九个小方块）"]
    assert "三阶魔方" in brain.memory.context("xiaofangtou-01")
    assert brain.memory.vision_history("xiaofangtou-01")[0]["label"] == "airplane"


@pytest.mark.asyncio
async def test_offline_alias_corrects_confident_misread(brain, monkeypatch):
    """云端曾两次把端侧的『飞机』纠正成魔方，离线时用别名兜底。"""
    async def fake_describe(frame, question=""):
        return {"ok": True, "description": "魔方\n它是蓝红白配色的立方体。"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)
    for _ in range(2):
        await brain.on_vision_result({"ok": True, "label": "飞机", "label_zh": "飞机",
                                      "score": 0.7, "votes": 3})
    assert brain.memory.alias_for("xiaofangtou-01", "飞机") == "魔方"

    brain.vlm = MockVLM({})                 # 模拟断网/云端不可用
    r = await brain.on_vision_result({"ok": True, "label": "飞机", "label_zh": "飞机",
                                      "score": 0.7, "votes": 3})
    assert "魔方" in r["reply"] and "飞机" not in r["reply"]


@pytest.mark.asyncio
async def test_scene_description_uses_richer_prompt(brain, monkeypatch):
    seen = []

    async def fake_describe(frame, question=""):
        seen.append(question)
        return {"ok": True, "description": "左侧有一个红色杯子"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)
    desc = await brain.describe_scene(brain.get_session("xiaofangtou-01"))
    assert desc == "左侧有一个红色杯子" and seen[0] == SCENE_PROMPT


def test_open_vocab_prompt_shape():
    assert "第一行" in OPEN_VOCAB_PROMPT and "第二行" in OPEN_VOCAB_PROMPT
    assert "颜色" in SCENE_PROMPT


# ── 本地规则引擎也能用记忆（断网/本地优先同样聪明） ──────────────
def test_parse_memory_context_and_answer():
    from brain.providers.llm import memory_answer, parse_memory_context
    ctx = [{"role": "system", "content": "【长期记忆（跨重启保留）】\n"
            "- 用户称呼：小明\n- 喜好：魔方\n- 最近看到的物体：三阶魔方（蓝红白配色）"}]
    mem = parse_memory_context(ctx)
    assert mem["用户称呼"] == "小明" and mem["喜好"] == "魔方"
    assert "小明" in memory_answer("你还记得我叫什么吗？", mem)
    assert "魔方" in memory_answer("我喜欢什么来着？", mem)
    assert "三阶魔方" in memory_answer("刚才看到的是什么？", mem)
    assert memory_answer("往前走一步", mem) == ""
    assert parse_memory_context([]) == {}


@pytest.mark.asyncio
async def test_offline_handle_text_recalls_name(brain):
    """prefer_local=true 时台词来自本地引擎，仍应凭长期记忆答出称呼。"""
    sess = brain.get_session("xiaofangtou-01")
    brain._remember_turn(sess, "user", "我叫小明")
    r = await brain.handle_text(sess, "你还记得我叫什么吗？")
    assert "小明" in r["reply"]
    assert brain.memory.stats("xiaofangtou-01")["turns"] >= 3


def test_questions_never_pollute_memory():
    """疑问句不得被抽成事实（第 32 章实机发现的记忆污染修复）。"""
    m = MemoryStore
    for q in ("我喜欢什么来着？", "你还记得我叫什么吗？", "我最爱啥呢", "记住明天的会吗"):
        assert m.extract_facts(q) == []
    assert ("user_name", "小明", "用户称呼") in m.extract_facts("我叫小明")
    assert ("likes", "魔方", "喜好") in m.extract_facts("我最喜欢魔方")

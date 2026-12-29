"""云端多模态兜底：端侧 COCO 小模型认不出的物体（魔方）交给视觉大模型。"""
import cv2
import numpy as np
import pytest

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM
from brain.providers.tts import MockTTS
from brain.providers.vlm import OpenAIVLM
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain


def tiny_frame():
    ok, buf = cv2.imencode(".jpg", np.full((64, 64, 3), 180, dtype=np.uint8))
    assert ok
    return buf.tobytes()


@pytest.fixture
def brain(tmp_path):
    cfg = Settings(raw={"robot": {"mode": "mock"},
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


@pytest.mark.asyncio
async def test_low_confidence_falls_back_to_cloud(brain, monkeypatch):
    async def fake_describe(frame, question=""):
        return {"ok": True, "description": "魔方"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)
    events = []
    async def fake_broadcast(ev):
        events.append(ev)
    monkeypatch.setattr(brain, "broadcast", fake_broadcast)

    r = await brain.on_vision_result({"ok": True, "label": "飞机", "label_zh": "飞机",
                                      "score": 0.31, "votes": 2})
    assert r["ok"] and "魔方" in r["reply"]
    assert "飞机" not in r["reply"]
    assert brain.get_session("xiaofangtou-01").last_scene == "我看到你手里拿的是魔方。"
    vis = [e for e in events if e.get("type") == "vision"]
    assert vis and vis[-1]["source"] == "cloud-vlm" and vis[-1]["on_device"] is False


@pytest.mark.asyncio
async def test_high_confidence_wrong_label_is_corrected_by_cloud(brain, monkeypatch):
    """端侧曾把魔方「自信地」认成椅子(score>0.35)，云端优先必须纠正它。"""
    async def fake_describe(frame, question=""):
        return {"ok": True, "description": "魔方"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)

    r = await brain.on_vision_result({"ok": True, "label": "chair", "label_zh": "椅子",
                                      "score": 0.61, "votes": 3})
    assert "魔方" in r["reply"] and "椅子" not in r["reply"]


@pytest.mark.asyncio
async def test_offline_mode_keeps_on_device_result(brain, monkeypatch):
    from brain.providers.vlm import MockVLM
    brain.vlm = MockVLM({})
    r = await brain.on_vision_result({"ok": True, "label": "cell phone", "label_zh": "手机",
                                      "score": 0.62, "votes": 3})
    assert "手机" in r["reply"]                     # 无云端时端侧仍是离线兜底


@pytest.mark.asyncio
async def test_cloud_failure_keeps_original_fallback(brain, monkeypatch):
    async def fake_describe(frame, question=""):
        return {"ok": False, "description": "云端视觉暂不可用"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)

    r = await brain.on_vision_result({"ok": True, "label": "飞机", "label_zh": "飞机",
                                      "score": 0.31})
    assert "可能是飞机" in r["reply"]


@pytest.mark.asyncio
async def test_describe_scene_tool_does_not_duplicate_reply(brain, monkeypatch):
    async def fake_describe(frame, question=""):
        return {"ok": True, "description": "下方中央是一个红蓝配色的魔方"}
    monkeypatch.setattr(brain.vlm, "describe", fake_describe)
    sess = brain.get_session("xiaofangtou-01")
    note = await brain.execute_tool(sess, "describe_scene", {})
    assert note == ""                       # 由 handle_text 的 last_scene 统一拼一次
    assert sess.last_scene == "下方中央是一个红蓝配色的魔方"


def test_short_object_cleanup():
    f = RobotBrain._short_object
    assert f("魔方。") == "魔方"
    assert f("这是一个魔方") == "魔方"
    assert f("  手里拿的是魔方  ") == "魔方"
    assert f("看不清") == "看不清"      # 由 _cloud_identify 判为无效


@pytest.mark.asyncio
async def test_openai_vlm_disables_thinking(monkeypatch):
    """DeepSeek 视觉模型默认思考模式下 content 为空，必须显式关 thinking。"""
    sent = {}
    class FakeResp:
        def raise_for_status(self):
            pass
        def json(self):
            return {"choices": [{"message": {"content": "魔方"}}]}
    class FakeClient:
        def __init__(self, *a, **kw):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, headers=None, json=None):
            sent.update(json or {})
            return FakeResp()
    monkeypatch.setattr("brain.providers.vlm.httpx.AsyncClient", FakeClient)
    v = OpenAIVLM({"api_base": "https://api.deepseek.com", "api_key": "k", "model": "deepseek-flash"})
    r = await v.describe(tiny_frame(), "这是什么")
    assert r["ok"] and r["description"] == "魔方"
    assert sent["thinking"] == {"type": "disabled"}
    assert sent["messages"][0]["content"][1]["type"] == "image_url"

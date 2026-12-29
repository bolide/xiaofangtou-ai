"""断数据线/离线时语音优先本地大模型：本地结果不被云端阻塞，地址多候选自动切换。"""
import asyncio
import time

import pytest
import yaml

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM, OpenAILLM
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.robot.xrobot import XRobotDriver, build_driver
from brain.state import RobotBrain


class SlowRemoteLLM(OpenAILLM):
    """模拟云端大模型慢/不可达（超过预算），继承 OpenAILLM 以走真实远程分支。"""

    def __init__(self, delay: float, reply: str = "云端慢慢来～", calls=None):
        super().__init__({"api_key": "x", "model": "slow-remote",
                          "api_base": "http://example.invalid"}, "test persona")
        self.delay = delay
        self.reply = reply
        self.calls = calls if calls is not None else []
        self.invoked = 0

    async def chat(self, ctx, have_frame=False):
        self.invoked += 1
        await asyncio.sleep(self.delay)
        return {"reply": self.reply, "tool_calls": list(self.calls)}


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


@pytest.mark.asyncio
async def test_prefer_local_does_not_wait_for_slow_cloud(brain):
    """云端超预算时本地规则引擎立即应答，不被 gather 拖住。"""
    brain.llm = SlowRemoteLLM(delay=1.0)
    sess = brain.get_session("d1")
    t0 = time.time()
    r = await brain.handle_text(sess, "往前走一步")
    elapsed = time.time() - t0
    assert elapsed < 0.6, f"本地应答被云端拖慢: {elapsed:.2f}s"
    assert r["ok"] and r["engine"] == "local-first"
    assert r["reply"]  # 本地小模型给出中文短句
    assert any(c.get("name") == "navigate" for c in r["tools"])
    await asyncio.sleep(0)  # 让后台播报任务收尾


@pytest.mark.asyncio
async def test_local_line_wins_when_prefer_local(brain):
    """本地优先时台词取本地小模型，远程只作补充。"""
    brain.llm = SlowRemoteLLM(delay=0.0, reply="云端台词")
    sess = brain.get_session("d1")
    r = await brain.handle_text(sess, "你好")
    assert r["engine"] == "local-first+remote"
    assert "云端台词" not in r["reply"]
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_cloud_result_within_budget_is_merged(brain):
    """云端在预算内返回时，工具调用仍按名去重合并（本地优先）。"""
    brain.llm = SlowRemoteLLM(delay=0.0, calls=[{"name": "navigate", "arguments": {"steps": 2}}])
    sess = brain.get_session("d1")
    r = await brain.handle_text(sess, "往前走一步")
    assert r["engine"] == "local-first+remote"
    names = [c.get("name") for c in r["tools"]]
    assert names.count("navigate") == 1
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_prefer_local_off_keeps_parallel_behaviour(brain):
    """关闭本地优先后恢复原来的 gather 并行 + 远程台词优先。"""
    brain.audio_cfg["prefer_local"] = False
    brain.llm = SlowRemoteLLM(delay=0.05, reply="云端台词")
    sess = brain.get_session("d1")
    t0 = time.time()
    r = await brain.handle_text(sess, "你好")
    assert time.time() - t0 >= 0.04
    assert r["engine"] == "local+remote" and r["reply"] == "云端台词"
    await asyncio.sleep(0)


def test_settings_hot_update_and_persist(brain):
    """prefer_local / remote_budget_s 可热更新并落盘。"""
    cfg_path = brain.cfg.config_path
    cfg_path.write_text("server:\n  port: 8765\n", encoding="utf-8")
    r = brain.apply_settings({"prefer_local": False, "remote_budget_s": 2.5})
    assert r["ok"]
    assert brain.audio_cfg["prefer_local"] is False
    assert brain._remote_budget() == 2.5
    assert brain.audio_stats["prefer_local"] is False
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert raw["audio"]["prefer_local"] is False
    assert raw["audio"]["remote_budget_s"] == 2.5
    brain.apply_settings({"remote_budget_s": 99})
    assert brain._remote_budget() == 10.0  # 上限钳制


def test_build_driver_multiple_hosts():
    driver = build_driver({"mode": "xrobot", "xrobot_host": "127.0.0.1",
                           "xrobot_hosts": ["127.0.0.1", "192.168.1.204"],
                           "xrobot_port": 8899})
    assert isinstance(driver, XRobotDriver)
    assert driver.hosts == ["127.0.0.1", "192.168.1.204"]
    assert driver.base_url == "http://127.0.0.1:8899"


@pytest.mark.asyncio
async def test_driver_switches_to_wifi_host_on_failure(monkeypatch):
    """USB(adb forward) 地址不通时自动切到 Wi-Fi 直连地址。

    用假客户端隔离现场 USB 通道：真机插线时 127.0.0.1 可达，测试不应依赖这一点。
    """
    import httpx

    import brain.robot.xrobot as xrobot

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "driver": "visbot"}

    class FakeClient:
        def __init__(self, base_url, timeout=None):
            self.base_url = base_url
            self.is_closed = False

        async def get(self, path, params=None):
            if "127.0.0.1" in self.base_url:
                raise httpx.ConnectError("usb forward down")
            return FakeResponse()

        async def aclose(self):
            self.is_closed = True

    monkeypatch.setattr(xrobot.httpx, "AsyncClient", FakeClient)
    d = XRobotDriver(host="127.0.0.1", hosts=["127.0.0.1", "192.168.1.204"],
                     port=8899, timeout=0.3)
    res = await d.ping()
    assert res["ok"] is True and res.get("driver") == "visbot"
    assert d.host == "192.168.1.204"
    assert d.base_url == "http://192.168.1.204:8899"
    await d.close()


def test_capabilities_report_local_first(brain):
    caps = brain.capabilities()
    assert caps["prefer_local"] is True
    assert caps["remote_budget_s"] == 0.2

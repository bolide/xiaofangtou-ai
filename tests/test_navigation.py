"""一秒一步：步长换算、每段=1步、后退负速度、配置热更新。"""
import pytest
import yaml

from brain.config import Settings
from brain.providers.llm import CAPABILITY_TEXT, TOOL_SCHEMAS, parse_navigation
from brain.robot.mock_robot import MockRobotDriver
from brain.robot.navigator import Navigator
from brain.robot.safety import SafeRobot
from brain.state import RobotBrain

SAFETY = {"max_move_cm": 60, "max_speed_cm_s": 12, "max_session_distance_cm": 300,
          "max_actions_per_utterance": 30, "stop_keywords": ["停"]}


class Sess:
    """travel 在 check_before_segment=false 时只需要占位会话对象。"""
    obstacle_event = None
    last_obstacle = {}
    latest_frame = None
    frame_metrics = {}
    frame_id = 0

    def push(self, cmd):
        pass


def make_nav(cfg=None):
    driver = MockRobotDriver()
    safe = SafeRobot(driver, SAFETY)
    base = {"step_s": 1.0, "speed_cm_s": 8, "max_segments": 14,
            "max_travel_cm": 200, "max_avoid_tries": 2, "timeout_s": 90,
            "check_before_segment": False, "restore_heading": True}
    base.update(cfg or {})
    return Navigator(safe, base), driver


def test_step_s_and_step_cm_derivation():
    nav, _ = make_nav()
    assert nav.step_s() == 1.0
    assert nav.step_cm() == 8.0          # 1 秒 × 8cm/s
    assert nav.as_dict()["step_s"] == 1.0
    assert nav.as_dict()["step_cm"] == 8.0
    assert nav.as_dict()["segment_cm"] == 8.0

    nav2, _ = make_nav({"step_s": 2.0})
    assert nav2.step_s() == 2.0 and nav2.step_cm() == 16.0

    nav3, _ = make_nav({"step_cm": 11})
    assert nav3.step_cm() == 11.0       # 现场标定值优先于时间换算
    assert nav3.step_s() == 1.0


@pytest.mark.asyncio
async def test_each_segment_is_one_step():
    nav, driver = make_nav()
    r = await nav.travel(Sess(), direction="forward", steps=3)
    assert r["ok"] and r["segments"] == 3
    assert r["step_s"] == 1.0 and r["step_cm"] == 8.0
    assert r["moved_cm"] == 24.0 and r["moved_steps"] == 3
    assert r["planned_cm"] == 24.0
    moves = [h["params"] for h in driver.history if h["action"] == "move"]
    assert moves == [{"dist": 8.0, "speed": 8.0}] * 3


@pytest.mark.asyncio
async def test_back_step_uses_negative_speed():
    nav, driver = make_nav()
    r = await nav.travel(Sess(), direction="back", steps=2)
    moves = [h["params"] for h in driver.history if h["action"] == "move"]
    assert r["moved_cm"] == 16.0 and r["moved_steps"] == 2
    assert moves == [{"dist": 8.0, "speed": -8.0}] * 2


@pytest.mark.asyncio
async def test_until_obstacle_capped_by_segments():
    nav, _ = make_nav()
    r = await nav.travel(Sess(), direction="forward", until_obstacle=True, avoid=False)
    assert r["segments"] == 14          # 200/8=25 段，被 max_segments 截到 14
    assert r["segment_cm"] == 8.0       # 每段仍是「一步」，不被平均拉长
    assert r["moved_cm"] == 112.0
    assert "走到安全上限" in " ".join(r["notes"])


def test_note_speaks_in_steps():
    assert Navigator.note({"moved_cm": 24.0, "direction_zh": "往前"}, 8.0) == "往前走了3步"
    assert Navigator.note({"moved_cm": 8.0, "direction_zh": "往左"}, 8.0) == "往左走了1步"
    assert Navigator.note({"moved_cm": 24.0, "direction_zh": "往前",
                           "avoid_tries": 1}, 8.0) == "我绕了一下，往前走了3步"
    assert "厘米" not in Navigator.note({"moved_cm": 16.0, "direction_zh": "往后"}, 8.0)


def test_llm_wording_and_local_parse_unchanged():
    assert "20cm" not in CAPABILITY_TEXT and "20厘米" not in CAPABILITY_TEXT
    nav_desc = next(t["function"]["description"] for t in TOOL_SCHEMAS
                    if t["function"]["name"] == "navigate")
    assert "一秒一步" in nav_desc
    r = parse_navigation("往前走三步")
    assert r["tool"]["arguments"] == {"direction": "forward", "steps": 3,
                                      "until_obstacle": False, "avoid": True}


def test_step_settings_hot_update(tmp_path):
    cfg_path = tmp_path / "config.yaml"
    raw = {"robot": {"mode": "mock"},
           "providers": {"asr": {"type": "mock"}, "llm": {"type": "mock"},
                         "tts": {"type": "mock"}, "vlm": {"type": "mock"}},
           "navigation": {"step_s": 1.0, "speed_cm_s": 8},
           "triggers": {}, "audio": {}}
    cfg = Settings(raw=raw, config_path=cfg_path)
    b = RobotBrain(cfg)
    assert b.navigator.step_cm() == 8.0

    b.apply_settings({"step_s": 2.0})
    assert b.navigator.step_s() == 2.0 and b.navigator.step_cm() == 16.0
    b.apply_settings({"step_cm": 11})
    assert b.navigator.step_cm() == 11.0
    b.apply_settings({"step_cm": 0})
    assert b.navigator.step_cm() == 16.0     # 回到按时间换算
    saved = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert saved["navigation"]["step_s"] == 2.0
    assert "step_cm" not in saved["navigation"]

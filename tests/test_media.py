"""多元素材展示：主题词解析、检索缓存、展示命令与 4 秒自动关闭契约。"""
import pytest

from brain.config import Settings
from brain.providers.asr import MockASR
from brain.providers.llm import MockLLM, parse_media_query, parse_rules
from brain.providers.media import guess_media_type, normalize_query
from brain.providers.tts import MockTTS
from brain.robot.mock_robot import MockRobotDriver
from brain.state import RobotBrain


class FakeMedia:
    """隔离联网检索，只验证命令编排。"""
    def __init__(self, item=None):
        self.duration_s = 4.0
        self.last = {}
        self.calls: list[str] = []
        self.item = item or {"ok": True, "filename": "abc.jpg",
                             "url": "/media/library/abc.jpg", "cached": True,
                             "source": "cache", "title": "西瓜"}

    def as_dict(self):
        return {"ok": True, "duration_s": 4.0, "library_files": 1, "last": self.last}

    async def fetch(self, query):
        self.calls.append(query)
        return dict(self.item, query=query)


@pytest.fixture
def brain():
    b = RobotBrain(Settings.load())
    b.driver = MockRobotDriver()
    b.safe.driver = b.driver
    b.tts = MockTTS()
    b.asr = MockASR()                 # 不加载 82MB 本地 ASR 模型
    b.llm = MockLLM()                 # 不访问真实 DeepSeek
    b.media = FakeMedia()
    b.scheduler.timers.clear()
    return b


@pytest.mark.parametrize("text,query", [
    ("西瓜长什么样", "西瓜"),
    ("西瓜是什么样子", "西瓜"),
    ("苹果长啥样", "苹果"),
    ("给我看看西瓜的图片", "西瓜"),
    ("小方头，展示一下西瓜", "西瓜"),
    ("给我看长城的照片", "长城"),
    ("柯基犬长什么样", "柯基犬"),
])
def test_parse_media_query(text, query):
    r = parse_media_query(text)
    assert r is not None
    assert r["tool"]["arguments"]["query"] == query
    assert r["tool"]["name"] == "show_media"


@pytest.mark.parametrize("text", [
    "看看前面有什么", "我手里拿的是什么", "这是什么", "前面有东西吗",
    "看不清", "往前两步", "一直往前走直到碰到东西", "后天是什么日子",
])
def test_media_query_rejects_other_intents(text):
    assert parse_media_query(text) is None


def test_parse_rules_routes_to_show_media():
    reply, tools = parse_rules("西瓜长什么样")
    assert tools[0]["name"] == "show_media"
    assert "西瓜" in reply


@pytest.mark.asyncio
async def test_show_media_pushes_display_command(brain):
    sess = brain.get_session("xiaofangtou-01")
    r = await brain.show_media(sess, "西瓜")
    assert r["ok"] and brain.media.calls == ["西瓜"]
    cmds = [c for c in sess.commands if c.type == "show_media"]
    assert len(cmds) == 1
    c = cmds[0]
    assert c.url == "/media/library/abc.jpg"
    assert c.media_type == "image"
    assert c.duration_ms == 4000       # 4 秒后设备端自动关闭
    assert c.title == "西瓜"


@pytest.mark.asyncio
async def test_execute_tool_and_manual_action(brain):
    sess = brain.get_session("xiaofangtou-01")
    note = await brain.execute_tool(sess, "show_media", {"query": "西瓜", "media_type": "image"})
    assert "西瓜" in note
    out = await brain.manual_action("xiaofangtou-01", "show_media", query="熊猫")
    assert out["ok"] and brain.media.calls[-1] == "熊猫"


@pytest.mark.asyncio
async def test_failed_fetch_does_not_push_command(brain):
    brain.media.item = {"ok": False, "msg": "没找到这个主题的图片"}
    sess = brain.get_session("xiaofangtou-01")
    r = await brain.show_media(sess, "不存在的东西")
    assert not r["ok"]
    assert not any(c.type == "show_media" for c in sess.commands)


def test_media_helpers():
    assert normalize_query(" 西 瓜，的图 ") == "西瓜的图"
    assert guess_media_type(b"\xff\xd8\xff\xe0" + b"\x00" * 12) == "image/jpeg"
    assert guess_media_type(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8) == "image/png"
    assert guess_media_type(b"not an image at all") == ""

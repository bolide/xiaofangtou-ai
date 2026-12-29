"""核心编排器：状态机 + 双引擎并行（远程大模型 ∥ 本地小模型）+ 主动触发 + 拟人表情。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import deque
import numpy as np
from dataclasses import dataclass, field
from typing import Any

from .config import settings
from .memory import MemoryStore
from .models import Command, StateName
from .perception.vad import EnergyVAD
from .providers.asr import build_asr
from .providers.audio_util import mock_tts_wav, wav_to_pcm16
from .providers.llm import CAPABILITIES, MockLLM, OpenAILLM, build_llm, build_persona
from .providers.media import MediaLibrary
from .providers.tts import build_tts
from .providers.vlm import (OPEN_VOCAB_PROMPT, SCENE_PROMPT, OpenAIVLM,
                            build_vlm, frame_metrics, local_vision)
from .robot.navigator import Navigator
from .robot.safety import SafeRobot
from .robot.xrobot import build_driver
from .scheduler import Timer, TimerScheduler

MEDIA_DIR = settings.raw.get("server", {}).get("media_dir") or str(
    __import__("pathlib").Path(__file__).resolve().parent.parent / "media"
)

# 拟人动作编排：小方头硬件只有 1 个头部舵机(-25°~23°) + 2 个轮电机，没有可独立活动的左右手臂。
# 每个动作是 (动作名, 参数) 序列，全部经 SafeRobot 安全层与中枢串行队列下发；后台执行不阻塞收音。
GESTURES: dict[str, list[tuple[str, tuple[float, ...]]]] = {
    "nod": [("head", (-18,)), ("head", (15,)), ("head", (0,))],
    "shake": [("turn", (18,)), ("turn", (-18,)), ("turn", (18,)), ("turn", (-18,))],
    "bow": [("head", (-23,)), ("head", (0,))],
    "greet": [("head", (18,)), ("turn", (25,)), ("turn", (-25,)), ("head", (0,))],
    "look_around": [("turn", (35,)), ("head", (8,)), ("turn", (-70,)),
                    ("turn", (35,)), ("head", (0,))],
    "dance": [("head", (15,)), ("turn", (45,)), ("move", (8, 8)),
              ("turn", (-45,)), ("move", (8, -8)), ("head", (0,))],
    "spin": [("turn", (90,)), ("turn", (90,)), ("turn", (90,)), ("turn", (90,))],
}
GESTURE_ZH = {"nod": "点点头", "shake": "摇摇头", "bow": "鞠个躬", "greet": "打个招呼",
              "look_around": "左右张望", "dance": "跳个舞", "spin": "转个圈"}


@dataclass
class DeviceSession:
    device_id: str
    state: StateName = "IDLE"
    vad: EnergyVAD = field(default_factory=EnergyVAD)
    commands: deque[Command] = field(default_factory=deque)
    latest_frame: bytes | None = None
    frame_id: int = 0
    history: list[dict[str, str]] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    last_asr: str = ""
    last_reply: str = ""
    last_scene: str = ""
    mood: str = "neutral"
    wake_until: float = 0.0
    mute_until: float = 0.0   # TTS 播放期间屏蔽麦克风回声
    last_speak_id: str = ""    # 最近一次下发的播报标识，用于配对设备端 play_done
    last_play_done_at: float = 0.0
    turn_id: int = 0            # 每检测到一次新的语音输入就递增，用于丢弃过期的后台台词
    speak_task: asyncio.Task | None = None   # 当前后台合成任务，用户抢话时可取消
    prefetch_task: asyncio.Task | None = None  # 台词确定后的预热合成任务
    prefetch_text: str = ""                   # 预热对应的台词，供 speak_async 复用
    hello_at: float = field(default_factory=time.time)
    info: dict[str, Any] = field(default_factory=dict)
    last_proximity_at: float = 0.0
    seq: int = 0
    # 导航/避障与聚焦闭环
    last_obstacle: dict[str, Any] = field(default_factory=dict)
    obstacle_event: asyncio.Event = field(default_factory=asyncio.Event)
    frame_metrics: dict[str, Any] = field(default_factory=dict)
    focus_retried: bool = False

    def push(self, cmd: Command) -> None:
        self.commands.append(cmd)
        self.seq += 1

    def public(self, safe: SafeRobot) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "state": self.state,
            "mood": self.mood,
            "last_asr": self.last_asr,
            "last_reply": self.last_reply,
            "last_scene": self.last_scene,
            "queue_pending": len(self.commands),
            "session_distance_cm": safe.session_distance_cm,
            "actions_executed": safe.actions_executed,
            "uptime_s": round(time.time() - self.hello_at, 1),
            "safety": safe.as_dict(),
            "transcript": self.transcript[-30:],
        }


def clean_asr_text(text: str) -> str:
    """过滤噪声/回声产生的无意义识别结果，避免机器人自言自语打断交流。"""
    import re
    from collections import Counter
    t = text.strip()
    zh = "".join(ch for ch in t if "\u4e00" <= ch <= "\u9fff")
    if len(zh) < 2 or len(t) > 60:
        return ""
    if len(zh) >= 8:
        c = Counter(zh)
        if c.most_common(1)[0][1] / len(zh) > 0.3:
            return ""
        bigrams = [zh[i:i + 2] for i in range(len(zh) - 1)]
        if len(set(bigrams)) / max(1, len(bigrams)) < 0.65:
            return ""
    return re.sub(r"\s+", " ", t)


# ASR 对「小方头」的常见同音/近音误识别，以及语音里常带的语气词
WAKE_ALIASES = [
    "小方头", "小芳头", "小房头", "小方投", "小方头儿", "小方头同学",
    "你好小方", "嘿小方", "小方头小方头", "xiaofangtou",
]
WAKE_FILLER = "啊呀呢吧哦嗯嘛哈呗~,，.。!！?？:：;；、 \t"
WAKE_ACK_TEXT = "我在呢，你说"


def _norm_wake(s: str) -> str:
    """归一：只保留中文/字母/数字并转小写，便于同音词与标点容错。"""
    return "".join(ch.lower() for ch in s
                   if "\u4e00" <= ch <= "\u9fff" or ch.isalnum())


def _lev(a: str, b: str) -> int:
    """小字符串编辑距离，用于 ASR 多字/漏字的唤醒词容错。"""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _fuzzy_locate(flat: str, nw: str) -> tuple[int, int]:
    """在归一化文本中找与唤醒词编辑距离 <=1 的片段，返回 (起点, 长度)。"""
    if len(nw) < 3 or len(flat) < len(nw) - 1:
        return -1, 0
    # 优先按「ASR 多识别出一个字」处理，能把整段误识别词一次剥干净
    for size in (len(nw) + 1, len(nw), len(nw) - 1):
        for start in range(0, len(flat) - size + 1):
            if _lev(flat[start:start + size], nw) <= 1:
                return start, size
    return -1, 0


def strip_wake_word(text: str, word: str, start: int = -1, size: int = 0) -> str:
    """从原始识别文本里删掉唤醒词（允许中间夹标点/语气词、允许一字误识别）。"""
    import re
    chars = [(i, ch) for i, ch in enumerate(text)
             if "\u4e00" <= ch <= "\u9fff" or ch.isalnum()]
    flat = "".join(ch.lower() for _, ch in chars)
    if start < 0:
        start = flat.find(_norm_wake(word))
        size = len(_norm_wake(word))
    if start < 0 or size <= 0 or start + size > len(chars):
        return text.strip(WAKE_FILLER)
    left, right = chars[start][0], chars[start + size - 1][0] + 1
    out = (text[:left] + text[right:]).strip(WAKE_FILLER)
    return re.sub(r"^[\s，,。!！?？、~～:：]+", "", out)


def match_wake_word(text: str, words: list[str], custom: str = "") -> tuple[bool, str]:
    """返回 (是否命中唤醒词, 剥离唤醒词后的指令文本)。
    支持同音别名、标点/语气词容错、一字误识别的模糊匹配、自定义唤醒词。"""
    candidates = [str(w) for w in words if str(w).strip()]
    if custom and custom not in candidates:
        candidates.append(custom)
    # 只有使用「小方头」系列默认唤醒词时才启用同音别名与模糊匹配
    fuzzy_ok = any("小方" in _norm_wake(c) or "xiaofang" in _norm_wake(c) for c in candidates)
    if fuzzy_ok:
        candidates.extend(w for w in WAKE_ALIASES if w not in candidates)
    flat = _norm_wake(text)
    ordered = sorted(candidates, key=lambda x: len(_norm_wake(x)), reverse=True)
    for w in ordered:
        nw = _norm_wake(w)
        if nw and nw in flat:
            return True, strip_wake_word(text, w)
    if fuzzy_ok and len(flat) <= 20:   # 长段落不做模糊匹配，避免误唤醒
        for w in ordered:
            nw = _norm_wake(w)
            if len(nw) < 3:
                continue
            start, size = _fuzzy_locate(flat, nw)
            if start >= 0:
                return True, strip_wake_word(text, w, start, size)
    return False, text.strip(WAKE_FILLER)


def sanitize_reply(text: str) -> str:
    """台词净化：远程大模型偶尔把 JSON / 工具调用 / 异常栈写进 content，
    绝不能原样交给 TTS 念出来（用户会听到一段"代码"）。"""
    import re
    t = (text or "").strip()
    if not t or len(t) > 140:
        return ""
    if re.search(r"```|^\s*[\[{]|IllegalArgumentException|Traceback|tool_calls|arguments\s*[:=]|"
                 r"\b(?:dist|speed|angle|seconds|mood|frames)\s*[:=]", t, re.I):
        return ""
    # 中英混排是正常的（英语怎么读、翻译、专有名词），不能按字符比例当代码误杀；
    # 只要求至少 2 个汉字且无代码特征即可（纯英文由系统提示词约束避免）。
    zh = len(re.findall(r"[\u4e00-\u9fff]", t))
    if zh < 2:
        return ""
    # 仅去掉括号里的参数/动作说明，保留中文注音与释义括号（如 watermelon（沃特梅伦））
    t = re.sub(r"[（(][^）)]*(?:[:=]|dist|speed|angle|seconds|mood|frames|tool)[^）)]*[）)]",
               "", t, flags=re.I)
    return re.sub(r"\s+", " ", t).strip()


MOOD_KEYWORDS = [
    (("开心", "高兴", "太好了", "棒", "哈哈", "喜欢"), "happy"),
    (("鬼脸", "调皮", "吐舌", "搞笑"), "silly"),
    (("为什么", "什么", "怎么", "好奇", "奇怪", "?", "？"), "curious"),
    (("想", "思考", "算一算", "考虑"), "thinking"),
    (("哇", "居然", "竟然", "惊讶", "天哪"), "surprised"),
    (("困", "睡觉", "晚安", "累了"), "sleepy"),
    (("害羞", "不好意思"), "shy"),
    (("难过", "伤心", "呜"), "sad"),
    (("生气", "讨厌"), "angry"),
    (("爱你", "抱抱", "亲"), "love"),
    (("注意", "认真", "看仔细"), "focused"),
]


def infer_mood(text: str, tools: list[dict[str, Any]] | None = None) -> str:
    for call in tools or []:
        if call.get("name") == "set_mood":
            m = str((call.get("arguments") or {}).get("mood", ""))
            if m:
                return m
    for keys, mood in MOOD_KEYWORDS:
        if any(k in text for k in keys):
            return mood
    if any(c.get("name") in ("move", "turn", "follow_color") for c in (tools or [])):
        return "excited"
    if any(c.get("name") in ("describe_scene", "capture_and_recognize") for c in (tools or [])):
        return "focused"
    return ""


class RobotBrain:
    def __init__(self, cfg: Any = None):
        self.cfg = cfg or settings
        robot_cfg = self.cfg.section("robot")
        self.mode = str(robot_cfg.get("mode", "mock"))
        self.driver = build_driver(robot_cfg)
        self.safe = SafeRobot(self.driver, self.cfg.section("safety"))
        self.navigator = Navigator(self.safe, self.cfg.section("navigation"))
        self.gestures = GESTURES  # 可用拟人动作（供 /api/settings 与控制台观测）
        self.media = MediaLibrary(self.cfg.section("media"))  # 多元素材展示
        self.asr = build_asr(self.cfg.provider("asr"))
        self.persona = build_persona(str(self.cfg.get("persona", "")))
        self.memory = MemoryStore(self.cfg.get("memory.db_path"))  # 长期记忆/用户画像（SQLite）
        self.local_llm = MockLLM()                       # 本地小模型侧：规则/意图引擎，永远在线
        self.llm = build_llm(self.cfg.provider("llm"), self.persona)  # 远程大模型（可热更新）
        self.vlm = build_vlm(self.cfg.provider("vlm"))
        self.tts = build_tts(self.cfg.provider("tts"))
        self.audio_cfg = self.cfg.section("audio")
        self.trigger_cfg = dict(self.cfg.section("triggers"))
        self.wake_word = str(self.trigger_cfg.get("wake_word_text", "小方头"))
        self.runtime: dict[str, Any] = {}
        self.sessions: dict[str, DeviceSession] = {}
        self.subscribers: set[asyncio.Queue] = set()
        self.started_at = time.time()
        self._busy: set[str] = set()
        # 第 47 章：处理上一段语音期间缓存麦克风数据，_busy 释放后补喂 VAD，
        # 不再把这几秒里的用户说话整段丢掉（拔线后对话卡顿的主要来源之一）
        self._pending_audio: dict[str, bytearray] = {}
        self._executor_lock = asyncio.Lock()
        self._gesture_tasks: dict[str, asyncio.Task] = {}  # 每个设备当前正在播放的拟人动作
        # 远程大模型自身故障冷却，与在线 TTS 状态解耦（第 35 章）
        self._llm_offline_until = 0.0
        # 麦克风链路诊断：PC 侧收到的 PCM 能量与 VAD 判定统计
        self._capture: bytearray | None = None   # 调试：抓取最近 10s 麦克风 PCM
        self.audio_stats: dict[str, Any] = {
            "asr": type(self.asr).__name__,
            "chunks": 0, "last_energy": 0.0, "min_energy": 0.0, "max_energy": 0.0,
            "avg_energy": 0.0, "voiced_chunks": 0, "utterances": 0,
            "last_mean": 0.0, "last_peak": 0,
            "last_chunk_at": 0.0, "vad_threshold": float(self.audio_cfg.get("vad_energy_threshold", 240)),
            "require_wake_word": bool(self.audio_cfg.get("require_wake_word", True)),
            "wake_word": self.wake_word, "wake_window_s": float(self.audio_cfg.get("wake_window_s", 12)),
            "wake_count": 0, "last_wake_at": 0.0,
            "play_done_count": 0, "last_play_done_at": 0.0,
            "echo_tail_s": float(self.audio_cfg.get("echo_tail_s", 0.25)),
            "prefer_local": bool(self.audio_cfg.get("prefer_local", True)),
            "remote_budget_s": self._remote_budget(),
        }
        self.media_dir = __import__("pathlib").Path(MEDIA_DIR)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.scheduler = TimerScheduler(self._on_timer_fire)
        self.scheduler.start()

    # ── 会话与广播 ──────────────────────────────────────────────
    def get_session(self, device_id: str) -> DeviceSession:
        if device_id not in self.sessions:
            ac = self.audio_cfg
            vad = EnergyVAD(
                threshold=float(ac.get("vad_energy_threshold", 240)),
                silence_ms=int(ac.get("silence_ms", 600)),
                max_utterance_ms=int(ac.get("max_utterance_ms", 12000)),
                chunk_ms=int(ac.get("chunk_ms", 200)),
                sample_rate=int(ac.get("sample_rate", 16000)),
            )
            self.sessions[device_id] = DeviceSession(device_id=device_id, vad=vad)
        return self.sessions[device_id]

    def restore_memory(self, sess: DeviceSession, limit: int = 16) -> int:
        """设备接入时从 SQLite 回填最近对话史，让上下文跨大脑重启连续。"""
        if sess.history:
            return 0
        try:
            sess.history = self.memory.recent_turns(sess.device_id, limit)
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"记忆载入失败（不影响对话）: {exc}")
            return 0
        self._log(sess, "system", f"恢复长期记忆 {len(sess.history)} 轮")
        return len(sess.history)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    async def broadcast(self, event: dict[str, Any]) -> None:
        event.setdefault("ts", time.time())
        for q in list(self.subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except asyncio.QueueEmpty:
                    pass

    def _log(self, sess: DeviceSession, role: str, text: str, extra: dict[str, Any] | None = None) -> None:
        entry = {"role": role, "text": text, "ts": round(time.time(), 2)}
        if extra:
            entry.update(extra)
        sess.transcript.append(entry)
        if len(sess.transcript) > 100:
            del sess.transcript[:40]
        asyncio.create_task(self.broadcast({"type": "transcript", "device_id": sess.device_id, **entry}))

    def _remember_turn(self, sess: DeviceSession, role: str, text: str) -> None:
        """逐轮落库 + 规则式事实抽取；任何异常都不能影响正常对话。"""
        try:
            self.memory.record_turn(sess.device_id, role, text)
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"记忆写入失败（不影响对话）: {exc}")
            return
        if role != "user":
            return
        try:
            facts = self.memory.extract_facts(text)
            for key, val, label in facts:
                self.memory.save_fact(sess.device_id, key, val, label)
            if facts:
                self._log(sess, "system", "记住了新信息", {"facts": [v for _, v, _ in facts]})
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"事实抽取失败（不影响对话）: {exc}")

    def _display(self, sess: DeviceSession, state: str, text: str = "", mood: str = "") -> None:
        sess.state = state
        if mood:
            sess.mood = mood
        cmd = Command(type="display", state=state, text=text)
        if mood:
            cmd.mood = mood
        sess.push(cmd)

    # ── 设备接入 ────────────────────────────────────────────────
    async def on_hello(self, data: dict[str, Any]) -> dict[str, Any]:
        sess = self.get_session(str(data.get("device_id", "xiaofangtou-01")))
        sess.info = dict(data)
        self.restore_memory(sess)
        ac = self.audio_cfg
        await self.broadcast({"type": "hello", "device_id": sess.device_id, "info": data})
        return {
            "ok": True,
            "server_time": time.time(),
            "brain_name": "小方头智能大脑",
            "state": sess.state,
            "config": {
                "camera_fps_idle": float(self.cfg.get("vision.camera_fps_idle", 1.0)),
                "camera_fps_active": float(self.cfg.get("vision.camera_fps_active", 3.0)),
                "audio_chunk_ms": int(ac.get("chunk_ms", 200)),
                "sample_rate": int(ac.get("sample_rate", 16000)),
                "continuous_audio": bool(ac.get("always_listen", True)),
                "mood": sess.mood,
                "wake_word": self.wake_word,
            },
        }

    async def on_frame(self, device_id: str, jpeg: bytes) -> dict[str, Any]:
        if not jpeg or len(jpeg) > 3_000_000:
            return {"ok": False, "msg": "帧为空或过大"}
        sess = self.get_session(device_id)
        sess.latest_frame = jpeg
        sess.frame_id += 1
        sess.frame_metrics = frame_metrics(jpeg)
        info = local_vision(jpeg)
        info.pop("gray", None)
        await self.broadcast({"type": "frame", "device_id": device_id, "frame_id": sess.frame_id,
                              "jpeg_b64": __import__("base64").b64encode(jpeg).decode("ascii"),
                              "vision": info})
        return {"ok": True, "frame_id": sess.frame_id, "vision": info}

    # ── 云端多模态兜底：COCO 80 类之外的物体（如魔方）交给视觉大模型 ──
    # 开放词表：第一行短物体名，第二行颜色/形状/特征短句（第 32 章）
    CLOUD_VISION_PROMPT = OPEN_VOCAB_PROMPT

    @staticmethod
    def _short_object(text: str) -> str:
        t = (text or "").strip().split("\n")[0].strip(" 。.!！?？\"'「」:：")
        for p in ("这是一个", "这是", "手里拿的是", "拿的是", "是"):
            if t.startswith(p) and len(t) > len(p) + 1:
                t = t[len(p):]
        return t[:20]

    async def _cloud_object(self, sess: DeviceSession) -> tuple[str, str]:
        """端侧小模型词表外时，一次云端调用拿「短名 + 颜色/特征短句」。"""
        if not sess.latest_frame or not isinstance(self.vlm, OpenAIVLM):
            return "", ""
        try:
            r = await asyncio.wait_for(
                self.vlm.describe(sess.latest_frame, self.CLOUD_VISION_PROMPT), timeout=20.0)
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", "云端视觉兜底失败", {"error": str(exc)[:160]})
            return "", ""
        if not r.get("ok"):
            return "", ""
        lines = [ln.strip() for ln in str(r.get("description") or "").splitlines() if ln.strip()]
        name = self._short_object(lines[0]) if lines else ""
        detail = lines[1].strip(" 。.!！\n\r\t")[:40] if len(lines) > 1 else ""
        if not name or any(k in name for k in ("看不清", "不知道", "无法确定", "无法识别")):
            return "", ""
        self._log(sess, "system", "云端开放词表识别", {"object": name, "detail": detail})
        return name, detail

    async def _cloud_identify(self, sess: DeviceSession) -> str:
        name, _ = await self._cloud_object(sess)
        return name

    def _record_cloud_vision(self, sess: DeviceSession, label: str,
                             name: str, detail: str) -> None:
        """云端结果回填长期记忆：后续对话可引用，端侧误判也有别名兜底。"""
        try:
            self.memory.record_vision(sess.device_id, label, name, detail)
            self.memory.save_fact(
                sess.device_id, "last_object",
                name + (f"（{detail}）" if detail else ""), "最近看到的物体")
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"视觉记忆回填失败（不影响识别）: {exc}")

    def _known_object(self, sess: DeviceSession, label: str, label_zh: str) -> str:
        """离线/云端失败时，用近期云端纠正过的名称兜底端侧 COCO 自信误判。"""
        try:
            alias = self.memory.alias_for(sess.device_id, label)
            if alias and alias != label_zh:
                return alias
        except Exception:  # noqa: BLE001
            pass
        return ""

    # ── 端侧小模型识别结果 ──────────────────────────────────────
    async def on_vision_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        sess = self.get_session(str(payload.get("device_id", "xiaofangtou-01")))
        ok = bool(payload.get("ok"))
        label = str(payload.get("label_zh") or payload.get("label") or "").strip()
        raw_label = str(payload.get("label") or label).strip()
        cloud_name, cloud_detail = "", ""
        try:
            score = float(payload.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0
        # 区分「画面真的糊」和「识别置信度低」：只有前者才触发自动聚焦
        m = sess.frame_metrics or (frame_metrics(sess.latest_frame) if sess.latest_frame else {})
        sharp = float(m.get("sharpness_norm", 0) or 0)
        min_sharp = float(self.navigator.cfg.get("focus_min_sharpness", 2.0))
        blurry = bool(m) and sharp < min_sharp
        low_conf = ok and label and label not in ("人", "person") and score < 0.35
        need_focus = (low_conf or not (ok and label and label not in ("人", "person"))) \
            and blurry and not sess.focus_retried

        if need_focus:
            sess.focus_retried = True
            foc = await self.navigator.auto_focus(sess)
            self._log(sess, "system", "自动聚焦", foc)
            text = "画面有点糊，我动了动调好焦距，再看一次～"
            mood = "curious"
            sess.push(Command(type="classify", frames=3))  # 重新识别一次，结果回到本接口
        else:
            # 端侧模型只有 COCO 80 类，遇到魔方这类词表外物体会「自信地」误判成
            # 「飞机」「电视机」「椅子」。所以只要云端视觉可用就优先问它（开放词表），
            # 端侧结果只作为离线/云端失败时的兜底。
            trusted = ok and label and label not in ("人", "person") and score >= 0.35
            cloud_name, cloud_detail = await self._cloud_object(sess)
            if cloud_name:
                self._record_cloud_vision(sess, raw_label, cloud_name, cloud_detail)
                # 开放词表：短名用于「我看到你手里拿的是X」，第二行补颜色/形状特征
                extra = cloud_detail or ""
                if extra and extra[-1] not in "。！!？?":
                    extra += "。"
                text = f"我看到你手里拿的是{cloud_name}。" + extra
                mood = "happy"
            elif trusted:
                known = self._known_object(sess, raw_label, label)
                text = f"我记得这个呀，是{known}。" if known else f"我看到你手里拿的是{label}。"
                mood = "happy"
            elif ok and label and label not in ("人", "person"):
                text = f"看不太清是什么，可能是{label}，举近一点好吗？"
                mood = "curious"
            else:
                text = "我只看到你，没看清手里的东西，举近一点再让我看看好吗？"
                mood = "curious"
        source = "cloud-vlm" if cloud_name else "on-device"
        sess.last_scene = text
        sess.mood = mood
        self._log(sess, "vision", text, {"on_device": source == "on-device", "source": source,
                                         "label": label, "score": score, "votes": payload.get("votes"),
                                         "cloud_object": cloud_name,
                                         "cloud_detail": cloud_detail,
                                         "sharpness_norm": sharp, "blurry": blurry})
        await self.broadcast({"type": "vision", "device_id": sess.device_id,
                              "description": text, "on_device": source == "on-device",
                              "source": source, "label": label, "score": score, "mood": mood,
                              "cloud_object": cloud_name,
                              "cloud_detail": cloud_detail,
                              "sharpness_norm": sharp, "refocus": need_focus})
        asyncio.create_task(self.speak(sess, text, mood=mood))
        return {"ok": True, "reply": text, "async_speak": True, "refocus": need_focus}

    # ── 移动中前方障碍扫描结果 ──────────────────────────────────
    async def on_obstacle_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        sess = self.get_session(str(payload.get("device_id", "xiaofangtou-01")))
        sess.last_obstacle = dict(payload)
        sess.obstacle_event.set()
        await self.broadcast({"type": "obstacle", "device_id": sess.device_id,
                              "obstacle": bool(payload.get("obstacle")),
                              "label": payload.get("label_zh", ""),
                              "bearing": payload.get("bearing", "正前方"),
                              "ratio": payload.get("ratio", 0)})
        return {"ok": True, "obstacle": bool(payload.get("obstacle"))}

    # ── 唤醒 ────────────────────────────────────────────────────
    async def _wake(self, sess: DeviceSession, source: str, detail: str = "",
                    greet: bool = False) -> None:
        """唤醒词命中：开启聆听窗口、让脸蛋进入聆听态、播报应答并广播事件。
        之前只广播 WebSocket 事件，设备端没有任何命令，用户会觉得「唤醒词没生效」。"""
        sess.vad.reset()
        sess.vad.enabled = True
        window = float(self.audio_cfg.get("wake_window_s", 12))
        sess.wake_until = time.time() + window
        st = self.audio_stats
        st["wake_count"] = int(st.get("wake_count", 0)) + 1
        st["last_wake_at"] = round(time.time(), 2)
        st["wake_window_s"] = window
        self._display(sess, "LISTENING", "我在听…", "curious")
        self._log(sess, "system", f"唤醒: {source} {detail}")
        await self.broadcast({"type": "trigger", "trigger": "wake_word",
                              "device_id": sess.device_id, "detail": detail or source})
        await self.broadcast({"type": "state", "device_id": sess.device_id,
                              **sess.public(self.safe)})
        if greet and self.trigger_cfg.get("wake_word", True):
            await self._wake_ack(sess)

    async def _wake_ack(self, sess: DeviceSession) -> None:
        """唤醒应答：用本地缓存的短 WAV 立即下发，不等在线 TTS 合成。
        在线 Edge TTS 遇网络抖动可能耗时数十秒，会让唤醒看起来「没生效」。"""
        path = self.media_dir / "wake_ack.wav"
        if not path.exists() or path.stat().st_size <= 44:
            path.write_bytes(mock_tts_wav(WAKE_ACK_TEXT))   # 本地瞬时提示音兜底
            asyncio.create_task(self._cache_wake_ack())
        wav = path.read_bytes()
        sess.state = "SPEAKING"
        sess.mood = "curious"
        sess.push(Command(type="display", state="SPEAKING", text=WAKE_ACK_TEXT, mood="curious"))
        speak_id = uuid.uuid4().hex[:12]
        sess.last_speak_id = speak_id
        sess.push(Command(type="speak", audio_url="/media/wake_ack.wav", speak_id=speak_id,
                          text=WAKE_ACK_TEXT, mood="curious"))
        sess.mute_until = time.time() + max(0.5, (len(wav) - 44) / 32000.0) + self._echo_tail()
        await self.broadcast({"type": "state", "device_id": sess.device_id,
                              **sess.public(self.safe)})

    async def _cache_wake_ack(self) -> None:
        """后台把真人声唤醒语缓存下来，供后续唤醒即时播放。"""
        try:
            wav = await self.tts.synthesize(WAKE_ACK_TEXT)
            if len(wav) > 44:
                (self.media_dir / "wake_ack.wav").write_bytes(wav)
        except Exception as exc:  # noqa: BLE001
            print(f"[小方头大脑] 唤醒语缓存失败（不影响唤醒）: {exc}")

    async def _on_play_done(self, sess: DeviceSession, detail: str = "") -> None:
        """设备端播完 TTS 上报：立刻结束播报态、解除回声屏蔽、恢复交流。

        之前靠 PC 侧「估算播放时长 + 1s」定时器，且 speak() 之后没有任何代码把
        state 从 SPEAKING 改回来，导致移动完成、话说完后界面一直停在说话态，
        需要等很久才能接收下一句。改成由设备端播放结束事件精确驱动。
        """
        try:
            d = json.loads(detail) if detail.startswith("{") else {}
        except Exception:  # noqa: BLE001
            d = {}
        sid = str(d.get("speak_id") or "")
        if sid and sess.last_speak_id and sid != sess.last_speak_id:
            return  # 上一轮播报的迟到事件，不能打断已开始的新一轮交流
        now = time.time()
        sess.mute_until = now + self._echo_tail()
        sess.vad.reset()
        sess.vad.enabled = True
        sess.last_play_done_at = now
        st = self.audio_stats
        st["play_done_count"] = int(st.get("play_done_count", 0)) + 1
        st["last_play_done_at"] = round(now, 2)
        st["echo_tail_s"] = self._echo_tail()
        if sess.state == "SPEAKING":
            self._display(sess, "IDLE", "", "happy")
        await self.broadcast({"type": "play_done", "device_id": sess.device_id,
                              "speak_id": sid, "duration_ms": d.get("duration_ms", 0)})

    # ── 主动触发事件 ────────────────────────────────────────────
    async def on_event(self, device_id: str, event_type: str, detail: str = "") -> dict[str, Any]:
        sess = self.get_session(device_id)
        if event_type in ("button", "shake", "wake", "wake_word"):
            await self._wake(sess, event_type, detail, greet=(event_type == "wake_word"))
        elif event_type == "emergency":
            res = await self.safe.stop()
            sess.vad.reset()
            sess.push(Command(type="stop_audio"))
            self._display(sess, "IDLE", "已急停", "surprised")
            self._log(sess, "system", f"急停: {detail} ({res.ok})")
        elif event_type == "play_done":
            await self._on_play_done(sess, detail)
        elif event_type == "grimace":
            self._display(sess, sess.state, "", "silly")
            self._log(sess, "system", "鬼脸触发")
        elif event_type == "proximity" and self.trigger_cfg.get("proximity", True):
            now = time.time()
            if now - sess.last_proximity_at < 20:
                return {"ok": True, "state": sess.state, "note": "冷却中"}
            sess.last_proximity_at = now
            try:
                d = json.loads(detail) if detail.startswith("{") else {"label_zh": detail}
            except Exception:
                d = {"label_zh": detail}
            label = str(d.get("label_zh") or d.get("label") or "东西").strip()
            text = f"咦，有{label}靠近我啦，要我帮你看看是什么吗？"
            self._log(sess, "trigger", f"物品靠近: {label}", {"type": "proximity"})
            await self.broadcast({"type": "trigger", "trigger": "proximity",
                                  "device_id": device_id, "label": label, "text": text})
            asyncio.create_task(self.speak(sess, text, mood="surprised"))
        else:
            self._log(sess, "system", f"事件 {event_type}: {detail}")
        await self.broadcast({"type": "state", "device_id": device_id, **sess.public(self.safe)})
        return {"ok": True, "state": sess.state, "mood": sess.mood}

    # ── 音频 ────────────────────────────────────────────────────
    async def on_audio(self, device_id: str, pcm: bytes) -> dict[str, Any]:
        sess = self.get_session(device_id)
        if device_id in self._busy:
            self.audio_stats["last_chunk_at"] = time.time()
            buf = self._pending_audio.setdefault(device_id, bytearray())
            buf.extend(pcm)
            limit = 16000 * 2 * 3   # 只留最近 3s，避免无限增长
            if len(buf) > limit:
                del buf[:len(buf) - limit]
            return {"ok": True, "state": sess.state, "note": "正在处理上一段语音（音频已缓存）"}
        res = sess.vad.feed(pcm)
        st = self.audio_stats
        st["chunks"] += 1
        st["last_energy"] = res.energy
        st["min_energy"] = min(st["min_energy"] or res.energy, res.energy)
        st["max_energy"] = max(st["max_energy"], res.energy)
        st["avg_energy"] = round((st["avg_energy"] * (st["chunks"] - 1) + res.energy) / st["chunks"], 1)
        st["voiced_chunks"] += 1 if res.energy >= st["vad_threshold"] else 0
        arr = np.frombuffer(pcm, dtype="<i2")
        if arr.size:
            st["last_mean"] = round(float(arr.mean()), 1)   # 直流偏置，过大说明采集异常
            st["last_peak"] = int(np.abs(arr.astype(np.int32)).max())
        st["last_chunk_at"] = time.time()
        if res.just_started:
            sess.turn_id += 1
            # 用户抢话：取消还没下发的后台语音合成，避免旧台词在新一轮里插进来
            if sess.speak_task is not None and not sess.speak_task.done():
                sess.speak_task.cancel()
            if sess.prefetch_task is not None and not sess.prefetch_task.done():
                sess.prefetch_task.cancel()
            # 用户抢话：即使还在回声屏蔽窗口内，也要立刻停掉旧台词，
            # 并把屏蔽缩到最短，让麦克风优先服务新一轮交流。
            if sess.state == "SPEAKING":
                sess.push(Command(type="stop_audio"))
                sess.mute_until = time.time() + self._echo_tail()
                self._display(sess, "IDLE", "", "happy")
        if time.time() < sess.mute_until:
            sess.vad.reset()
            return {"ok": True, "state": sess.state, "energy": res.energy, "note": "播放中屏蔽回声"}
        # 兜底：设备端 play_done 事件丢失（旧 APK / 网络抖动）时，估算时间一到也要
        # 自己回到交流态，不能让 SPEAKING 状态无限期挂住。
        if sess.state == "SPEAKING":
            self._display(sess, "IDLE", "", "happy")
        if self._capture is not None and len(self._capture) < 16000 * 2 * 10:
            self._capture.extend(pcm[:max(0, 16000 * 2 * 10 - len(self._capture))])
        if res.just_started:
            self._display(sess, "LISTENING", "我在听…", "curious")
            await self.broadcast({"type": "state", "device_id": device_id, **sess.public(self.safe)})
        if res.utterance:
            st["utterances"] += 1
            asyncio.create_task(self._process_utterance(sess, res.utterance))
        return {"ok": True, "state": sess.state, "energy": res.energy}

    def capture_audio(self, enable: bool) -> bytes | None:
        """enable=True 开始抓取麦克风 PCM；enable=False 结束并返回已抓取的 PCM。"""
        if enable:
            self._capture = bytearray()
            return None
        data = bytes(self._capture or b"")
        self._capture = None
        return data

    def audio_diagnostics(self) -> dict[str, Any]:
        st = dict(self.audio_stats)
        st["seconds_since_last_chunk"] = round(time.time() - st["last_chunk_at"], 1) if st["last_chunk_at"] else None
        st["mic_streaming"] = bool(st["chunks"]) and st["seconds_since_last_chunk"] is not None and st["seconds_since_last_chunk"] < 3
        return st

    async def poll_commands(self, device_id: str) -> dict[str, Any]:
        sess = self.get_session(device_id)
        cmds = []
        while sess.commands:
            cmds.append(sess.commands.popleft())
        return {"ok": True, "device_id": device_id, "commands": [c.model_dump() for c in cmds],
                "state": sess.state, "seq": sess.seq, "mood": sess.mood}

    async def state_dict(self, device_id: str = "xiaofangtou-01") -> dict[str, Any]:
        return self.get_session(device_id).public(self.safe)

    async def _process_utterance(self, sess: DeviceSession, pcm: bytes) -> None:
        if sess.device_id in self._busy:
            return
        self._busy.add(sess.device_id)
        try:
            text = clean_asr_text(await self.asr.transcribe(pcm, int(self.audio_cfg.get("sample_rate", 16000))))
            if not text:
                self._log(sess, "system", "识别结果为空或疑似噪声，忽略")
                sess.state = "IDLE"
                return
            sess.last_asr = text
            self._log(sess, "user", text)

            wake_words = [str(w) for w in self.audio_cfg.get("wake_words", [])]
            has_wake, command_text = match_wake_word(text, wake_words, self.wake_word)
            if has_wake:
                # 单独喊「小方头」→ 唤醒应答后等待下一句；带指令则直接执行，避免啰嗦
                await self._wake(sess, "wake_word", text, greet=not command_text)
                if not command_text:
                    return
            button_active = time.time() < sess.wake_until
            require_wake = bool(self.audio_cfg.get("require_wake_word", True))
            if require_wake and not has_wake and not button_active:
                self._log(sess, "system", "未检测到唤醒词，忽略")
                self._display(sess, "IDLE", "", "neutral")
                return
            text = command_text or "你好"
            sess.last_asr = text
            await self.handle_text(sess, text, from_button=button_active)
        except Exception as exc:  # noqa: BLE001
            self._display(sess, "ERROR", "出错了，请重试", "sad")
            self._log(sess, "system", f"处理语音失败: {exc}")
        finally:
            self._busy.discard(sess.device_id)
            self._flush_pending_audio(sess)

    def _flush_pending_audio(self, sess: DeviceSession) -> None:
        """处理结束后把缓存的麦克风数据按 200ms 块补喂 VAD，接住用户紧接着说的话。"""
        buf = self._pending_audio.pop(sess.device_id, None)
        if not buf:
            return
        # 播放回声屏蔽窗口内的音频本就该丢弃，补喂不能绕过这个约束
        if time.time() < sess.mute_until:
            sess.vad.reset()
            return
        rate = int(self.audio_cfg.get("sample_rate", 16000))
        step = rate * 2 * int(self.audio_cfg.get("chunk_ms", 200)) // 1000
        pcm = bytes(buf)
        res = None
        for i in range(0, len(pcm), step):
            res = sess.vad.feed(pcm[i:i + step])
        if res is not None and res.utterance and sess.device_id not in self._busy:
            self.audio_stats["utterances"] += 1
            asyncio.create_task(self._process_utterance(sess, res.utterance))

    # ── 双引擎并行对话 ──────────────────────────────────────────
    async def handle_text(self, sess: DeviceSession, text: str, from_button: bool = False) -> dict[str, Any]:
        # 「单条指令动作数上限」按每句话重置，否则累计满后会永久拒绝移动
        self.safe.actions_executed = 0
        # 新一句话到达时，上一句还在播的拟人动作让位（急停同样会取消）
        self._cancel_gesture(sess)
        if self.safe.is_stop_keyword(text):
            return await self.emergency_stop(sess, "语音急停")

        if self._is_vision_question(text):
            self._log(sess, "user", text)
            self._display(sess, "LOOKING", "让我看看…", "focused")
            sess.focus_retried = False
            sess.push(Command(type="classify", frames=3))
            await self.broadcast({"type": "state", "device_id": sess.device_id, **sess.public(self.safe)})
            return {"ok": True, "reply": "正在用设备端模型识别…", "vision_pending": True,
                    "state": sess.state}

        self._display(sess, "THINKING", "想一想…", "thinking")
        await self.broadcast({"type": "state", "device_id": sess.device_id, **sess.public(self.safe)})

        sess.history.append({"role": "user", "content": text})
        if len(sess.history) > 16:
            del sess.history[:2]
        self._remember_turn(sess, "user", text)
        # 端侧小模型观察到的东西也作为上下文交给大模型
        ctx = list(sess.history)
        # 长期记忆（用户画像 / 旧对话要点 / 最近看到的物体）注入到对话史之前
        try:
            mem_ctx = self.memory.context(sess.device_id)
            if mem_ctx:
                ctx.insert(0, {"role": "system", "content": mem_ctx})
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"记忆读取失败（不影响对话）: {exc}")
        if sess.last_scene:
            ctx.append({"role": "system", "content": f"[端侧小模型最新观察] {sess.last_scene}"})

        have_frame = sess.latest_frame is not None
        local_task = asyncio.create_task(self.local_llm.chat(ctx, have_frame=have_frame))
        remote_task = None
        # 仅当远程大模型自身连续失败进入冷却时才跳过远程任务；
        # 在线 TTS 冷却不再误伤云端文本问答（第 35 章）。
        offline_llm = self.llm_offline()
        if isinstance(self.llm, OpenAILLM) and self.trigger_cfg.get("remote_llm", True) and not offline_llm:
            remote_task = asyncio.create_task(self.llm.chat(ctx, have_frame=have_frame))
        prefer_local = bool(self.audio_cfg.get("prefer_local", True))
        if prefer_local:
            # 本地意图引擎毫秒级出结果；确定性命中（动作/记忆/问候）直接返回，
            # 开放知识问答（本地未命中）才等待云端预算，兼顾动作实时性与问答完整度。
            try:
                local_res = await local_task
            except Exception as exc:  # noqa: BLE001
                local_res = {}
                self._log(sess, "system", f"本地小模型异常: {exc}")
            if not isinstance(local_res, dict):
                local_res = {}
            remote_res: dict[str, Any] = {}
            if remote_task is not None:
                # 本地确定性命中动作/记忆时只给云端极短合并窗口，避免拖慢移动；
                # 开放知识问答（本地未命中）给足预算，让云端完整作答（第 35 章）。
                local_hit = bool(local_res.get("tool_calls")) or local_res.get("engine") == "local-memory"
                budget = min(self._remote_budget(), 0.2) if local_hit else self._remote_budget()
                done, _ = await asyncio.wait({remote_task}, timeout=budget)
                if done:
                    try:
                        r = remote_task.result()
                        remote_res = r if isinstance(r, dict) else {}
                        if remote_res.get("reply"):
                            self._llm_offline_until = 0.0
                        else:
                            self._mark_llm_offline()
                    except Exception as exc:  # noqa: BLE001
                        self._mark_llm_offline()
                        self._log(sess, "system", f"远程大模型异常，已由本地小模型接管: {exc}")
                else:
                    # 超时后让远程任务在后台自行结束并消费异常，结果丢弃
                    remote_task.add_done_callback(
                        lambda t: t.exception() if not t.cancelled() else None)
                    self._log(sess, "system", f"远程大模型超过 {budget}s 预算，本地小模型优先应答")
                if not remote_res:
                    await self.broadcast({"type": "engine", "remote": "fallback",
                                          "local": "active", "mode": "local-first"})
        else:
            results = await asyncio.gather(local_task, *([remote_task] if remote_task else []),
                                           return_exceptions=True)
            local_res = results[0] if isinstance(results[0], dict) else {}
            remote_res = results[1] if len(results) > 1 and isinstance(results[1], dict) else {}
            if remote_task is not None and not remote_res:
                self._log(sess, "system", f"远程大模型不可用，已由本地小模型接管: {results[1]}")
                await self.broadcast({"type": "engine", "remote": "fallback", "local": "active"})

        # 合并两路工具调用：本地优先（低延迟确定性），远程去重后追加
        tool_calls: list[dict[str, Any]] = []
        seen: set[str] = set()
        for res in (local_res, remote_res):
            for call in (res.get("tool_calls") or []):
                name = str(call.get("name", ""))
                if not name:
                    continue
                args = call.get("arguments") or {}
                # 双引擎并行时同一意图会各出一次调用：按工具名去重（本地优先、低延迟）。
                # 定时任务特例：同一时刻只建一个，不同时刻的多个提醒仍可保留。
                if name == "schedule_timer":
                    try:
                        key = f"{name}:{int(float(args.get('seconds', 0)))}"
                    except (TypeError, ValueError):
                        key = name
                else:
                    key = name
                if key in seen:
                    continue
                seen.add(key)
                tool_calls.append(call)
        # 导航工具内部已分段移动/转向，避免和远程模型同时给出的单次 move/turn 叠加
        if any(c.get("name") == "navigate" for c in tool_calls):
            tool_calls = [c for c in tool_calls if c.get("name") not in ("move", "turn")]
        # 本地优先模式下台词也先取本地小模型，远程只作补充；常规模式仍以远程台词为主
        if prefer_local:
            raw_reply = str(local_res.get("reply") or remote_res.get("reply") or "")
        else:
            raw_reply = str(remote_res.get("reply") or local_res.get("reply") or "")
        reply = sanitize_reply(raw_reply)
        if raw_reply and not reply:
            self._log(sess, "system", "远程回复疑似代码/异常文本，已丢弃")
        # 台词一确定就预热合成，与后面的工具执行/状态广播并行（第 47 章）
        self.prefetch_tts(sess, reply)

        mood = infer_mood(text, tool_calls) or infer_mood(reply) or "happy"
        sess.mood = mood
        sess.push(Command(type="mood", mood=mood))

        action_notes: list[str] = []
        quiet_nav = bool(self.audio_cfg.get("quiet_navigation_note", True))
        for call in tool_calls:
            name = str(call.get("name", ""))
            note = await self.execute_tool(sess, name, dict(call.get("arguments") or {}))
            # 导航结果已进 transcript 与 navigation 广播；远程模型已有台词时不再把
            # 「往后走了N步」拼进播报，避免动作完成后还要多念一长串才结束。
            if name == "navigate" and reply and quiet_nav:
                continue
            if note:
                action_notes.append(note)

        if any(c.get("name") == "describe_scene" for c in tool_calls) and sess.last_scene:
            scene = sess.last_scene
            if not reply:
                reply = scene
            elif scene not in reply and not (len(scene) > 12 and scene[:12] in reply):
                # 远程大模型有时已经把场景描述写进回复，避免同一句念两遍
                reply = f"{reply} {scene}"
        if action_notes and not any(c.get("name") == "stop" for c in tool_calls):
            reply = sanitize_reply((reply + " " + "；".join(action_notes)).strip())
        if not reply:
            reply = self._fallback_line(tool_calls) or "好～"
        sess.last_reply = reply
        sess.history.append({"role": "assistant", "content": reply})
        self._remember_turn(sess, "assistant", reply)
        engine_tag = ("local-first" if prefer_local and not remote_res else
                      ("local-first+remote" if prefer_local else
                       ("local+remote" if remote_res else "local")))
        self._log(sess, "assistant", reply, {"tools": tool_calls, "engine": engine_tag})
        # capture_and_recognize 的结果由 /api/vision_result 异步播报，不在这里重复说
        if not any(c.get("name") == "capture_and_recognize" for c in tool_calls):
            self.speak_async(sess, reply, mood=mood)
            # 动作/推理一结束就回到交流态，不等在线 TTS 合成；台词在后台补播，
            # 用户此时开口会直接打断旧台词，实现「退后完成即可继续说话」。
            self._display(sess, "IDLE", "", mood)
        else:
            await self.broadcast({"type": "state", "device_id": sess.device_id, **sess.public(self.safe)})
        return {"ok": True, "reply": reply, "tools": tool_calls, "state": sess.state,
                "mood": mood, "engine": engine_tag}

    @staticmethod
    def _fallback_line(calls: list[dict[str, Any]]) -> str:
        """远程大模型只给工具调用、没给台词时，由本地小模型补一句拟人化短句。"""
        lines = {
            "move": "我走啦～", "turn": "转个身～", "head": "点点头～",
            "stop": "好，停下！", "set_mood": "看我的表情～",
            "capture_and_recognize": "让我用本地小模型认一下～",
            "describe_scene": "我来看看～", "listen": "我在听～",
            "schedule_timer": "记下啦～", "find_color": "我帮你找找～",
            "follow_color": "我追过去看看～",
            "navigate": "我走啦～", "scan_front": "我看看前面～",
            "focus_scan": "我调调焦距～", "gesture": "看我的动作～",
        }
        for call in calls:
            name = str(call.get("name", ""))
            if name == "set_mood" and str((call.get("arguments") or {}).get("mood")) == "silly":
                return "看我的鬼脸～"
            if name in lines:
                return lines[name]
        return ""

    @staticmethod
    def _is_vision_question(text: str) -> bool:
        t = text.strip()
        holding = ("手里", "手上", "拿着", "举着", "手上拿", "手里拿")
        pointing = ("这是什么", "这是啥", "认一下", "认一认", "识别一下")
        return any(k in t for k in holding) or any(k in t for k in pointing)

    # ── 多元素材展示 ────────────────────────────────────────────
    async def show_media(self, sess: DeviceSession, query: str,
                         media_type: str = "image") -> dict[str, Any]:
        """按主题取素材并下发屏幕展示命令，设备端按 duration_ms 自动关闭。"""
        q = (query or "").strip()
        if not q:
            return {"ok": False, "note": "想看什么呀？"}
        item = await self.media.fetch(q)
        self._log(sess, "system", "素材检索", item if item.get("ok") else {"query": q, "msg": item.get("msg")})
        if not item.get("ok"):
            await self.broadcast({"type": "media", "device_id": sess.device_id,
                                  "ok": False, "query": q, "msg": item.get("msg", "")})
            return {"ok": False, "note": "这个我没找到图", "item": item}
        dur_ms = int(float(self.media.duration_s) * 1000)
        self._display(sess, "ACTING", f"给你看{q}～", "curious")
        sess.push(Command(type="show_media", media_type=media_type,
                          url=item["url"], duration_ms=dur_ms,
                          title=q, text=f"{q} · {item.get('title') or q}"))
        await self.broadcast({"type": "media", "device_id": sess.device_id,
                              **{k: v for k, v in item.items() if k != "bytes"}})
        return {"ok": True, "note": f"我找了张{q}的图给你看～", "item": item}

    # ── 拟人动作（头部舵机 + 左右轮，无物理手臂）────────────────
    def _cancel_gesture(self, sess: DeviceSession) -> None:
        """新指令或急停到来时取消尚未播完的动作序列。"""
        task = self._gesture_tasks.pop(sess.device_id, None)
        if task and not task.done():
            task.cancel()

    async def _perform_gesture(self, sess: DeviceSession, name: str) -> None:
        """后台串行播放动作序列：不占用 handle_text，麦克风始终保持可交流。"""
        seq = GESTURES.get(name, [])
        done = 0
        try:
            for action, params in seq:
                if action == "head":
                    res = await self.safe.head(*params)
                elif action == "turn":
                    res = await self.safe.turn(*params)
                else:
                    res = await self.safe.move(*params)
                if not res.ok:
                    self._log(sess, "system", f"拟人动作中止: {res.msg}",
                              {"gesture": name, "action": action})
                    break
                done += 1
                await asyncio.sleep(0.05)  # 让出事件循环，急停/新指令可及时插入
        except asyncio.CancelledError:
            self._log(sess, "system", "拟人动作被打断", {"gesture": name, "done": done})
            return
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"拟人动作异常: {exc}", {"gesture": name})
        self._log(sess, "system", "拟人动作完成",
                  {"gesture": name, "steps": done, "total": len(seq)})
        await self.broadcast({"type": "gesture_done", "device_id": sess.device_id,
                              "gesture": name, "steps": done, "total": len(seq)})

    # ── 工具执行 ────────────────────────────────────────────────
    async def execute_tool(self, sess: DeviceSession, name: str, args: dict[str, Any]) -> str:
        if name == "stop":
            await self.emergency_stop(sess, "工具急停")
            return "已停下"
        if name == "move":
            res = await self.safe.move(float(args.get("dist", 30)), float(args.get("speed", 8)))
            if not res.ok:
                self._log(sess, "system", f"移动未执行: {res.msg}")  # 原始异常只进日志，不进台词
            return "" if res.ok else "这一步没动成"
        if name == "turn":
            res = await self.safe.turn(float(args.get("angle", 90)), float(args.get("speed", 60)))
            if not res.ok:
                self._log(sess, "system", f"转向未执行: {res.msg}")
            return "" if res.ok else "没转成"
        if name == "head":
            res = await self.safe.head(float(args.get("angle", 0)))
            if not res.ok:
                self._log(sess, "system", f"头部动作未执行: {res.msg}")
            return "" if res.ok else "头没动成"
        if name == "gesture":
            g = str(args.get("name") or args.get("gesture") or "").strip().lower()
            if g not in GESTURES:
                g = "greet"
            self._cancel_gesture(sess)
            self._gesture_tasks[sess.device_id] = asyncio.create_task(
                self._perform_gesture(sess, g))
            self._log(sess, "system", "拟人动作开始",
                      {"gesture": g, "zh": GESTURE_ZH[g], "steps": len(GESTURES[g]),
                       "note": "头部舵机+左右轮组合，无物理手臂"})
            await self.broadcast({"type": "gesture", "device_id": sess.device_id,
                                  "gesture": g, "zh": GESTURE_ZH[g],
                                  "steps": len(GESTURES[g])})
            return ""
        if name == "set_mood":
            mood = str(args.get("mood", "happy"))
            sess.mood = mood
            sess.push(Command(type="mood", mood=mood))
            return ""
        if name == "capture_and_recognize":
            self._display(sess, "LOOKING", "让我用本地小模型认一下…", "focused")
            sess.focus_retried = False
            sess.push(Command(type="classify", frames=int(args.get("frames", 3))))
            return ""
        if name == "navigate":
            summary = await self.navigator.travel(
                sess,
                direction=str(args.get("direction", "forward")),
                steps=int(args.get("steps", 0) or 0),
                until_obstacle=bool(args.get("until_obstacle", False)),
                avoid=bool(args.get("avoid", True)),
            )
            self._log(sess, "system", "导航结果", summary)
            await self.broadcast({"type": "navigation", "device_id": sess.device_id, **summary})
            if not summary.get("ok"):
                return "这一步没动成"
            return self.navigator.note(summary, self.navigator.step_cm())
        if name == "scan_front":
            front = await self.navigator.check_front(sess)
            self._log(sess, "system", "前方扫描", front)
            if not front.get("obstacle"):
                return "前面没东西，可以走"
            return f"前面{front.get('bearing', '正前方')}有{front.get('label', '东西')}，我先停下"
        if name == "focus_scan":
            result = await self.navigator.auto_focus(sess)
            self._log(sess, "system", "手动聚焦", result)
            return "调好焦距啦" if result.get("improved") else "焦距已经很清楚了"
        if name == "show_media":
            r = await self.show_media(sess, str(args.get("query", "")),
                                      str(args.get("media_type", "image")))
            return r["note"]
        if name == "listen":
            sess.wake_until = time.time() + 10.0
            self._display(sess, "LISTENING", "我在听…", "curious")
            return ""
        if name == "schedule_timer":
            if not self.trigger_cfg.get("timer", True):
                return "定时触发当前被关闭了"
            sec = float(args.get("seconds", 60))
            t = self.scheduler.schedule(str(args.get("text", "时间到了")), sec, sess.device_id)
            self._log(sess, "system", f"已设定定时任务: {t.text} ({int(sec)}秒后)")
            await self.broadcast({"type": "trigger", "trigger": "timer_scheduled",
                                  "device_id": sess.device_id, "text": t.text,
                                  "seconds": sec})
            return f"好，{int(sec // 60) if sec >= 60 else int(sec)}{'分钟' if sec >= 60 else '秒'}后提醒你"
        if name == "describe_scene":
            # 描述统一由 handle_text 的 sess.last_scene 拼接，这里再返回一次会重复且
            # 叠加后超过 sanitize_reply 的 90 字上限，整句台词会被吞掉。
            await self.describe_scene(sess)
            return ""
        if name == "find_color":
            color = str(args.get("color", "red"))
            sess.push(Command(type="camera_release"))
            await asyncio.sleep(0.6)
            try:
                res = await self.safe.detect(color)
            finally:
                sess.push(Command(type="camera_resume"))
            if not res.ok:
                return f"颜色检测未执行：{res.msg}"
            info = local_vision(sess.latest_frame) if sess.latest_frame else {}
            info.pop("gray", None)
            colors = info.get("colors") or {}
            c = colors.get(color)
            zh = {"red": "红色", "green": "绿色", "blue": "蓝色"}.get(color, color)
            return f"{zh}目标在{c['bearing']}" if c else f"没有看到明显的{zh}目标"
        if name == "follow_color":
            color = str(args.get("color", "red"))
            res = await self.safe.goto(color)
            return "" if res.ok else f"视觉追踪未执行：{res.msg}"
        return f"未知动作：{name}"

    async def describe_scene(self, sess: DeviceSession, question: str = "") -> str:
        if not sess.latest_frame:
            return "摄像头还没有画面，请稍等一下。"
        result = await self.vlm.describe(sess.latest_frame, question or SCENE_PROMPT)
        desc = str(result.get("description") or "暂时看不清。")
        sess.last_scene = desc
        self._log(sess, "vision", desc)
        await self.broadcast({"type": "vision", "device_id": sess.device_id, "description": desc})
        return desc

    def speak_async(self, sess: DeviceSession, text: str, mood: str = "") -> None:
        """后台合成并播报：对话/动作一结束就立刻释放 _busy，恢复交流。

        在线 Edge TTS 在国内网络下常要 5~10 秒，原先 handle_text 会一直 await 它，
        _busy 不释放导致这段时间麦克风 PCM 被整段丢弃。现在合成在后台进行，
        期间用户开口（turn_id 变化）就丢弃这句过期台词，不再抢话。
        """
        gen = sess.turn_id
        if sess.speak_task is not None and not sess.speak_task.done():
            sess.speak_task.cancel()

        async def job() -> None:
            # 与 prefetch 复用同一次合成，避免两次任务在单 worker 线程池里排队
            if (sess.prefetch_task is not None and not sess.prefetch_task.done()
                    and sess.prefetch_text == text):
                try:
                    await sess.prefetch_task
                except asyncio.CancelledError:
                    return
                except Exception:
                    pass
            try:
                wav = await self.tts.synthesize(text)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                self._log(sess, "system", f"TTS 失败，降级为提示音: {exc}")
                wav = mock_tts_wav(text)
            if sess.turn_id != gen or sess.vad.speaking:
                return  # 新一轮输入已开始，旧台词作废
            await self._deliver_speech(sess, text, mood, wav)

        sess.speak_task = asyncio.create_task(job())

    def prefetch_tts(self, sess: DeviceSession, text: str) -> None:
        """台词一确定就后台预热合成，与工具执行/状态广播并行，缩短首字延迟。"""
        if not text or sess.prefetch_task is not None and not sess.prefetch_task.done():
            return
        sess.prefetch_text = text

        async def job() -> None:
            try:
                await self.tts.synthesize(text)
            except asyncio.CancelledError:
                pass
            except Exception:
                pass

        sess.prefetch_task = asyncio.create_task(job())

    async def speak(self, sess: DeviceSession, text: str, mood: str = "") -> None:
        """同步播报（主动触发、视觉识别结果等用），行为保持兼容。"""
        try:
            wav = await self.tts.synthesize(text)
        except Exception as exc:  # noqa: BLE001
            self._log(sess, "system", f"TTS 失败，降级为提示音: {exc}")
            wav = mock_tts_wav(text)
        await self._deliver_speech(sess, text, mood, wav)

    async def _deliver_speech(self, sess: DeviceSession, text: str,
                              mood: str, wav: bytes) -> None:
        m = mood or sess.mood or "happy"
        sess.state = "SPEAKING"
        sess.mood = m
        sess.push(Command(type="mood", mood=m))
        sess.push(Command(type="display", state="SPEAKING", text=text[:40], mood=m))
        fname = f"tts_{uuid.uuid4().hex[:12]}.wav"
        (self.media_dir / fname).write_bytes(wav)
        files = sorted(self.media_dir.glob("tts_*.wav"), key=lambda p: p.stat().st_mtime)
        for old in files[:-40]:
            old.unlink(missing_ok=True)
        speak_id = uuid.uuid4().hex[:12]
        sess.last_speak_id = speak_id
        # 在线 TTS 离线时回落的是提示音（不含语义），让设备端用内置 Piper 朗读文本
        local_tts = bool(getattr(self.tts, "offline", False))
        sess.push(Command(type="speak", audio_url=f"/media/{fname}", speak_id=speak_id,
                          text=text, mood=m, local_tts=local_tts))
        # 播放时长按 WAV 头里的真实采样率算：本地 VITS 是 22050Hz，沿用 16000Hz 的
        # (字节数-44)/32000 会高估 38%，播完后还继续屏蔽麦克风，表现为「下一句接不上」。
        # 这里只作 play_done 事件丢失时的兜底，设备端播完会立刻上报提前解除屏蔽。
        try:
            pcm, rate, channels = wav_to_pcm16(wav)
            duration = len(pcm) / max(1, rate * 2 * channels)
        except Exception:
            duration = (len(wav) - 44) / 32000.0
        sess.mute_until = time.time() + max(0.5, duration) + self._echo_tail()
        await self.broadcast({"type": "state", "device_id": sess.device_id, **sess.public(self.safe)})

    def _remote_budget(self) -> float:
        """本地优先模式下允许等待远程大模型的预算（秒），超时即放弃，不阻塞本地应答。"""
        try:
            return max(0.1, min(10.0, float(self.audio_cfg.get("remote_budget_s", 1.0))))
        except (TypeError, ValueError):
            return 1.0

    def _echo_tail(self) -> float:
        """播完后的回声衰减尾巴（秒），可经 /api/settings 热更新。"""
        try:
            return max(0.0, min(2.0, float(self.audio_cfg.get("echo_tail_s", 0.25))))
        except (TypeError, ValueError):
            return 0.25

    async def emergency_stop(self, sess: DeviceSession, reason: str = "手动急停") -> dict[str, Any]:
        async with self._executor_lock:
            self._cancel_gesture(sess)
            res = await self.safe.stop()
            sess.vad.reset()
            sess.push(Command(type="stop_audio"))
            self._display(sess, "IDLE", "已停下", "surprised")
            self._log(sess, "system", f"{reason}: ok={res.ok}")
            await self.broadcast({"type": "state", "device_id": sess.device_id, **sess.public(self.safe)})
            return {"ok": True, "stop": res.ok, "reason": reason}

    async def manual_action(self, device_id: str, action: str, **kwargs: Any) -> dict[str, Any]:
        sess = self.get_session(device_id)
        if action == "stop":
            return await self.emergency_stop(sess, "控制台急停")
        if action == "speak":
            await self.speak(sess, str(kwargs.get("text", "")), str(kwargs.get("mood", "")))
            return {"ok": True}
        if action == "ask":
            return await self.handle_text(sess, str(kwargs.get("text", "")))
        if action == "mood":
            m = str(kwargs.get("mood", "happy"))
            sess.mood = m
            sess.push(Command(type="mood", mood=m))
            return {"ok": True, "mood": m}
        if action == "gesture":
            g = str(kwargs.get("name") or kwargs.get("gesture") or "greet").lower()
            if g not in GESTURES:
                return {"ok": False, "msg": f"未知动作: {g}", "available": list(GESTURES)}
            await self.execute_tool(sess, "gesture", {"name": g})
            return {"ok": True, "gesture": g, "steps": len(GESTURES[g]),
                    "hardware": "头部舵机 + 左右轮（无物理手臂）"}
        if action == "look":
            desc = await self.describe_scene(sess, str(kwargs.get("question", "")))
            await self.speak(sess, desc)
            return {"ok": True, "description": desc}
        if action in ("classify", "recognize", "capture_and_recognize"):
            sess.push(Command(type="classify", frames=int(kwargs.get("frames", 3))))
            return {"ok": True, "note": "已下发端侧识别命令"}
        if action in ("show_media", "show_image", "media"):
            r = await self.show_media(sess, str(kwargs.get("query") or kwargs.get("text") or ""),
                                      str(kwargs.get("media_type", "image")))
            return {"ok": r["ok"], "note": r["note"], "media": self.media.last}
        if action in ("navigate", "nav"):
            self.safe.actions_executed = 0
            return await self.navigator.travel(
                sess, direction=str(kwargs.get("direction", "forward")),
                steps=int(kwargs.get("steps", 0) or 0),
                until_obstacle=bool(kwargs.get("until_obstacle", False)),
                avoid=bool(kwargs.get("avoid", True)))
        if action in ("scan_front", "obstacle_scan"):
            return await self.navigator.check_front(sess)
        if action == "focus_scan":
            return await self.navigator.auto_focus(sess)
        fn = getattr(self.safe, action, None)
        if fn is None:
            return {"ok": False, "msg": f"未知动作: {action}"}
        res = await fn(**kwargs)
        return {"ok": res.ok, "action": action, "params": res.params, "msg": res.msg, "blocked": res.blocked}

    # ── 定时器触发 ──────────────────────────────────────────────
    async def _on_timer_fire(self, timer: Timer) -> None:
        sess = self.get_session(timer.device_id)
        text = f"时间到啦～{timer.text}"
        self._log(sess, "trigger", f"定时任务触发: {timer.text}")
        await self.broadcast({"type": "trigger", "trigger": "timer_fired",
                              "device_id": timer.device_id, "text": text})
        await self.speak(sess, text, mood="excited")

    def llm_offline(self) -> bool:
        """远程大模型自身是否处于故障冷却；与在线 TTS 状态独立。"""
        return time.time() < self._llm_offline_until

    def _mark_llm_offline(self) -> None:
        if not self.llm_offline():
            print("[小方头大脑] 远程大模型不可用，进入 30s 本地应答冷却", flush=True)
        self._llm_offline_until = time.time() + 30.0

    def offline_mode(self) -> bool:
        """在线链路是否存在降级：远程大模型不可用或在线语音合成不可用。"""
        return self.llm_offline() or bool(getattr(self.tts, "offline", False))

    # ── 配置与能力 ──────────────────────────────────────────────
    def capabilities(self) -> dict[str, Any]:
        return {
            "ok": True,
            "engine": "本地小模型 + 远程大模型 并行" if isinstance(self.llm, OpenAILLM) else "本地小模型（远程未启用）",
            "llm": f"{type(self.llm).__name__}:{getattr(self.llm, 'model', '')}",
            "local_model": "MockLLM 意图引擎 + EfficientDet-Lite0 端侧视觉",
            "capabilities": CAPABILITIES,
            "gestures": list(self.gestures),
            "triggers": self.trigger_cfg,
            "prefer_local": bool(self.audio_cfg.get("prefer_local", True)),
            "remote_budget_s": self._remote_budget(),
            "offline_mode": self.offline_mode(),
        }

    def apply_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        """配置面板保存时热更新远程大模型与触发器，无需重启大脑。"""
        self.runtime.update(payload)
        # 远程大模型
        enabled = bool(payload.get("remote_llm_enabled", isinstance(self.llm, OpenAILLM)))
        if enabled:
            cfg = {
                "type": "openai",
                "api_base": str(payload.get("llm_api_base") or "https://api.deepseek.com"),
                # 只改唤醒词/门控等单字段时，绝不能用空值覆盖已配置的 API 密钥
                "api_key": str(payload.get("llm_api_key") or getattr(self.llm, "api_key", "") or ""),
                "model": str(payload.get("llm_model") or "deepseek-flash"),
                "temperature": 0.3,
            }
            if cfg["api_key"]:
                if isinstance(self.llm, OpenAILLM):
                    self.llm.update(cfg)
                else:
                    self.llm = OpenAILLM(cfg, self.persona)
            elif isinstance(self.llm, OpenAILLM):
                self.llm = MockLLM()
        else:
            self.llm = MockLLM()
        # 触发器开关
        for key, json_key in (("wake_word", "trigger_wake"), ("proximity", "trigger_proximity"),
                              ("timer", "trigger_timer"), ("remote_llm", "remote_llm_enabled"),
                              ("local_model", "local_model_enabled")):
            if json_key in payload:
                self.trigger_cfg[key] = bool(payload[json_key])
        # 麦克风/VAD 相关热更新
        if "require_wake_word" in payload:
            self.audio_cfg["require_wake_word"] = bool(payload["require_wake_word"])
            self.audio_stats["require_wake_word"] = bool(payload["require_wake_word"])
        if "vad_energy_threshold" in payload:
            val = float(payload["vad_energy_threshold"])
            self.audio_cfg["vad_energy_threshold"] = val
            self.audio_stats["vad_threshold"] = val
            for s in self.sessions.values():
                s.vad.threshold = val
        if "wake_window_s" in payload:
            val = float(payload["wake_window_s"])
            self.audio_cfg["wake_window_s"] = max(2.0, min(60.0, val))
            self.audio_stats["wake_window_s"] = self.audio_cfg["wake_window_s"]
        if "echo_tail_s" in payload:
            try:
                self.audio_cfg["echo_tail_s"] = max(0.0, min(2.0, float(payload["echo_tail_s"])))
            except (TypeError, ValueError):
                pass
            self.audio_stats["echo_tail_s"] = self._echo_tail()
        if "quiet_navigation_note" in payload:
            self.audio_cfg["quiet_navigation_note"] = bool(payload["quiet_navigation_note"])
        # 断线/离线时语音优先本地大模型；远程只在短预算内补充
        if "prefer_local" in payload:
            self.audio_cfg["prefer_local"] = bool(payload["prefer_local"])
            self.audio_stats["prefer_local"] = self.audio_cfg["prefer_local"]
        if "remote_budget_s" in payload:
            try:
                self.audio_cfg["remote_budget_s"] = max(0.1, min(10.0, float(payload["remote_budget_s"])))
            except (TypeError, ValueError):
                pass
            self.audio_stats["remote_budget_s"] = self._remote_budget()
        # 导航步长热更新：一秒一步（step_s）、实测步长覆盖（step_cm）、名义速度（speed_cm_s）
        nav_changed = False
        for key in ("step_s", "speed_cm_s"):
            if key in payload:
                try:
                    self.navigator.cfg[key] = float(payload[key])
                    nav_changed = True
                except (TypeError, ValueError):
                    pass
        if "step_cm" in payload:
            try:
                val = float(payload["step_cm"])
            except (TypeError, ValueError):
                val = 0.0
            if val > 0:
                self.navigator.cfg["step_cm"] = val
            else:  # 0 / 空 = 回到按「一秒一步」自动换算
                self.navigator.cfg.pop("step_cm", None)
            nav_changed = True
            # 现场标定值写进长期记忆，重启后大模型仍知道真实步长
            try:
                self.memory.save_fact("xiaofangtou-01", "step_cm",
                                      (f"{val:g} 厘米/步" if val > 0 else "一秒一步自动换算"),
                                      "已标定的步长")
            except Exception:  # noqa: BLE001
                pass
        word = str(payload.get("wake_word") or "小方头")
        self.wake_word = word
        self.trigger_cfg["wake_word_text"] = word
        self.audio_stats["wake_word"] = word
        words = list(self.audio_cfg.get("wake_words", []))
        if word and word not in words:
            words.append(word)
            self.audio_cfg["wake_words"] = words
        # 同步写入 config.yaml（保留一份备份）
        try:
            import yaml
            path = self.cfg.config_path
            if path.exists() and not (path.parent / "config.yaml.bak").exists():
                (path.parent / "config.yaml.bak").write_bytes(path.read_bytes())
            raw = dict(self.cfg.raw)
            raw.setdefault("providers", {}).setdefault("llm", {}).update({
                "type": "openai" if isinstance(self.llm, OpenAILLM) else "mock",
                "api_base": getattr(self.llm, "api_base", "https://api.deepseek.com"),
                "api_key": getattr(self.llm, "api_key", ""),
                "model": getattr(self.llm, "model", "deepseek-flash"),
            })
            raw["triggers"] = dict(self.trigger_cfg)
            raw["audio"] = dict(self.audio_cfg)
            if nav_changed:
                raw["navigation"] = dict(self.navigator.cfg)
            path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            return {"ok": True, "warning": f"配置未落盘: {exc}", **self.capabilities()}
        return {"ok": True, **self.capabilities()}

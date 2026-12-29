"""长期记忆与用户画像（第 32 章）。

SQLite 持久化，PC 大脑重启/设备重连都不丢：
- turns      逐轮对话，启动时回填 sess.history，让上下文跨重启连续
- facts      用户画像与事实（称呼、喜好、标定值、最近看到的物体）
- summaries  每 20 轮压缩一次的旧对话要点，避免上下文无限增长
- vision     云端开放词表识别结果，兼作端侧 COCO 误判的别名/兜底表

事实抽取是规则式的（零延迟、不额外调用云端），云端视觉结果由 state 层显式回填。
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "deploy" / "memory" / "xft_memory.db"

# (正则, 事实键, 展示标签)。只抽高置信度的显式自述，不做猜测式画像。
FACT_PATTERNS: list[tuple[str, str, str]] = [
    (r"(?:我叫|我的名字是|叫我|喊我)\s*([\u4e00-\u9fa5A-Za-z0-9]{1,8})(?:[，,。!！\s]|$)",
     "user_name", "用户称呼"),
    (r"我(?:最喜欢|喜欢|最爱|爱)\s*([\u4e00-\u9fa5A-Za-z0-9]{1,12})", "likes", "喜好"),
    (r"我(?:讨厌|不喜欢|怕)\s*([\u4e00-\u9fa5A-Za-z0-9]{1,12})", "dislikes", "不喜欢"),
    (r"(?:记住|记一下|别忘了我)\s*([\u4e00-\u9fa5A-Za-z0-9，,、\s]{2,30})", "note", "备忘"),
]
# 覆盖式单值事实：新值替换旧值，避免「最近看到的物体」越积越多
SINGLE_KEYS = {"user_name", "last_object", "last_scene_object", "step_cm"}


class MemoryStore:
    def __init__(self, db_path: str | Path | None = None):
        # 显式配置优先；测试可通过 XFT_MEMORY_DB 隔离到临时库，避免污染真实记忆
        self.path = Path(db_path or os.environ.get("XFT_MEMORY_DB") or DEFAULT_DB)
        if not self.path.is_absolute():
            self.path = ROOT / self.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL, role TEXT NOT NULL,
                    content TEXT NOT NULL, ts REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_turns_dev ON turns(device_id, id);
                CREATE TABLE IF NOT EXISTS facts (
                    device_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                    label TEXT NOT NULL, ts REAL NOT NULL,
                    PRIMARY KEY(device_id, key, value));
                CREATE TABLE IF NOT EXISTS summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_sum_dev ON summaries(device_id, id);
                CREATE TABLE IF NOT EXISTS vision (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL, label TEXT NOT NULL,
                    object_name TEXT NOT NULL, detail TEXT NOT NULL, ts REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_vision_dev ON vision(device_id, id);
                """
            )

    # ── 逐轮对话 ────────────────────────────────────────────────
    def record_turn(self, device_id: str, role: str, content: str) -> None:
        text = (content or "").strip()
        if not text:
            return
        with self._conn() as c:
            c.execute("INSERT INTO turns(device_id,role,content,ts) VALUES(?,?,?,?)",
                      (device_id, role, text[:2000], time.time()))
        self.maybe_summarize(device_id)

    def recent_turns(self, device_id: str, limit: int = 16) -> list[dict[str, str]]:
        with self._conn() as c:
            rows = c.execute("SELECT role,content FROM turns WHERE device_id=? "
                             "ORDER BY id DESC LIMIT ?", (device_id, limit)).fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    def maybe_summarize(self, device_id: str, every: int = 20, window: int = 20) -> None:
        """每 20 轮把更早的一批用户话语压成一条要点，只用于提示词补充，不删原始记录。"""
        with self._conn() as c:
            total = c.execute("SELECT COUNT(*) AS n FROM turns WHERE device_id=?",
                              (device_id,)).fetchone()["n"]
            if total == 0 or total % every != 0:
                return
            rows = c.execute("SELECT role,content FROM turns WHERE device_id=? "
                             "ORDER BY id DESC LIMIT ? OFFSET ?",
                             (device_id, window, every)).fetchall()
            if not rows:
                return
            seen: list[str] = []
            for r in rows:
                t = r["content"].strip().replace("\n", " ")[:24]
                if r["role"] == "user" and t and t not in seen:
                    seen.append(t)
                if len(seen) >= 4:
                    break
            if not seen:
                return
            content = "之前聊过：" + "；".join(seen)
            last = c.execute("SELECT content FROM summaries WHERE device_id=? ORDER BY id DESC LIMIT 1",
                             (device_id,)).fetchone()
            if last and last["content"] == content:
                return
            c.execute("INSERT INTO summaries(device_id,content,ts) VALUES(?,?,?)",
                      (device_id, content, time.time()))
            c.execute("DELETE FROM summaries WHERE device_id=? AND id NOT IN "
                      "(SELECT id FROM summaries WHERE device_id=? ORDER BY id DESC LIMIT 6)",
                      (device_id, device_id))

    # ── 用户画像 / 事实 ──────────────────────────────────────────
    # 疑问/反问语气不做事实抽取：否则「我喜欢什么来着」「你还记得我叫什么吗」
    # 会被抽成 喜好=什么来着 / 用户称呼=什么，反过来污染长期记忆。
    QUESTION_MARKS = ("?", "？", "吗", "呢", "来着", "什么", "啥", "谁", "哪", "多少")

    @classmethod
    def extract_facts(cls, text: str) -> list[tuple[str, str, str]]:
        src = text or ""
        if any(k in src for k in cls.QUESTION_MARKS):
            return []
        out: list[tuple[str, str, str]] = []
        for pat, key, label in FACT_PATTERNS:
            for m in re.finditer(pat, src):
                val = (m.group(1) or "").strip(" 的，,。!！")
                if 2 <= len(val) <= 30 and not any(q in val for q in cls.QUESTION_MARKS):
                    out.append((key, val, label))
        return out

    def save_fact(self, device_id: str, key: str, value: str, label: str = "") -> None:
        val = (value or "").strip()
        if not val:
            return
        with self._conn() as c:
            if key in SINGLE_KEYS:
                c.execute("DELETE FROM facts WHERE device_id=? AND key=?", (device_id, key))
            c.execute("INSERT OR REPLACE INTO facts(device_id,key,value,label,ts) VALUES(?,?,?,?,?)",
                      (device_id, key, val[:200], label or key, time.time()))

    def facts(self, device_id: str, limit: int = 12) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT key,value,label,ts FROM facts WHERE device_id=? "
                             "ORDER BY ts DESC LIMIT ?", (device_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def forget(self, device_id: str, key: str = "", value: str = "") -> int:
        with self._conn() as c:
            if key and value:
                cur = c.execute("DELETE FROM facts WHERE device_id=? AND key=? AND value=?",
                                (device_id, key, value))
            elif key:
                cur = c.execute("DELETE FROM facts WHERE device_id=? AND key=?", (device_id, key))
            else:
                cur = c.execute("DELETE FROM facts WHERE device_id=?", (device_id,))
            return cur.rowcount

    # ── 云端开放词表视觉结果 / 别名 ──────────────────────────────
    def record_vision(self, device_id: str, label: str, object_name: str, detail: str = "") -> None:
        if not object_name:
            return
        with self._conn() as c:
            c.execute("INSERT INTO vision(device_id,label,object_name,detail,ts) VALUES(?,?,?,?,?)",
                      (device_id, label or "", object_name, (detail or "")[:200], time.time()))
            c.execute("DELETE FROM vision WHERE device_id=? AND id NOT IN "
                      "(SELECT id FROM vision WHERE device_id=? ORDER BY id DESC LIMIT 40)",
                      (device_id, device_id))

    def alias_for(self, device_id: str, label: str, max_age_s: float = 600) -> str:
        """端侧 COCO 标签最近被云端开放识别纠正成的名称（用于自信误判兜底）。"""
        if not label:
            return ""
        with self._conn() as c:
            rows = c.execute("SELECT object_name FROM vision WHERE device_id=? AND label=? "
                             "AND ts>? ORDER BY id DESC LIMIT 3",
                             (device_id, label, time.time() - max_age_s)).fetchall()
        names = [r["object_name"] for r in rows]
        return names[0] if len(names) >= 2 and len(set(names)) == 1 else ""

    def recent_object(self, device_id: str, max_age_s: float = 600) -> tuple[str, str]:
        with self._conn() as c:
            r = c.execute("SELECT object_name,detail FROM vision WHERE device_id=? AND ts>? "
                          "ORDER BY id DESC LIMIT 1",
                          (device_id, time.time() - max_age_s)).fetchone()
        return (r["object_name"], r["detail"]) if r else ("", "")

    def vision_history(self, device_id: str, limit: int = 8) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT label,object_name,detail,ts FROM vision WHERE device_id=? "
                             "ORDER BY id DESC LIMIT ?", (device_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # ── 提示词上下文 ────────────────────────────────────────────
    def context(self, device_id: str, max_chars: int = 420) -> str:
        """拼成一条 system 消息插进 LLM 上下文；长度受限，避免 token 膨胀。"""
        lines: list[str] = ["【长期记忆（跨重启保留）】"]
        for f in self.facts(device_id):
            lines.append(f"- {f['label']}：{f['value']}")
        with self._conn() as c:
            rows = c.execute("SELECT content FROM summaries WHERE device_id=? "
                             "ORDER BY id DESC LIMIT 2", (device_id,)).fetchall()
        for r in reversed(rows):
            lines.append(f"- {r['content']}")
        if len(lines) == 1:
            return ""
        text = "\n".join(lines)
        if len(text) > max_chars:
            text = text[:max_chars].rsplit("\n", 1)[0]
        return text + "\n请自然地记住并沿用这些信息，不要生硬复述。"

    def summaries(self, device_id: str, limit: int = 6) -> list[dict[str, Any]]:
        with self._conn() as c:
            rows = c.execute("SELECT content,ts FROM summaries WHERE device_id=? "
                             "ORDER BY id DESC LIMIT ?", (device_id, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def stats(self, device_id: str) -> dict[str, Any]:
        with self._conn() as c:
            def n(table: str) -> int:
                return int(c.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE device_id=?",
                                     (device_id,)).fetchone()["n"])
            out = {"db": str(self.path), "turns": n("turns"), "facts": n("facts"),
                   "summaries": n("summaries"), "vision": n("vision")}
        return out

    def reset(self, device_id: str) -> None:
        with self._conn() as c:
            for table in ("turns", "facts", "summaries", "vision"):
                c.execute(f"DELETE FROM {table} WHERE device_id=?", (device_id,))

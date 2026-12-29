"""设备端与大脑之间的数据契约。"""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field

StateName = Literal["IDLE", "LISTENING", "THINKING", "SPEAKING", "ACTING", "ERROR"]


class HelloRequest(BaseModel):
    device_id: str = "xiaofangtou-01"
    model: str = "VB-W-100"
    app_version: str = "1.0.0"
    capabilities: list[str] = Field(default_factory=lambda: ["camera", "mic", "speaker", "screen"])
    battery: int | None = None
    wifi_rssi: int | None = None


class EventRequest(BaseModel):
    device_id: str = "xiaofangtou-01"
    type: str  # button | wake | shake | emergency | battery | error | play_done
    detail: str = ""


class Command(BaseModel):
    type: Literal["speak", "display", "stop_audio", "camera", "config",
                  "classify", "obstacle_scan", "camera_release", "camera_resume",
                  "mood", "trigger", "show_media"]
    audio_url: str | None = None
    speak_id: str | None = None   # 播放完成事件用它配对，避免旧播报的 play_done 打断新一轮交流
    local_tts: bool = False       # 在线 TTS 离线时由设备端 Piper 朗读 text（第 35 章）
    text: str = ""
    state: str | None = None
    enabled: bool | None = None
    fps: float | None = None
    frames: int | None = None
    mood: str | None = None
    # 多元素材展示：image / card / video(预留)，设备端按时长自动关闭
    media_type: str | None = None
    url: str | None = None
    duration_ms: int | None = None
    title: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class CommandResponse(BaseModel):
    ok: bool = True
    device_id: str = "xiaofangtou-01"
    commands: list[Command] = Field(default_factory=list)
    state: str = "IDLE"
    seq: int = 0


class StateResponse(BaseModel):
    ok: bool = True
    state: str
    device_id: str
    last_asr: str = ""
    last_reply: str = ""
    last_scene: str = ""
    queue_pending: int = 0
    session_distance_cm: float = 0.0
    actions_executed: int = 0
    uptime_s: float = 0.0

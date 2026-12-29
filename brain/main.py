"""小方头智能大脑 HTTP/WebSocket 服务入口。"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import settings
from .models import EventRequest, HelloRequest
from .state import RobotBrain, MEDIA_DIR

WEB_DIR = Path(__file__).resolve().parent / "web"
brain: RobotBrain | None = None


def get_brain() -> RobotBrain:
    global brain
    if brain is None:
        brain = RobotBrain(settings)
    return brain


@asynccontextmanager
async def lifespan(_: FastAPI):
    b = get_brain()
    b.scheduler.start()
    ping = await b.driver.ping()
    print(f"[小方头大脑] 机器人驱动={b.mode} ping={ping}")
    yield
    await b.scheduler.stop()
    await b.driver.close()


app = FastAPI(title="小方头智能大脑", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
async def health():
    ping = await get_brain().driver.ping()
    return {"ok": True, "brain": "xiaofangtou-ai", "mode": get_brain().mode,
            "robot": ping, "offline_mode": get_brain().offline_mode(), "ts": time.time()}


@app.post("/api/hello")
async def hello(req: HelloRequest):
    return await get_brain().on_hello(req.model_dump())


@app.post("/api/audio")
async def audio(request: Request, device_id: str = Query("xiaofangtou-01")):
    pcm = await request.body()
    return await get_brain().on_audio(device_id, pcm)


@app.post("/api/frame")
async def frame(request: Request, device_id: str = Query("xiaofangtou-01")):
    jpeg = await request.body()
    return await get_brain().on_frame(device_id, jpeg)


@app.post("/api/vision_result")
async def vision_result(payload: dict[str, Any]):
    return await get_brain().on_vision_result(payload)


@app.post("/api/obstacle_result")
async def obstacle_result(payload: dict[str, Any]):
    return await get_brain().on_obstacle_result(payload)


@app.post("/api/event")
async def event(req: EventRequest):
    return await get_brain().on_event(req.device_id, req.type, req.detail)


@app.get("/api/commands")
async def commands(device_id: str = Query("xiaofangtou-01")):
    return await get_brain().poll_commands(device_id)


@app.get("/api/state")
async def state(device_id: str = Query("xiaofangtou-01")):
    return await get_brain().state_dict(device_id)


@app.post("/api/action")
async def action(payload: dict[str, Any]):
    device_id = str(payload.get("device_id", "xiaofangtou-01"))
    act = str(payload.get("action", ""))
    return await get_brain().manual_action(device_id, act, **{k: v for k, v in payload.items()
                                                              if k not in ("device_id", "action")})


@app.get("/api/config")
async def get_config():
    return {"ok": True, "mode": get_brain().mode, "audio": get_brain().audio_cfg,
            "safety": get_brain().safe.cfg, "vision": settings.section("vision"),
            "providers": {k: {"type": v.get("type"), "model": v.get("model")}
                          for k, v in (settings.raw.get("providers") or {}).items()}}


@app.get("/api/frame/latest")
async def latest_frame():
    """调试用：返回摄像头最近一帧 JPEG，便于现场检查清晰度/取景。"""
    b = get_brain()
    sess = b.get_session("xiaofangtou-01")
    if not sess.latest_frame:
        return Response(status_code=404)
    return Response(content=sess.latest_frame, media_type="image/jpeg")


@app.get("/api/vision_diag")
async def vision_diag():
    """调试用：当前帧清晰度、近障启发式与端侧障碍扫描结果。"""
    from .providers.vlm import frame_metrics, heuristic_obstacle
    b = get_brain()
    sess = b.get_session("xiaofangtou-01")
    if not sess.latest_frame:
        return {"ok": False, "msg": "暂无画面"}
    m = frame_metrics(sess.latest_frame)
    return {"ok": True, "frame_id": sess.frame_id, "metrics": m,
            "heuristic_obstacle": heuristic_obstacle(m),
            "last_obstacle": getattr(sess, "last_obstacle", {}),
            "nav": b.navigator.as_dict() if hasattr(b, "navigator") else {}}


@app.get("/api/audio_stats")
async def audio_stats():
    return {"ok": True, **get_brain().audio_diagnostics()}


@app.get("/api/audio_capture")
async def audio_capture(enable: int = Query(1)):
    """调试用：enable=1 开始抓取，enable=0 结束并返回 WAV。"""
    from .providers.audio_util import pcm16_to_wav
    pcm = get_brain().capture_audio(bool(enable))
    if pcm is None:
        return {"ok": True, "capturing": True}
    return Response(content=pcm16_to_wav(pcm, 16000), media_type="audio/wav")


@app.get("/api/capabilities")
async def capabilities():
    return get_brain().capabilities()


@app.get("/api/settings")
async def get_settings():
    from .providers.llm import OpenAILLM
    b = get_brain()
    llm = b.llm
    return {"ok": True,
            "remote_llm_enabled": isinstance(llm, OpenAILLM),
            "llm_api_base": getattr(llm, "api_base", ""),
            "llm_model": getattr(llm, "model", ""),
            "api_key_set": bool(getattr(llm, "api_key", "")),
            "triggers": b.trigger_cfg, "wake_word": b.wake_word,
            "asr": b.audio_diagnostics(),
            "require_wake_word": bool(b.audio_cfg.get("require_wake_word", True)),
            "wake_window_s": float(b.audio_cfg.get("wake_window_s", 12)),
            "wake_count": int(b.audio_stats.get("wake_count", 0)),
            "echo_tail_s": b._echo_tail(),
            "quiet_navigation_note": bool(b.audio_cfg.get("quiet_navigation_note", True)),
            "play_done_count": int(b.audio_stats.get("play_done_count", 0)),
            "prefer_local": bool(b.audio_cfg.get("prefer_local", True)),
            "remote_budget_s": b._remote_budget(),
            "offline_mode": b.offline_mode(),
            "robot_link": {"host": getattr(b.safe.driver, "base_url", ""),
                           "hosts": getattr(b.safe.driver, "hosts", [])},
            "navigation": {"step_s": b.navigator.step_s(), "step_cm": b.navigator.step_cm(),
                           "speed_cm_s": float(b.navigator.cfg.get("speed_cm_s", 8)),
                           "segment_cm": b.navigator.step_cm()},
            "vlm": {"type": type(b.vlm).__name__, "model": getattr(b.vlm, "model", ""),
                    "cloud_enabled": type(b.vlm).__name__ == "OpenAIVLM"},
            "gestures": {"available": list(b.gestures),
                         "hardware": "头部舵机(-25~23度) + 左右轮电机；无物理左右手臂",
                         "active": [d for d, t in b._gesture_tasks.items() if not t.done()]},
            "memory": b.memory.stats(next(iter(b.sessions), "xiaofangtou-01")),
            "engine": b.capabilities()["engine"]}


@app.post("/api/settings")
async def set_settings(payload: dict[str, Any]):
    return get_brain().apply_settings(payload)


@app.get("/api/triggers")
async def get_triggers():
    b = get_brain()
    return {"ok": True, "triggers": b.trigger_cfg, "wake_word": b.wake_word}


@app.post("/api/triggers")
async def set_triggers(payload: dict[str, Any]):
    b = get_brain()
    b.apply_settings(payload)
    return {"ok": True, "triggers": b.trigger_cfg, "wake_word": b.wake_word}


@app.get("/api/timers")
async def list_timers():
    return {"ok": True, "timers": get_brain().scheduler.list()}


@app.post("/api/timers")
async def create_timer(payload: dict[str, Any]):
    b = get_brain()
    t = b.scheduler.schedule(str(payload.get("text", "时间到了")),
                             float(payload.get("seconds", 60)),
                             str(payload.get("device_id", "xiaofangtou-01")))
    return {"ok": True, "timer": t.public()}


@app.delete("/api/timers/{timer_id}")
async def cancel_timer(timer_id: str):
    return {"ok": get_brain().scheduler.cancel(timer_id)}


@app.get("/api/memory")
async def memory_status(device_id: str = Query("xiaofangtou-01")):
    """长期记忆：用户画像、旧对话要点、云端开放词表识别历史与注入上下文。"""
    m = get_brain().memory
    return {"ok": True, "device_id": device_id, **m.stats(device_id),
            "facts": m.facts(device_id), "summaries": m.summaries(device_id),
            "vision": m.vision_history(device_id), "context": m.context(device_id)}


@app.post("/api/memory")
async def memory_edit(payload: dict[str, Any]):
    """手动管理记忆：set（新增事实）/ forget（删除）/ reset（清空该设备）。"""
    m = get_brain().memory
    dev = str(payload.get("device_id", "xiaofangtou-01"))
    action = str(payload.get("action", "set"))
    if action == "set":
        m.save_fact(dev, str(payload.get("key", "note")),
                    str(payload.get("value", "")), str(payload.get("label", "备忘")))
    elif action == "forget":
        m.forget(dev, str(payload.get("key", "")), str(payload.get("value", "")))
    elif action == "reset":
        m.reset(dev)
    else:
        raise HTTPException(status_code=400, detail="action must be set/forget/reset")
    return {"ok": True, "device_id": dev, "action": action, **m.stats(dev)}


@app.get("/api/media")
async def media_library_status():
    """调试用：多元素材库缓存数量与最近一次检索结果。"""
    return get_brain().media.as_dict()


@app.get("/media/{filename:path}")
async def media(filename: str):
    # 支持音频 (TTS) 与图片/多元素材（后者在 library/ 子目录），按魔数返回正确 MIME
    from .providers.media import guess_media_type
    root = Path(MEDIA_DIR).resolve()
    rel = Path(filename)
    if rel.is_absolute() or ".." in rel.parts:
        raise HTTPException(400, "非法路径")
    path = (root / rel).resolve()
    if not str(path).startswith(str(root)) or not path.is_file():
        raise HTTPException(404, "素材不存在")
    suffix_mime = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".jpg": "image/jpeg",
                   ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
                   ".gif": "image/gif", ".mp4": "video/mp4"}
    with path.open("rb") as f:
        head = f.read(16)
    mime = guess_media_type(head) or suffix_mime.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(str(path), media_type=mime)


@app.get("/", response_class=HTMLResponse)
async def console():
    index = WEB_DIR / "index.html"
    if not index.exists():
        return HTMLResponse("<h1>控制台页面缺失</h1>", status_code=500)
    return HTMLResponse(index.read_text(encoding="utf-8"))


@app.websocket("/ws/console")
async def ws_console(ws: WebSocket):
    await ws.accept()
    b = get_brain()
    q = b.subscribe()
    try:
        await ws.send_text(json.dumps({"type": "state", **await b.state_dict()}, ensure_ascii=False))
        while True:
            # 同时处理客户端下发命令与服务端广播
            recv_task = asyncio.create_task(ws.receive_text())
            send_task = asyncio.create_task(q.get())
            done, pending = await asyncio.wait({recv_task, send_task}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            if send_task in done:
                await ws.send_text(json.dumps(send_task.result(), ensure_ascii=False, default=str))
            if recv_task in done:
                try:
                    msg = json.loads(recv_task.result())
                except json.JSONDecodeError:
                    continue
                if msg.get("type") == "action":
                    res = await b.manual_action(str(msg.get("device_id", "xiaofangtou-01")),
                                                str(msg.get("action", "")),
                                                **{k: v for k, v in msg.items()
                                                   if k not in ("type", "device_id", "action")})
                    await ws.send_text(json.dumps({"type": "action_result", "result": res}, ensure_ascii=False, default=str))
    except WebSocketDisconnect:
        pass
    finally:
        b.unsubscribe(q)


def main() -> None:
    import uvicorn
    host = str(settings.get("server.host", "0.0.0.0"))
    port = int(settings.get("server.port", 8765))
    # 第 47 章：设备每 200ms 上传音频块 + 3fps 摄像头帧，access log 会高频写盘，
    # 与音频/命令请求抢 IO；业务日志仍由 brain.log 保留。
    uvicorn.run("brain.main:app", host=host, port=port, reload=False,
                log_level="info", access_log=False)


if __name__ == "__main__":
    main()

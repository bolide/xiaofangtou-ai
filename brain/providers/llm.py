"""大语言模型：OpenAI 兼容 function-calling / 本地规则引擎（双引擎并行）。"""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from ..config import settings

# ── 小方头完整行为能力清单：既注入系统提示词，也映射为 function-calling 工具 ──
CAPABILITIES: list[dict[str, str]] = [
    {"name": "move", "desc": "听话移动：前后轮子行走（单次≤60cm，速度≤12cm/s）；精确距离用 cm"},
    {"name": "navigate", "desc": "步数化移动：前/后/左/右 1~5 步（一秒一步，1步≈8cm），或一直走到碰到东西；每段自动扫障碍，可停下或绕行"},
    {"name": "scan_front", "desc": "移动中用端侧小模型查看正前方有无障碍物并报告方位"},
    {"name": "focus_scan", "desc": "摄像头画面模糊时等待连续对焦、必要时前后微调找最清晰位置"},
    {"name": "turn", "desc": "原地转向（单次≤180°）"},
    {"name": "head", "desc": "点头/抬头（-25°~23°），配合情绪表达"},
    {"name": "gesture", "desc": "拟人动作编排：点头/摇头/鞠躬/打招呼(模拟挥手)/左右张望/跳舞/转圈；由头部舵机+左右轮组合实现，本机没有可独立活动的左右手臂"},
    {"name": "stop", "desc": "急停，清空动作队列（最高优先级）"},
    {"name": "speak", "desc": "语音说话：中文 TTS 经喇叭播出，脸蛋口型同步"},
    {"name": "listen", "desc": "主动听话：打开麦克风拾音并等待一句话"},
    {"name": "describe_scene", "desc": "摄像头捕获画面并做云端场景理解/描述"},
    {"name": "capture_and_recognize", "desc": "摄像头捕获 + 端侧小模型识别物体（说出手里拿的是什么）"},
    {"name": "find_color", "desc": "视觉检测红/绿/蓝目标方位"},
    {"name": "follow_color", "desc": "视觉追踪指定颜色并走过去"},
    {"name": "set_mood", "desc": "驱动拟人表情（眨眼/鬼脸/开心/疑惑/困/惊讶等）"},
    {"name": "show_media", "desc": "多元素材展示：按主题自动检索图片并在屏幕上全屏展示，默认 4 秒后自动关闭（如『西瓜长什么样』）；也支持文字卡片"},
    {"name": "schedule_timer", "desc": "AI 定时任务：如『20分钟后提醒我饭煮好了』，到点主动播报"},
    {"name": "proximity_trigger", "desc": "物品靠近主动触发：端侧小模型发现物体靠近即主动搭话"},
    {"name": "wake_word", "desc": "麦克风提示词捕获（默认『小方头』）"},
]

CAPABILITY_TEXT = "\n".join(f"- {c['name']}: {c['desc']}" for c in CAPABILITIES)

# ── 拟人动作：本机只有头部舵机 + 左右轮，没有可独立活动的手臂 ──
GESTURE_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("nod", ("点点头", "点头", "点一下头")),
    ("shake", ("摇摇头", "摇头", "晃脑袋", "晃头")),
    ("bow", ("鞠躬", "鞠个躬", "弯腰", "敬个礼", "敬礼")),
    ("greet", ("挥挥手", "挥手", "招手", "打个招呼", "打招呼", "问好")),
    ("look_around", ("左右看看", "左看看右看看", "东张西望", "四处张望",
                     "左右张望", "环顾", "张望一下", "看看四周")),
    ("dance", ("跳个舞", "跳舞", "跳一支舞", "蹦一个", "跳一跳")),
    ("spin", ("转个圈", "转一圈", "原地转圈", "转转圈", "打转", "转圈圈")),
]
GESTURE_REPLY = {
    "nod": "好，点点头～", "shake": "摇摇头，我不知道呢～", "bow": "给你鞠个躬～",
    "greet": "嗨，我在这儿～", "look_around": "我左右瞧瞧～",
    "dance": "看我跳一小段～", "spin": "转个圈圈～",
}


def parse_gesture(text: str) -> tuple[str, dict[str, Any]] | None:
    """本地引擎：把『点点头/挥挥手/跳个舞』解析成 gesture 工具调用。"""
    t = (text or "").strip()
    for name, kws in GESTURE_KEYWORDS:
        if any(k in t for k in kws):
            return GESTURE_REPLY[name], {"name": "gesture", "arguments": {"name": name}}
    return None

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "move",
        "description": "控制小方头前后移动。dist 单位为厘米，正值前进、负值后退；speed 单位厘米/秒。",
        "parameters": {"type": "object", "properties": {
            "dist": {"type": "number", "description": "距离(厘米)，例如 30 或 -20"},
            "speed": {"type": "number", "description": "速度(厘米/秒)，默认 8"},
        }, "required": ["dist"]}}},
    {"type": "function", "function": {
        "name": "navigate",
        "description": "按步数或方向移动，也可一直前进直到碰到障碍物。一秒一步（1步=走1秒，约8厘米），支持1~5步；"
                       "左/右移动由『转向90°→前进→转回』实现。每段（=1步）移动前都会用端侧小模型扫描正前方，"
                       "发现障碍会停下（avoid=true 时绕行）。用户说『往前一步/向左走三步/一直往前直到碰到东西』时调用。",
        "parameters": {"type": "object", "properties": {
            "direction": {"type": "string", "enum": ["forward", "back", "left", "right"],
                          "description": "移动方向"},
            "steps": {"type": "integer", "description": "步数 1~5；until_obstacle=true 时填 0"},
            "until_obstacle": {"type": "boolean", "description": "是否一直前进直到检测到障碍物（此时 avoid 一般填 false）"},
            "avoid": {"type": "boolean", "description": "遇到障碍是否绕行；false 表示只停下"},
        }, "required": ["direction"]}}},
    {"type": "function", "function": {
        "name": "scan_front",
        "description": "用摄像头+端侧小模型检查正前方有没有障碍物并报告方位。用户说『看看前面有没有东西/前面有障碍吗』时调用。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "focus_scan",
        "description": "画面模糊时等待连续自动对焦，必要时前后小幅移动找到最清晰位置。用户说『看不清/模糊/对焦』时调用。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "turn",
        "description": "控制小方头原地转向。angle 单位为度，正值左转、负值右转。",
        "parameters": {"type": "object", "properties": {
            "angle": {"type": "number", "description": "角度，例如 90、-45"},
            "speed": {"type": "number", "description": "角速度(度/秒)，默认 60"},
        }, "required": ["angle"]}}},
    {"type": "function", "function": {
        "name": "head",
        "description": "控制小方头点头/抬头。angle 正值抬头、负值低头，范围 -25~23。",
        "parameters": {"type": "object", "properties": {
            "angle": {"type": "number", "description": "角度，-25~23"},
        }, "required": ["angle"]}}},
    {"type": "function", "function": {
        "name": "gesture",
        "description": "播放一段拟人动作，由头部舵机与左右轮组合编排（小方头没有可独立活动的左右手臂，"
                       "『挥手』『打招呼』都是模拟动作）。用户说『点点头/摇摇头/鞠个躬/打个招呼/挥挥手/"
                       "左右看看/跳个舞/转个圈』时调用。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "enum": ["nod", "shake", "bow", "greet",
                                                "look_around", "dance", "spin"],
                     "description": "动作名：nod点头 shake摇头 bow鞠躬 greet打招呼 look_around左右张望 dance跳舞 spin转圈"},
        }, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "describe_scene",
        "description": "用摄像头观察当前视野并描述看到了什么、物体相对位置。回答『看看/前面有什么/找东西』时调用。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "capture_and_recognize",
        "description": "让摄像头捕获画面，由设备端小模型识别手里/面前的物体并说出名称。回答『这是什么/我手里拿的是什么/认一下』时调用。",
        "parameters": {"type": "object", "properties": {
            "frames": {"type": "integer", "description": "连取帧数，默认 3"},
        }}}},
    {"type": "function", "function": {
        "name": "find_color",
        "description": "检测视野中指定颜色的目标并报告大致方位（红/绿/蓝）。",
        "parameters": {"type": "object", "properties": {
            "color": {"type": "string", "enum": ["red", "green", "blue"]},
        }, "required": ["color"]}}},
    {"type": "function", "function": {
        "name": "follow_color",
        "description": "视觉追踪指定颜色的目标并朝它走过去。仅在用户明确要求『走过去/跟着/去找』时调用。",
        "parameters": {"type": "object", "properties": {
            "color": {"type": "string", "enum": ["red", "green", "blue"]},
        }, "required": ["color"]}}},
    {"type": "function", "function": {
        "name": "listen",
        "description": "主动打开麦克风听用户说下一句话（用户说『听我说/你听着』时调用）。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "set_mood",
        "description": "设置拟人表情/心情。mood 可选 neutral/happy/excited/curious/thinking/surprised/silly/shy/sleepy/focused/sad/angry/love。想做鬼脸或表达情绪时调用。",
        "parameters": {"type": "object", "properties": {
            "mood": {"type": "string", "enum": ["neutral", "happy", "excited", "curious",
                                                "thinking", "surprised", "silly", "shy",
                                                "sleepy", "focused", "sad", "angry", "love"]},
        }, "required": ["mood"]}}},
    {"type": "function", "function": {
        "name": "show_media",
        "description": "按主题检索并展示多元素材。用户问『X长什么样 / X是什么样子 / 给我看X的图片 / 展示X / 放张X的图』时调用，"
                       "系统会自动下载对应图片并在小方头屏幕上全屏展示 4 秒后关闭。query 只填主题词本身（如『西瓜』『长城』『柯基犬』），"
                       "不要带『图片』『长什么样』等修饰。也可用于文字卡片（media_type=card）。",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "展示主题词，例如『西瓜』"},
            "media_type": {"type": "string", "enum": ["image", "card"],
                           "description": "素材类型，默认 image（图片）；card 为纯文字卡片"},
        }, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "schedule_timer",
        "description": "创建定时任务，到点主动播报提醒。用户说『X分钟后提醒我…/…后告诉我…/定时任务』时调用。",
        "parameters": {"type": "object", "properties": {
            "seconds": {"type": "number", "description": "延迟秒数，例如 20分钟填 1200"},
            "text": {"type": "string", "description": "到点要说的话，例如『饭煮好了』"},
        }, "required": ["seconds", "text"]}}},
    {"type": "function", "function": {
        "name": "stop",
        "description": "立即急停，清空动作队列。用户说停/别动/停下时必须调用。",
        "parameters": {"type": "object", "properties": {}}}},
]


def build_persona(base: str = "") -> str:
    """把完整行为能力清单写进系统提示词，让远程大模型知道自己能驱动什么。"""
    head = base.strip() or (
        '你是"小方头"，一台有摄像头、麦克风、喇叭、轮子和拟人脸蛋的可爱桌面机器人。'
        "说话简短、亲切、口语化，每次回复尽量不超过 60 个汉字。"
    )
    return (
        f"{head}\n\n"
        "【你的全部行为能力（可通过工具驱动，也可在回复中提及）】\n"
        f"{CAPABILITY_TEXT}\n\n"
        "【工作方式】\n"
        "- 设备端有一个本地小模型与你并行工作：它负责摄像头取帧、物体识别、物品靠近检测与快速意图；"
        "你负责开放对话、规划与复杂动作。它的识别结果会写进 last_scene 上下文。\n"
        "- 需要动作时调用对应工具，不要只在文字里声称做了。急停优先级最高。\n"
        "- 调用工具的同时，必须在回复正文里用一句不超过 30 字的中文口语回应用户，不要只调用工具却不出声。\n"
        "- 想表达情绪或做鬼脸时调用 set_mood；说话时脸蛋会自动跟随口型与心情变化。\n"
        "- 用户说『点点头/摇摇头/鞠个躬/挥挥手/打个招呼/左右看看/跳个舞/转个圈』时调用 gesture；"
        "本机没有可独立活动的左右手臂，只有头部舵机与左右轮，『挥手』是模拟动作，别声称真的抬了手。\n"
        "- 用户明确要求『动动左手/右手/抬手/手臂』时诚实说明自己没有手臂，可提议用 gesture 点头或打招呼代替，不要假装做了。\n"
        "- 定时提醒必须调用 schedule_timer，不要自己假装已经计时。\n"
        "【多元素材展示】\n"
        "- 用户问『X长什么样/X是什么样子/给我看X的图片/展示X』时调用 show_media，query 只填主题词；"
        "系统会自动找图并在屏幕上展示几秒，回复里再配一句简短中文（如『我找了张图给你看～』）。\n"
        "- 用户只是问『这是什么/我手里拿的是什么/前面有什么』时不要调用 show_media，那是摄像头识别能力。\n"
        "【移动与避障】\n"
        "- 用户说『往前/后/左/右 N 步』时调用 navigate（一秒一步，1步=1秒≈8厘米，支持1~5步）；"
        "精确厘米数才用 move。左右移动靠转向实现，navigate 会自己做。\n"
        "- 用户说『一直往前直到碰到东西』时 navigate 的 until_obstacle=true、avoid=false："
        "系统会分段前进并在每段前扫描前方，检测到障碍立刻停下。\n"
        "- 普通步数移动默认 avoid=true，遇到障碍物会先停下再向空的一侧绕行；用户明确说『停下就好』则 avoid=false。\n"
        "- 想先确认前方状况用 scan_front；画面糊/看不清用 focus_scan。\n"
        "- 看不到或做不到时诚实说明，不要编造看到的内容。"
    )


def parse_timer(text: str) -> tuple[int, str] | None:
    """本地小模型侧：从中文自然语言中解析定时提醒（无需联网即可工作）。"""
    t = (text or "").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(秒|分钟|分|小时|个小时|h|min|s)", t, re.I)
    if not m:
        cn = {"半": 30, "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
              "十": 10, "二十": 20, "三十": 30}
        m2 = re.search(r"([半一两二三四五十]+)\s*(分钟|分|小时|个小时)", t)
        if not m2:
            return None
        amount = cn.get(m2.group(1))
        if amount is None:
            return None
        unit = m2.group(2)
        if m2.group(1) == "半":
            seconds = 1800 if "小时" in unit else 30  # 半小时 / 半分钟
        else:
            seconds = int(amount * (60 if "分" in unit else 3600))
    else:
        amount = float(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("h") or "小时" in unit:
            seconds = int(amount * 3600)
        elif unit.startswith("s") or "秒" in unit:
            seconds = int(amount)
        else:
            seconds = int(amount * 60)
    if seconds <= 0 or seconds > 7 * 86400:
        return None
    # 提取提醒内容
    body = re.sub(r"^\s*(小方头|你好小方|嘿小方)?[，,\s]*", "", t)
    body = re.sub(r"(请|帮我|麻烦你)?(在)?\d+(?:\.\d+)?\s*(秒|分钟|分|小时|个小时|h|min|s)"
                  r"?(之)?后", "", body)
    body = re.sub(r"[半一两二三四五十]+\s*(分钟|分|小时|个小时)(之)?后", "", body)
    body = re.sub(r"(提醒我|告诉我|叫我|通知我|提醒|到时|记得|说一声|说一下)", "", body)
    body = body.strip("，,。！!？? ：: 后")
    if not body:
        body = "时间到了"
    return seconds, body[:60]


def parse_navigation(text: str) -> dict[str, Any] | None:
    """本地引擎：解析「步数 / 方向 / 一直走到碰到东西」意图，生成 navigate 参数。"""
    t = (text or "").strip()
    low = t.lower()
    cn = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    m = re.search(r"(\d+|[一二两三四五六七八九十])\s*步", t)
    steps = 0
    if m:
        s = m.group(1)
        steps = int(s) if s.isdigit() else cn.get(s, 0)
        if steps <= 0:
            return None
        steps = min(steps, 10)
    move_words = ("走", "前进", "往前", "向前", "后退", "往后", "向后", "倒退",
                  "退后", "后腿", "后推", "移动", "挪", "move", "forward", "back")
    has_move = any(k in low for k in move_words)
    until_kw = ("一直", "不停", "持续", "直到", "碰到", "撞到", "障碍物前", "挡住")
    until = (not m) and has_move and any(k in t for k in until_kw)
    if not m and not until:
        return None
    # 纯转向指令（无「步」）交给 turn 分支
    if "转" in t and not m:
        return None
    if any(k in t for k in ("左", "向左", "往左")) and "左转" not in t:
        direction = "left"
    elif any(k in t for k in ("右", "向右", "往右")) and "右转" not in t:
        direction = "right"
    elif any(k in low for k in ("后退", "往后", "向后", "倒退", "退后", "后腿", "后推", "back")):
        direction = "back"
    else:
        direction = "forward"
    no_avoid = any(k in t for k in ("别绕", "不要绕", "不绕", "停下就好", "就停", "不用绕"))
    avoid = False if (until or no_avoid) else True
    zh = {"forward": "往前", "back": "往后", "left": "往左", "right": "往右"}[direction]
    reply = (f"好，我一直{zh}走，碰到东西就停～" if until
             else f"好，{zh}走{steps}步，我看着前面～")
    return {"reply": reply,
            "tool": {"name": "navigate", "arguments": {
                "direction": direction, "steps": steps,
                "until_obstacle": until, "avoid": avoid}}}


MEDIA_PREFIX = re.compile(
    r"^(?:小方头[,，:：]?|请|请问|麻烦|你能|能不能|可以|可否|帮我|给我|我想|我要|想|要|来|快|让我|"
    r"展示|显示|放|放一下|找|搜|查|看看|看下|看一下|给|说说|介绍|知道|一下|一张|张|幅|个|看)+")
MEDIA_SUFFIX = re.compile(
    r"(?:的)?(?:图片|图像|图片儿|图|照片|相片|素材|样子|长什么样|是什么样子|是什么样|什么样|"
    r"长啥样|啥样|长相|外观|模样|好看吗)+[。！!？?~～\s]*$")
MEDIA_INTENT = ("长什么样", "是什么样", "什么样", "长啥样", "啥样", "图片", "图像",
                "照片", "相片", "素材", "展示", "显示", "给我看", "看下", "看看", "模样", "长相")
MEDIA_EXCLUDE = ("前面有", "周围", "描述", "手里拿", "这是什么", "认一下", "障碍",
                 "看不清", "模糊", "对焦", "聚焦", "摄像头", "现在", "你看到")


def parse_media_query(text: str) -> dict[str, Any] | None:
    """本地引擎：把『西瓜长什么样 / 给我看X的图片』解析成展示主题词。"""
    t = (text or "").strip()
    if not t or len(t) > 40 or not any(k in t for k in MEDIA_INTENT):
        return None
    if any(k in t for k in MEDIA_EXCLUDE):
        return None
    q = t
    # 反复剥前缀动词/称呼，直到不再变化
    for _ in range(6):
        nq = MEDIA_PREFIX.sub("", q).strip("，,。:： ")
        if nq == q:
            break
        q = nq
    q = MEDIA_SUFFIX.sub("", q).strip("，,。:： 的啊呢吧呀吗～~")
    q = re.sub(r"^(?:是什么|是啥|是|的)+", "", q).strip()
    if not (1 < len(q) <= 12) or not re.search(r"[\u4e00-\u9fffA-Za-z]", q):
        return None
    return {"reply": f"我找了张{q}的图给你看～",
            "tool": {"name": "show_media", "arguments": {"query": q, "media_type": "image"}}}


def parse_rules(text: str) -> tuple[str, list[dict[str, Any]]]:
    """本地小模型/规则引擎：识别中文移动、转向、点头、观察、定时、急停意图。"""
    t = (text or "").strip()
    low = t.lower()
    tools: list[dict[str, Any]] = []
    reply = ""

    cn_num = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "十": 10,
              "二十": 20, "三十": 30, "四十": 40, "五十": 50, "六十": 60,
              "九十": 90, "一百八十": 180, "四十五": 45}
    nums = re.findall(r"\d+(?:\.\d+)?|[一二两三四五十百]+", t)
    def num(idx: int, default: float) -> float:
        if idx >= len(nums):
            return default
        s = nums[idx]
        if s.isdigit() or "." in s:
            return float(s)
        return float(cn_num.get(s, default))

    timer = parse_timer(t)
    if timer and any(k in t for k in ("后", "提醒", "告诉", "计时", "定时")):
        sec, body = timer
        tools.append({"name": "schedule_timer", "arguments": {"seconds": sec, "text": body}})
        reply = f"好，我记下了，{sec // 60 if sec >= 60 else sec}{'分钟' if sec >= 60 else '秒'}后提醒你～"
        return reply, tools

    # 步数化移动 / 一直走到碰到障碍：必须早于急停与厘米级 move 分支
    nav = parse_navigation(t)
    if nav:
        return nav["reply"], [nav["tool"]]
    # 没有物理左右手：明确要求动手臂时诚实说明，绝不伪造已执行动作
    # 拟人动作编排：必须早于素材展示/「看看/转/走/点头」的单词动作分支
    if any(k in t for k in ("左手", "右手", "手臂", "抬手", "举起手", "动动手", "小手", "胳膊")):
        return "我没有可以动的小手，只能点点头、摇摇头，或者转转轮子～", []
    gesture = parse_gesture(t)
    if gesture:
        return gesture[0], [gesture[1]]
    # 多元素材展示必须早于「看看/描述」的摄像头观察分支
    media = parse_media_query(t)
    if media:
        return media["reply"], [media["tool"]]
    if any(k in low for k in ("看不清", "模糊", "对焦", "聚焦", "focus")):
        return "我调调焦距～", [{"name": "focus_scan", "arguments": {}}]
    if any(k in t for k in ("前面有东西吗", "前面有没有东西", "有障碍", "挡路", "查一下障碍")):
        return "我看看前面～", [{"name": "scan_front", "arguments": {}}]

    if any(k in low for k in ("停下", "停", "别动", "急停", "stop", "站住")):
        tools.append({"name": "stop", "arguments": {}})
        reply = "好，我停下来了。"
    elif any(k in low for k in ("看看", "看见", "观察", "前面有什么", "周围", "描述", "拍张", "what do you see")):
        tools.append({"name": "describe_scene", "arguments": {}})
        reply = "我来看看～"
    elif any(k in low for k in ("手里", "手上", "拿着", "举着", "这是什么", "认一下", "认一认", "识别")):
        tools.append({"name": "capture_and_recognize", "arguments": {"frames": 3}})
        reply = "让我用本地小模型认一下～"
    elif ("红色" in t or "red" in low) and any(k in low for k in ("找", "走过去", "跟着", "追")):
        tools.append({"name": "follow_color", "arguments": {"color": "red"}})
        reply = "我来找红色的东西～"
    elif ("红色" in t or "绿色" in t or "蓝色" in t) and any(k in low for k in ("检测", "有没有", "在哪")):
        color = "red" if "红色" in t else ("green" if "绿色" in t else "blue")
        tools.append({"name": "find_color", "arguments": {"color": color}})
        reply = "我帮你找一下～"
    elif any(k in low for k in ("前进", "往前", "向前", "走", "后退", "往后", "向后", "倒退",
                                "退后", "后腿", "后推", "move", "forward", "back")):
        backward = any(k in low for k in ("后退", "往后", "向后", "倒退", "退后", "后腿", "后推", "back"))
        dist = num(0, 30)
        if any(k in low for k in ("米", "meter")) and dist < 10:
            dist *= 100
        # XRobotHub 约定：距离恒为正，后退由负速度表达（安全层还会再做一次归一）
        tools.append({"name": "move", "arguments": {"dist": dist, "speed": -8 if backward else 8}})
        reply = f"收到，{'后退' if backward else '前进'}{dist:g}厘米。"
    elif any(k in low for k in ("左转", "向右转", "右转", "向左转", "转", "turn", "left", "right")):
        left = "左" in t or "left" in low
        angle = num(0, 90)
        tools.append({"name": "turn", "arguments": {"angle": angle if left else -angle, "speed": 60}})
        reply = f"好，{'左' if left else '右'}转{angle:g}度。"
    elif any(k in low for k in ("抬头", "低头", "点头", "head")):
        down = any(k in low for k in ("低头", "down"))
        tools.append({"name": "head", "arguments": {"angle": -15 if down else 15}})
        reply = "好～" if not down else "低头看看～"
    elif any(k in low for k in ("鬼脸", "眨眨眼", "笑一个", "做个表情")):
        tools.append({"name": "set_mood", "arguments": {"mood": "silly"}})
        reply = "看我的～"
    elif any(k in low for k in ("你好", "hi", "hello", "你是谁", "叫什么")):
        reply = "你好呀，我是小方头，能看、能听、还能到处走，有什么需要？"
    else:
        reply = ""
    return reply, tools


def parse_memory_context(messages: list[dict[str, Any]]) -> dict[str, str]:
    """从注入的长期记忆 system 消息里取出「标签：值」对（零依赖规则式解析）。"""
    for m in messages:
        c = m.get("content")
        if m.get("role") == "system" and isinstance(c, str) and c.startswith("【长期记忆"):
            out: dict[str, str] = {}
            for line in c.splitlines():
                if line.startswith("- "):
                    key, _, val = line[2:].partition("：")
                    if key.strip() and val.strip() and key.strip() not in out:
                        out[key.strip()] = val.strip()   # 同名标签保留最新一条
            return out
    return {}


def memory_answer(text: str, mem: dict[str, str]) -> str:
    """本地规则引擎对记忆类问题的直接应答：断网/本地优先时也能「记得住」。"""
    t = (text or "").strip()
    if not mem or not t:
        return ""
    name = mem.get("用户称呼", "")
    if any(k in t for k in ("我叫什么", "我的名字", "记得我叫", "我叫啥", "还记得我吗", "记得我是谁")):
        return f"你叫{name}呀，我记得呢～" if name else "你还没告诉我名字呢，说一声我就记住啦～"
    if any(k in t for k in ("我喜欢什么", "我的喜好", "记得我喜欢", "我爱什么")):
        v = mem.get("喜好", "")
        return f"你跟我说过喜欢{v}～" if v else "你还没跟我说过喜欢什么呢～"
    if any(k in t for k in ("刚才看到", "刚才那个", "上次看到", "还记得那个", "刚才认出")):
        v = mem.get("最近看到的物体", "")
        return f"刚才我看到的是{v}～" if v else ""
    if any(k in t for k in ("步长是多少", "走一步多远", "标定过吗")):
        v = mem.get("已标定的步长", "")
        return f"现在的步长是{v}～" if v else ""
    return ""


class MockLLM:
    """本地规则引擎（永远在线，与远程大模型并行）。"""
    async def chat(self, messages: list[dict[str, Any]], have_frame: bool = True) -> dict[str, Any]:
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                c = m.get("content")
                user_text = c if isinstance(c, str) else ""
                break
        # 记忆类问题优先：本地优先/断网时也能回答「我叫什么」「刚才看到的是什么」
        ans = memory_answer(user_text, parse_memory_context(messages))
        if ans:
            return {"reply": ans, "tool_calls": [], "engine": "local-memory"}
        reply, tools = parse_rules(user_text)
        return {"reply": reply, "tool_calls": [{"name": t["name"], "arguments": t["arguments"]} for t in tools],
                "engine": "local"}


class OpenAILLM:
    def __init__(self, cfg: dict[str, Any], persona: str):
        self.update(cfg)
        self.persona = persona
        self.timeout = 45.0
        self.last_error = ""

    def update(self, cfg: dict[str, Any]) -> None:
        self.api_base = str(cfg.get("api_base", "https://api.deepseek.com")).rstrip("/")
        self.api_key = str(cfg.get("api_key", ""))
        self.model = str(cfg.get("model", "deepseek-flash"))
        self.temperature = float(cfg.get("temperature", 0.3))

    async def chat(self, messages: list[dict[str, Any]], have_frame: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [{"role": "system", "content": self.persona}] + messages,
            "tools": TOOL_SCHEMAS,
            "tool_choice": "auto",
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.api_base}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            resp.raise_for_status()
            msg = resp.json()["choices"][0]["message"]
            calls = []
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                calls.append({"name": fn.get("name", ""), "arguments": args})
            content = (msg.get("content") or "").strip()
            # DeepSeek-V4 系列是推理模型：常把话写进 reasoning_content、只返回 tool_calls。
            # content 为空时补一次轻量生成，让远程大模型真正说出中文（失败则交由端侧兜底）。
            if not content and calls:
                try:
                    names = "、".join(c.get("name", "") for c in calls)
                    follow = [{"role": "system", "content": self.persona}] + messages + [
                        {"role": "user", "content":
                            f"（你已决定调用工具：{names}）请用一句不超过 30 字的中文口语回应用户，"
                            "不要出现括号、工具名或动作说明，不要复述这段话。"}]
                    r2 = await client.post(
                        f"{self.api_base}/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        json={"model": self.model, "temperature": self.temperature, "messages": follow},
                    )
                    r2.raise_for_status()
                    content = (r2.json()["choices"][0]["message"].get("content") or "").strip()
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"follow-up: {exc}"
            self.last_error = ""
            return {"reply": content, "tool_calls": calls, "engine": "remote"}


def build_llm(cfg: dict[str, Any] | None = None, persona: str | None = None) -> MockLLM | OpenAILLM:
    cfg = cfg or settings.provider("llm")
    p = persona if persona is not None else build_persona(str(settings.get("persona", "")))
    if cfg.get("type") == "openai" and cfg.get("api_key"):
        return OpenAILLM(cfg, p)
    return MockLLM()

"""第 31 章验证：屏幕右侧状态光点的多状态颜色。

自动切换 4 种系统状态并截屏，读取光点中心像素，按最近目标色判定：
  绿(全部正常) / 青(工作中) / 黄(降级) / 红(故障) / 灰(启动中)
用法：python check_statusled.py [run | <png路径...>]
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ADB = r"E:/CODE/xiaofangtou/小方头root及更多玩法教程--慎重刷机/1.安装软件/搞机工具箱9.91/搞机工具箱9.91/adb.exe"
OUT = Path("deploy/backup/statusled")
BRAIN = "http://127.0.0.1:8765"
sys.path.insert(0, str(Path(__file__).parent))
from check_flicker import decode_png  # noqa: E402

# 光点实心圆中心（308x240 screencap 实测）
CX, CY = 294, 113
COLORS = {
    "gray": (0xFF6B8BA8, "启动中"),
    "green": (0xFF3DE0B0, "正常"),
    "cyan": (0xFF7FE3FF, "工作中"),
    "amber": (0xFFFFC857, "降级"),
    "red": (0xFFFF5C77, "故障"),
}


def sh(args, timeout=30):
    return subprocess.run(args, capture_output=True, timeout=timeout)


def post(path, payload):
    req = urllib.request.Request(BRAIN + path,
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=20).read()[:160].decode(errors="replace")
    except Exception as e:
        return "ERR " + str(e)


def grab(tag):
    dev = "/sdcard/xft_led_%s.png" % tag
    dst = OUT / (tag + ".png")
    sh([ADB, "shell", "screencap", "-p", dev])
    sh([ADB, "pull", dev, str(dst)])
    return dst


def sample(path):
    """光点中心 5x5 平均 RGB，以及到各目标色的距离。"""
    w, h, bpp, rows = decode_png(Path(path))
    acc = [0, 0, 0]
    n = 0
    for y in range(CY - 2, CY + 3):
        r = rows[y]
        for x in range(CX - 2, CX + 3):
            i = x * bpp
            for k in range(3):
                acc[k] += r[i + k]
            n += 1
    rgb = tuple(v // n for v in acc)
    dist = {}
    for name, (c, label) in COLORS.items():
        t = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
        dist[name] = round(sum((rgb[k] - t[k]) ** 2 for k in range(3)) ** .5)
    best = min(dist, key=dist.get)
    return rgb, best, dist


def case(tag, expect, tries=1):
    got = None
    for i in range(tries):
        p = grab(tag if tries == 1 else "%s_%d" % (tag, i))
        rgb, best, dist = sample(p)
        got = (tag, rgb, best, dist)
        if best == expect:
            break
        time.sleep(1.5)
    tag, rgb, best, dist = got
    ok = best == expect
    print("%-8s expect=%-6s got=%-6s rgb=%s dist=%s %s"
          % (tag, expect, best, rgb, dist, "PASS" if ok else "FAIL"))
    return ok


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    results = []

    # 1) 全部正常 = 绿色（先等上一次播报彻底结束，避免残留 SPEAKING 青灯）
    time.sleep(12)
    results.append(case("green", "green", tries=5))

    # 2) 正在说话/执行动作 = 青色
    print("speak ->", post("/api/action", {"action": "speak", "text": "你好呀，我是小方头，正在测试状态光点。"})[:100])
    time.sleep(1.2)
    results.append(case("cyan", "cyan", tries=3))
    time.sleep(6)  # 等播完回到空闲

    # 3) 关闭远程大模型（云端能力缺失）= 黄色降级
    #    注意：apply_settings 关掉远程后 llm 变成 MockLLM，恢复时必须带上 API Key，
    #    否则 self.llm.api_key 为空，远程无法重建、config.yaml 也会被写成 mock。
    import yaml
    key = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))["providers"]["vlm"]["api_key"]
    print("settings off ->", post("/api/settings", {"remote_llm_enabled": False})[:100])
    time.sleep(3.2)
    results.append(case("amber", "amber", tries=3))
    post("/api/settings", {"remote_llm_enabled": True, "llm_api_base": "https://api.deepseek.com",
                           "llm_api_key": key, "llm_model": "deepseek-flash"})
    time.sleep(2.5)

    # 4) 恢复配置后回到全正常绿色
    time.sleep(3)
    results.append(case("green_restored", "green", tries=4))

    # 注：红色故障态需停掉 PC 大脑进程才能可靠触发。单纯 adb reverse --remove 只移除
    # 设备端 LISTEN，已建立的 keep-alive 连接仍在传数据，绿灯不会变红（实测 chunks 继续增长），
    # 故红态用独立的离线故障验证，不放在本脚本里。
    print("\nRESULT:", "PASS 状态光点 4 态颜色全部正确（红态另做离线故障验证）"
          if all(results) else "FAIL 有状态颜色不符合预期")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] != "run":
        for p in sys.argv[1:]:
            rgb, best, dist = sample(p)
            print(Path(p).name, "rgb=", rgb, "best=", best, "dist=", dist)
    else:
        sys.exit(run())

package com.xiaofangtou.ai;

import android.content.Context;
import android.util.Log;

import org.json.JSONObject;

/** 设备端动作执行器（第 34 章）：直连本机 XRobot 中枢 127.0.0.1:8899，
 *  以及端侧视觉识别 / Wi-Fi 直连 DeepSeek VLM，不依赖 PC 大脑。 */
public class LocalActions {
    private static final String TAG = "XFT.LocalActions";
    private static final String HUB = "http://127.0.0.1:8899";
    private final Context ctx;
    private final CameraCapture camera;
    private final LocalBrain brain;

    public LocalActions(Context ctx, CameraCapture camera, LocalBrain brain) {
        this.ctx = ctx;
        this.camera = camera;
        this.brain = brain;
    }

    /** 执行意图，返回最终要播报的文本与表情；action 为 none 时返回 null 表示交给云端对话。 */
    public LocalBrain.Result execute(LocalBrain.Result r, Config cfg, boolean wifi) {
        if (r == null || "none".equals(r.action)) return null;
        try {
            switch (r.action) {
                case "stop":
                    hub("/stop");
                    break;
                case "move":
                    double dist = r.args.optDouble("dist", 30);
                    double speed = r.args.optDouble("speed", 8);
                    hub("/move?dist=" + dist + "&speed=" + speed + "&wait=1");
                    break;
                case "turn":
                    double angle = r.args.optDouble("angle", 90);
                    hub("/turn?angle=" + angle + "&speed=60&wait=1");
                    break;
                case "head":
                    double ha = r.args.optDouble("angle", 15);
                    hub("/head?angle=" + ha + "&wait=1");
                    break;
                case "gesture":
                    gesture(r.args.optString("name", "nod"));
                    break;
                case "navigate":
                    navigate(r.args.optString("direction", "forward"),
                            r.args.optInt("steps", 1), r.args.optBoolean("avoid", true));
                    break;
                case "capture":
                    r.reply = capture(cfg, wifi, false);
                    break;
                case "describe":
                    r.reply = capture(cfg, wifi, true);
                    break;
                default:
                    return null;
            }
        } catch (Throwable t) {
            Log.w(TAG, "execute " + r.action + ": " + t);
            if ("capture".equals(r.action) || "describe".equals(r.action)) {
                r.reply = "我看看呀，画面好像还没准备好～";
            }
        }
        return r;
    }

    private void hub(String path) {
        HttpUtil.Reply r = HttpUtil.get(HUB + path, 15000);
        Log.i(TAG, "hub " + path + " -> " + r.code);
    }

    private void gesture(String name) {
        switch (name) {
            case "nod":
                hub("/head?angle=15&wait=1"); hub("/head?angle=-8&wait=1"); hub("/head?angle=0&wait=1");
                break;
            case "shake":
                hub("/turn?angle=18&speed=90&wait=1"); hub("/turn?angle=-36&speed=90&wait=1");
                hub("/turn?angle=18&speed=90&wait=1");
                break;
            case "bow":
                hub("/head?angle=-20&wait=1"); hub("/head?angle=0&wait=1");
                break;
            case "greet":
                hub("/head?angle=12&wait=1"); hub("/turn?angle=15&speed=90&wait=1");
                hub("/turn?angle=-30&speed=90&wait=1"); hub("/turn?angle=15&speed=90&wait=1");
                hub("/head?angle=0&wait=1");
                break;
            case "look_around":
                hub("/head?angle=10&wait=1"); hub("/turn?angle=40&speed=70&wait=1");
                hub("/turn?angle=-80&speed=70&wait=1"); hub("/turn?angle=40&speed=70&wait=1");
                break;
            case "dance":
                hub("/head?angle=15&wait=1"); hub("/turn?angle=30&speed=90&wait=1");
                hub("/head?angle=-15&wait=1"); hub("/turn?angle=-60&speed=90&wait=1");
                hub("/turn?angle=30&speed=90&wait=1"); hub("/head?angle=0&wait=1");
                break;
            case "spin":
                hub("/turn?angle=180&speed=100&wait=1"); hub("/turn?angle=180&speed=100&wait=1");
                break;
            default:
                hub("/head?angle=15&wait=1"); hub("/head?angle=0&wait=1");
        }
    }

    /** 一秒一步：每步前用端侧模型扫前方，有障碍就停下避免碰撞。 */
    private void navigate(String direction, int steps, boolean avoid) {
        int n = Math.max(1, Math.min(5, steps));
        for (int i = 0; i < n; i++) {
            if (avoid && !"back".equals(direction) && frontBlocked()) {
                Log.i(TAG, "navigate blocked by obstacle at step " + i);
                return;
            }
            int turn = "left".equals(direction) ? 90 : "right".equals(direction) ? -90 : 0;
            if (turn != 0) hub("/turn?angle=" + turn + "&speed=80&wait=1");
            hub("/move?dist=8&speed=8&wait=1");
            if (turn != 0) hub("/turn?angle=" + (-turn) + "&speed=80&wait=1");
        }
    }

    private boolean frontBlocked() {
        try {
            byte[] jpeg = camera.captureLatest();
            if (jpeg == null) return false;
            JSONObject res = LocalVision.frontScan(ctx, jpeg);
            return res.optBoolean("obstacle", false);
        } catch (Throwable t) {
            return false;
        }
    }

    /** 识别当前画面：Wi-Fi 模式下优先 DeepSeek VLM 开放词表，否则用端侧 EfficientDet-Lite0。 */
    private String capture(Config cfg, boolean wifi, boolean scene) {
        byte[] jpeg = camera.captureLatest();
        if (jpeg == null) return "我还没看清呢，等一下再试～";
        if (wifi && DeepSeekClient.available(cfg)) {
            String desc = DeepSeekClient.describeImage(cfg, jpeg, scene ? "描述场景" : "手里拿着什么");
            if (desc != null && !desc.isEmpty()) {
                String name = desc.split("[。，,；;\\s]", 2)[0].trim();
                if (name.length() > 16) name = name.substring(0, 16);
                brain.set("最近看到的物体", name);
                return desc.length() > 60 ? desc.substring(0, 60) : desc;
            }
        }
        JSONObject res = LocalVision.classify(ctx, jpeg);
        String label = res.optString("label", "");
        double score = res.optDouble("score", 0);
        if (label.isEmpty() || "unknown".equals(label) || score < 0.25) {
            return "嗯…这个我还没认出来，等连上 Wi-Fi 我再用大模型仔细看看～";
        }
        brain.set("最近看到的物体", label);
        return "这是" + label + "呀～";
    }
}

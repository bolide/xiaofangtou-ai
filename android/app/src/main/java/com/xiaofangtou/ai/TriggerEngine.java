package com.xiaofangtou.ai;

import android.content.Context;
import android.graphics.BitmapFactory;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 设备端主动触发器：周期性用本地小模型检查摄像头画面，
 * 发现"有物品靠近"时主动上报大脑（type=proximity），由大脑决定播报与表情。
 * 麦克风提示词捕获与定时任务由大脑侧配合完成。
 */
public class TriggerEngine {
    private static final String TAG = "XFT.Trigger";
    private final Context ctx;
    private final CameraCapture camera;
    private final Config cfg;
    private volatile boolean alive = false;
    private Thread thread;
    private volatile String lastLabel = "";
    private volatile long lastReportAt = 0;
    private volatile long lastFrameTs = -1;
    private int frameW = 0, frameH = 0;

    public TriggerEngine(Context ctx, Config cfg, CameraCapture camera) {
        this.ctx = ctx;
        this.cfg = cfg;
        this.camera = camera;
    }

    public void start() {
        if (alive) return;
        alive = true;
        thread = new Thread(new Runnable() {
            @Override public void run() {
                Log.i(TAG, "proximity trigger started");
                while (alive) {
                    try {
                        int wait = Math.max(3, cfg.proximityIntervalS) * 1000;
                        Thread.sleep(wait);
                    } catch (InterruptedException e) { break; }
                    if (!alive) break;
                    if (!cfg.triggerProximity || !cfg.localModelEnabled) continue;
                    if (BridgeService.talking) continue;
                    if (camera.isReleased()) continue;
                    try { checkOnce(); } catch (Throwable t) {
                        Log.w(TAG, "check failed: " + t);
                    }
                }
                Log.i(TAG, "proximity trigger stopped");
            }
        }, "xft-proximity");
        thread.setDaemon(true);
        thread.start();
    }

    private void checkOnce() {
        long ts = camera.latestTimestamp();
        byte[] jpeg = camera.captureLatest();
        if (jpeg == null || ts == lastFrameTs || ts <= 0) return;
        lastFrameTs = ts;
        if (frameW == 0) {
            BitmapFactory.Options op = new BitmapFactory.Options();
            op.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(jpeg, 0, jpeg.length, op);
            frameW = op.outWidth;
            frameH = op.outHeight;
        }
        JSONObject r = LocalVision.classify(ctx, jpeg);
        if (!r.optBoolean("ok")) return;
        JSONArray top = r.optJSONArray("top");
        if (top == null) return;
        JSONObject best = null;
        double bestScore = 0;
        for (int i = 0; i < top.length(); i++) {
            JSONObject o = top.optJSONObject(i);
            if (o == null) continue;
            String label = o.optString("label", "");
            if ("person".equals(label) || label.length() == 0) continue;
            double s = o.optDouble("score", 0);
            if (s > bestScore) { bestScore = s; best = o; }
        }
        if (best == null) return;
        double area = best.optDouble("area", 0);
        double ratio = frameW * frameH > 0 ? area / (frameW * frameH) : 0;
        if (ratio < cfg.proximityMinArea) return;
        String label = best.optString("label", "");
        long now = System.currentTimeMillis();
        // 同一物体 30 秒内不重复上报；新物体或明显变大则立即触发
        if (label.equals(lastLabel) && now - lastReportAt < 30000) return;
        lastLabel = label;
        lastReportAt = now;
        JSONObject detail = new JSONObject();
        try {
            detail.put("label", label);
            detail.put("label_zh", best.optString("label_zh", label));
            detail.put("score", Math.round(bestScore * 1000) / 1000.0);
            detail.put("area_ratio", Math.round(ratio * 1000) / 1000.0);
            JSONObject ev = new JSONObject();
            ev.put("device_id", cfg.deviceId);
            ev.put("type", "proximity");
            ev.put("detail", detail.toString());
            HttpUtil.Reply rep = HttpUtil.postJson(cfg.baseUrl() + "/api/event", ev.toString(), 4000);
            Log.i(TAG, "proximity: " + best.optString("label_zh", label)
                    + " ratio=" + Math.round(ratio * 100) + "% -> " + rep.code);
        } catch (Exception ignored) {}
    }

    public void stop() {
        alive = false;
        if (thread != null) thread.interrupt();
    }
}

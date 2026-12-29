package com.xiaofangtou.ai;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.RectF;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;
import com.google.mediapipe.framework.image.BitmapImageBuilder;
import com.google.mediapipe.framework.image.MPImage;
import com.google.mediapipe.tasks.components.containers.Category;
import com.google.mediapipe.tasks.components.containers.Detection;
import com.google.mediapipe.tasks.core.BaseOptions;
import com.google.mediapipe.tasks.core.Delegate;
import com.google.mediapipe.tasks.vision.core.RunningMode;
import com.google.mediapipe.tasks.vision.objectdetector.ObjectDetector;
import com.google.mediapipe.tasks.vision.objectdetector.ObjectDetectorResult;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** 设备端小模型视觉识别：TFLite SSD-MobileNet v2 COCO 量化模型 + 中文标签。 */
public class LocalVision {
    private static final String TAG = "XFT.Vision";
    private static final String MODEL_NAME = "efficientdet_lite0.tflite";
    private static final float MIN_SCORE = 0.30f;
    private static ObjectDetector detector;
    private static String error = "";

    private static final Map<String, String> ZH = new HashMap<>();
    private static final Map<Integer, String> IDX_ZH = new HashMap<>();
    static {
        String[][] pairs = {
            {"person", "人"}, {"bicycle", "自行车"}, {"car", "汽车"}, {"motorcycle", "摩托车"},
            {"airplane", "飞机"}, {"bus", "公交车"}, {"train", "火车"}, {"truck", "卡车"},
            {"boat", "船"}, {"traffic light", "红绿灯"}, {"fire hydrant", "消防栓"},
            {"stop sign", "停车标志"}, {"parking meter", "停车计时器"}, {"bench", "长椅"},
            {"bird", "鸟"}, {"cat", "猫"}, {"dog", "狗"}, {"horse", "马"}, {"sheep", "羊"},
            {"cow", "牛"}, {"elephant", "大象"}, {"bear", "熊"}, {"zebra", "斑马"},
            {"giraffe", "长颈鹿"}, {"backpack", "双肩包"}, {"umbrella", "雨伞"},
            {"handbag", "手提包"}, {"tie", "领带"}, {"suitcase", "行李箱"}, {"frisbee", "飞盘"},
            {"skis", "滑雪板"}, {"snowboard", "滑雪单板"}, {"sports ball", "球"}, {"kite", "风筝"},
            {"baseball bat", "棒球棒"}, {"baseball glove", "棒球手套"}, {"skateboard", "滑板"},
            {"surfboard", "冲浪板"}, {"tennis racket", "网球拍"}, {"bottle", "瓶子"},
            {"wine glass", "高脚杯"}, {"cup", "杯子"}, {"fork", "叉子"}, {"knife", "刀"},
            {"spoon", "勺子"}, {"bowl", "碗"}, {"banana", "香蕉"}, {"apple", "苹果"},
            {"sandwich", "三明治"}, {"orange", "橙子"}, {"broccoli", "西兰花"},
            {"carrot", "胡萝卜"}, {"hot dog", "热狗"}, {"pizza", "披萨"}, {"donut", "甜甜圈"},
            {"cake", "蛋糕"}, {"chair", "椅子"}, {"couch", "沙发"}, {"potted plant", "盆栽"},
            {"bed", "床"}, {"dining table", "餐桌"}, {"toilet", "马桶"}, {"tv", "电视机"},
            {"laptop", "笔记本电脑"}, {"mouse", "鼠标"}, {"remote", "遥控器"},
            {"keyboard", "键盘"}, {"cell phone", "手机"}, {"microwave", "微波炉"},
            {"oven", "烤箱"}, {"toaster", "烤面包机"}, {"sink", "水槽"},
            {"refrigerator", "冰箱"}, {"book", "书"}, {"clock", "时钟"}, {"vase", "花瓶"},
            {"scissors", "剪刀"}, {"teddy bear", "泰迪熊"}, {"hair drier", "吹风机"},
            {"toothbrush", "牙刷"}
        };
        for (String[] p : pairs) ZH.put(p[0], p[1]);
        IDX_ZH.put(0, "人");
        IDX_ZH.put(1, "自行车");
        IDX_ZH.put(2, "汽车");
        IDX_ZH.put(3, "摩托车");
        IDX_ZH.put(4, "飞机");
        IDX_ZH.put(5, "公交车");
        IDX_ZH.put(6, "火车");
        IDX_ZH.put(7, "卡车");
        IDX_ZH.put(8, "船");
        IDX_ZH.put(9, "红绿灯");
        IDX_ZH.put(10, "消防栓");
        IDX_ZH.put(12, "停车标志");
        IDX_ZH.put(13, "停车计时器");
        IDX_ZH.put(14, "长椅");
        IDX_ZH.put(15, "鸟");
        IDX_ZH.put(16, "猫");
        IDX_ZH.put(17, "狗");
        IDX_ZH.put(18, "马");
        IDX_ZH.put(19, "羊");
        IDX_ZH.put(20, "牛");
        IDX_ZH.put(21, "大象");
        IDX_ZH.put(22, "熊");
        IDX_ZH.put(23, "斑马");
        IDX_ZH.put(24, "长颈鹿");
        IDX_ZH.put(26, "双肩包");
        IDX_ZH.put(27, "雨伞");
        IDX_ZH.put(30, "手提包");
        IDX_ZH.put(31, "领带");
        IDX_ZH.put(32, "行李箱");
        IDX_ZH.put(33, "飞盘");
        IDX_ZH.put(34, "滑雪板");
        IDX_ZH.put(35, "滑雪单板");
        IDX_ZH.put(36, "球");
        IDX_ZH.put(37, "风筝");
        IDX_ZH.put(38, "棒球棒");
        IDX_ZH.put(39, "棒球手套");
        IDX_ZH.put(40, "滑板");
        IDX_ZH.put(41, "冲浪板");
        IDX_ZH.put(42, "网球拍");
        IDX_ZH.put(43, "瓶子");
        IDX_ZH.put(45, "高脚杯");
        IDX_ZH.put(46, "杯子");
        IDX_ZH.put(47, "叉子");
        IDX_ZH.put(48, "刀");
        IDX_ZH.put(49, "勺子");
        IDX_ZH.put(50, "碗");
        IDX_ZH.put(51, "香蕉");
        IDX_ZH.put(52, "苹果");
        IDX_ZH.put(53, "三明治");
        IDX_ZH.put(54, "橙子");
        IDX_ZH.put(55, "西兰花");
        IDX_ZH.put(56, "胡萝卜");
        IDX_ZH.put(57, "热狗");
        IDX_ZH.put(58, "披萨");
        IDX_ZH.put(59, "甜甜圈");
        IDX_ZH.put(60, "蛋糕");
        IDX_ZH.put(61, "椅子");
        IDX_ZH.put(62, "沙发");
        IDX_ZH.put(63, "盆栽");
        IDX_ZH.put(64, "床");
        IDX_ZH.put(66, "餐桌");
        IDX_ZH.put(69, "马桶");
        IDX_ZH.put(71, "电视机");
        IDX_ZH.put(72, "笔记本电脑");
        IDX_ZH.put(73, "鼠标");
        IDX_ZH.put(74, "遥控器");
        IDX_ZH.put(75, "键盘");
        IDX_ZH.put(76, "手机");
        IDX_ZH.put(77, "微波炉");
        IDX_ZH.put(78, "烤箱");
        IDX_ZH.put(79, "烤面包机");
        IDX_ZH.put(80, "水槽");
        IDX_ZH.put(81, "冰箱");
        IDX_ZH.put(83, "书");
        IDX_ZH.put(84, "时钟");
        IDX_ZH.put(85, "花瓶");
        IDX_ZH.put(86, "剪刀");
        IDX_ZH.put(87, "泰迪熊");
        IDX_ZH.put(88, "吹风机");
        IDX_ZH.put(89, "牙刷");
    }

    public static synchronized boolean init(Context ctx) {
        if (detector != null) return true;
        try {
            BaseOptions base = BaseOptions.builder()
                    .setModelAssetPath(MODEL_NAME)
                    .setDelegate(Delegate.CPU)
                    .build();
            ObjectDetector.ObjectDetectorOptions options =
                    ObjectDetector.ObjectDetectorOptions.builder()
                            .setBaseOptions(base)
                            .setRunningMode(RunningMode.IMAGE)
                            .setMaxResults(5)
                            .setScoreThreshold(MIN_SCORE)
                            .build();
            detector = ObjectDetector.createFromOptions(ctx, options);
            Log.i(TAG, "on-device model ready: " + MODEL_NAME);
            return true;
        } catch (Throwable t) {
            error = String.valueOf(t);
            Log.w(TAG, "model init failed: " + error);
            return false;
        }
    }

    public static String status() {
        return detector != null ? "ready" : ("error: " + error);
    }

    /** 识别一帧 JPEG，返回 {ok,label,label_zh,score,box,top:[{label_zh,score}],ms}。 */
    public static JSONObject classify(Context ctx, byte[] jpeg) {
        JSONObject out = new JSONObject();
        long t0 = System.currentTimeMillis();
        try {
            if (!init(ctx)) throw new IllegalStateException(error);
            Bitmap bmp = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.length);
            if (bmp == null) throw new IllegalStateException("decode jpeg failed");
            MPImage image = new BitmapImageBuilder(bmp).build();
            ObjectDetectorResult result = detector.detect(image);
            List<Hit> hits = new ArrayList<>();
            for (Detection d : result.detections()) {
                List<Category> cats = d.categories();
                if (cats == null || cats.isEmpty()) continue;
                Category c = cats.get(0);
                Hit h = new Hit();
                h.key = key(c);
                h.zh = zh(c.categoryName(), c.index());
                h.score = c.score();
                h.box = d.boundingBox();
                h.area = h.box.width() * h.box.height();
                hits.add(h);
            }
            Collections.sort(hits, new Comparator<Hit>() {
                @Override public int compare(Hit a, Hit b) {
                    return Float.compare(b.score, a.score);
                }
            });
            final float fw = bmp.getWidth(), fh = bmp.getHeight();
            JSONArray top = new JSONArray();
            for (Hit h : hits) {
                JSONObject o = new JSONObject();
                o.put("label", h.key);
                o.put("label_zh", h.zh);
                o.put("score", Math.round(h.score * 1000) / 1000.0);
                o.put("area", Math.round(h.area));
                o.put("cx", Math.round(((h.box.left + h.box.right) / 2f / fw) * 1000) / 1000.0);
                o.put("ratio", Math.round((h.area / (fw * fh)) * 1000) / 1000.0);
                top.put(o);
            }
            out.put("ok", !hits.isEmpty());
            out.put("model", "efficientdet-lite0");
            out.put("source", "on-device");
            out.put("top", top);
            if (!hits.isEmpty()) {
                Hit best = hits.get(0);
                out.put("label", best.key);
                out.put("label_zh", best.zh);
                out.put("score", Math.round(best.score * 1000) / 1000.0);
                JSONArray box = new JSONArray();
                box.put(Math.round(best.box.left));
                box.put(Math.round(best.box.top));
                box.put(Math.round(best.box.right));
                box.put(Math.round(best.box.bottom));
                out.put("box", box);
            } else {
                out.put("msg", "没有识别出物体");
            }
        } catch (Throwable t) {
            try {
                out.put("ok", false);
                out.put("msg", String.valueOf(t));
            } catch (Exception ignored) {}
            Log.w(TAG, "classify failed: " + t);
        }
        try {
            out.put("ms", System.currentTimeMillis() - t0);
        } catch (Exception ignored) {}
        return out;
    }

    /** 前方障碍扫描：用同一端侧小模型判断视野中央是否有近处物体，供移动中避障使用。 */
    public static JSONObject frontScan(Context ctx, byte[] jpeg) {
        JSONObject out = new JSONObject();
        try {
            JSONObject r = classify(ctx, jpeg);
            out.put("ok", r.optBoolean("ok"));
            out.put("model", "efficientdet-lite0");
            out.put("ms", r.optLong("ms"));
            out.put("obstacle", false);
            out.put("ratio", 0.0);
            out.put("bearing", "正前方");
            JSONArray top = r.optJSONArray("top");
            if (top != null) {
                for (int i = 0; i < top.length(); i++) {
                    JSONObject o = top.optJSONObject(i);
                    if (o == null) continue;
                    String label = o.optString("label", "");
                    double ratio = o.optDouble("ratio", 0);
                    double cx = o.optDouble("cx", 0.5);
                    // 位于视野中央且占画面足够大的物体视为障碍；「人」要求更近才拦停
                    boolean isPerson = "person".equals(label);
                    double need = isPerson ? 0.30 : 0.06;
                    if (ratio >= need && cx > 0.18 && cx < 0.82) {
                        out.put("obstacle", true);
                        out.put("label_zh", o.optString("label_zh", "物体"));
                        out.put("label", label);
                        out.put("score", o.optDouble("score", 0));
                        out.put("ratio", ratio);
                        out.put("cx", cx);
                        out.put("bearing", cx < 0.42 ? "左" : (cx > 0.58 ? "右" : "正前方"));
                        break;
                    }
                }
            }
        } catch (Throwable t) {
            try { out.put("ok", false); out.put("msg", String.valueOf(t)); } catch (Exception ignored) {}
        }
        return out;
    }

    /** 多帧投票：按累计分数选出最稳的类别，抑制单帧误识别。 */
    public static JSONObject vote(List<JSONObject> results) {
        Map<String, Double> score = new HashMap<>();
        Map<String, String> zhMap = new HashMap<>();
        Map<String, Integer> count = new HashMap<>();
        for (JSONObject r : results) {
            if (!r.optBoolean("ok")) continue;
            JSONArray top = r.optJSONArray("top");
            if (top == null) continue;
            for (int i = 0; i < top.length(); i++) {
                JSONObject o = top.optJSONObject(i);
                if (o == null) continue;
                String label = o.optString("label", "");
                if (label.length() == 0) continue;
                // 手持物识别场景：人通常是背景，忽略以免遮住真正要认的东西
                if ("person".equals(label)) continue;
                double s = o.optDouble("score", 0);
                score.put(label, (score.containsKey(label) ? score.get(label) : 0) + s * (i == 0 ? 1.5 : 1.0));
                zhMap.put(label, o.optString("label_zh", label));
                count.put(label, (count.containsKey(label) ? count.get(label) : 0) + 1);
            }
        }
        JSONObject best = new JSONObject();
        try {
            String win = "";
            double max = -1;
            for (Map.Entry<String, Double> e : score.entrySet()) {
                if (e.getValue() > max) { max = e.getValue(); win = e.getKey(); }
            }
            if (win.length() == 0) {
                best.put("ok", false);
                best.put("msg", "没有识别出物体");
                return best;
            }
            best.put("ok", true);
            best.put("label", win);
            best.put("label_zh", zhMap.get(win));
            double confidence = Math.min(1.0, max / Math.max(1, results.size()) / 1.5);
            best.put("score", Math.round(confidence * 1000) / 1000.0);
            best.put("votes", count.get(win));
            best.put("frames", results.size());
            best.put("model", "efficientdet-lite0");
            best.put("source", "on-device");
        } catch (Exception ignored) {}
        return best;
    }

    private static String key(Category c) {
        String l = c.categoryName();
        return (l != null && l.length() > 0) ? l : ("idx:" + c.index());
    }

    private static String zh(String en, int idx) {
        String s = (en != null && en.length() > 0) ? ZH.get(en) : null;
        if (s == null) s = IDX_ZH.get(idx);
        if (s == null) s = (en != null && en.length() > 0) ? en : "物体";
        return s;
    }

    private static class Hit {
        String key;
        String zh;
        float score;
        RectF box;
        float area;
    }
}

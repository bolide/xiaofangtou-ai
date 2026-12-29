package com.xiaofangtou.ai;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.RectF;
import android.os.Handler;
import android.os.SystemClock;
import android.util.AttributeSet;
import android.view.View;

import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;

/**
 * 小方头的 3D 数字人形象（帅气小男孩）：蓝色科技感背景 + 同角色多表情贴图。
 *
 * 设计约束（第 25 章静态化 → 26 音频口型 → 27 自然化 → 28 轻微摇晃 → 29 眨眼与无切片）：
 *  - 说话时由 AudioPlayer 回读真实 PCM 短时能量得到 0~1 幅度（第 26 章），低通后
 *    映射为「相邻两张口型图的整屏 alpha 插值」，silly 以三角包络整屏点缀。
 *  - 常态有「自然的轻微摇晃」（第 28 章）：非谐波低频正弦叠加 + 相位调制，±2px / ±0.38°，
 *    4.5% 过扫描绘制，相邻帧位移 &lt;0.3px，是呼吸感而非高频闪烁。
 *  - 常态还有「轻微的眼睛动作」（第 29 章）：以闭眼贴图 blink 做 2.8~5.4s 不规则间隔、
 *    200ms 三角包络的短眨眼，最大 alpha 170（轻微眯眼，不做鬼脸、不吐舌）。
 *  - 【第 29 章关键修复】删除第 27 章的 clipRect 局部合成：实测各贴图差异在嘴周大框内
 *    有 2100~2565px，而旧 MOUTH_ROI 内只有 1365~1589px，约 700~1200px 落在 ROI 之外，
 *    硬裁剪边界会露出心情帧原来的嘴角，形成「切片」。改为整屏连续混合后，所有层共用
 *    同一过扫描 dst 与同一 Canvas 变换，彻底没有边界；各贴图在背景静态区的差异仅 2~34px，
 *    整屏混合不会让背景闪烁，性能反而更省（常态 1~2 次、说话 2~3 次全屏 drawBitmap）。
 *  - 只有一条常驻 renderLoop：说话 40ms、眨眼期间 45ms、常态 90ms；位姿、口型低通、
 *    silly/眨眼调度、重绘统一由它驱动，避免双重 invalidate。
 * 外部接口 setMood / setTalking / setState / setMouthLevel / getMood 保持不变，
 * 大脑侧 mood / display / speak 命令链路与 MainActivity 零改动。
 */
public class FaceView extends View {
    private static final String TAG = "XFT.Face";

    public static final String[] MOODS = {
            "neutral", "happy", "excited", "curious", "thinking", "surprised",
            "silly", "shy", "sleepy", "focused", "sad", "angry", "love"
    };

    private static final String[] FRAMES = {
            "base", "smile", "talk", "surprised", "silly", "mouth_small", "mouth_wide", "blink"
    };

    /** 口型按开口度递增：幅度 0~1 均分 3 段，段内做相邻两图的 alpha 插值。 */
    private static final String[] LIP_FRAMES = {"base", "mouth_small", "talk", "mouth_wide"};

    private static final long TALK_TICK_MS = 40;      // 25fps，说话期间
    private static final long ACTION_TICK_MS = 45;   // 眨眼期间让短包络更顺滑
    private static final long IDLE_TICK_MS = 90;     // 约 11fps，常态轻微摇晃足够平滑
    private static final long SILLY_DUR_MS = 650;    // 鬼脸点缀时长
    private static final int SILLY_MAX_ALPHA = 200;  // 整屏叠加，不完全盖掉口型
    private static final long BLINK_DUR_MS = 200;    // 眨眼时长（接近真人一次眨眼）
    private static final int BLINK_MAX_ALPHA = 170;  // 轻微眯眼，不做完整鬼脸

    /** 过扫描：整图放大 4.5%（每边约 7px 余量），让 ±2px 平移与 ±0.4° 旋转不露边。 */
    private static final float OVERSCAN = 1.045f;
    /** 轻微摇晃幅度（相对屏幕尺寸）与旋转（度）。 */
    private static final float SWAY_X = 0.0058f;      // 308px 屏上约 ±1.8px
    private static final float SWAY_Y = 0.0036f;      // 240px 屏上约 ±0.9px
    private static final float SWAY_ROT = 0.38f;      // 度

    private final Map<String, Bitmap> frames = new HashMap<>();
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final Handler handler = new Handler();

    private volatile String mood = "neutral";
    private volatile String robotState = "IDLE";
    private volatile boolean talking = false;
    private volatile float mouthLevel = 0f;      // AudioPlayer 原始幅度
    private volatile float smoothLevel = 0f;     // 低通后的连续口型位置
    private volatile long moodAt = SystemClock.elapsedRealtime();
    private volatile long sillyStart = 0L;       // 0 = 未在鬼脸段
    private volatile long nextSillyAt = 0L;
    private volatile long blinkStart = 0L;       // 0 = 未在眨眼段
    private volatile long nextBlinkAt = 0L;

    private float swayX = 0f, swayY = 0f, swayRot = 0f;   // 当前位姿，仅 UI 线程使用

    public FaceView(Context ctx, AttributeSet attrs) {
        super(ctx, attrs);
        for (String f : FRAMES) {
            Bitmap b = load(f);
            if (b != null) frames.put(f, b);
        }
        nextBlinkAt = SystemClock.elapsedRealtime() + 1800;
        handler.post(settleLoop);
        handler.post(renderLoop);
    }

    private Bitmap load(String name) {
        InputStream is = null;
        try {
            is = getContext().getAssets().open("avatar/" + name + ".jpg");
            return BitmapFactory.decodeStream(is);
        } catch (Exception e) {
            return null;
        } finally {
            if (is != null) try { is.close(); } catch (Exception ignored) {}
        }
    }

    /** 常态整屏基准帧：按心情分组，未覆盖的心情用基准脸。 */
    private String baseFrame() {
        String m = mood;
        if ("silly".equals(m)) return "silly";
        if ("surprised".equals(m) || "curious".equals(m)) return "surprised";
        if ("happy".equals(m) || "excited".equals(m) || "love".equals(m) || "shy".equals(m)) return "smile";
        return "base";
    }

    /** 过扫描目标矩形：以屏幕中心为锚放大，四周各留余量。所有图层共用它，天然对齐。 */
    private RectF dstRect() {
        float ex = getWidth() * (OVERSCAN - 1f) / 2f;
        float ey = getHeight() * (OVERSCAN - 1f) / 2f;
        return new RectF(-ex, -ey, getWidth() + ex, getHeight() + ey);
    }

    /** 整屏绘制一帧（不做 clipRect / ROI，避免任何硬边界切片）。 */
    private void drawFrame(Canvas c, String name, RectF dst, int alpha) {
        Bitmap b = frames.get(name);
        if (b == null || alpha <= 0) return;
        paint.setAlpha(alpha < 0 ? 0 : (alpha > 255 ? 255 : alpha));
        c.drawBitmap(b, new Rect(0, 0, b.getWidth(), b.getHeight()), dst, paint);
        paint.setAlpha(255);
    }

    /** silly 点缀的三角包络：淡入 30% → 淡出 70%，不会突兀跳变。 */
    private int sillyAlpha(long now) {
        if (sillyStart <= 0) return 0;
        long d = now - sillyStart;
        if (d >= SILLY_DUR_MS) return 0;
        float p = d / (float) SILLY_DUR_MS;
        float env = p < 0.30f ? (p / 0.30f) : ((1f - p) / 0.70f);
        return (int) (SILLY_MAX_ALPHA * env);
    }

    /** 常态眨眼包络：淡入 40% → 淡出 60%，最大 alpha 170，是轻微眯眼不是整脸换表情。 */
    private int blinkAlpha(long now) {
        if (blinkStart <= 0) return 0;
        long d = now - blinkStart;
        if (d >= BLINK_DUR_MS) return 0;
        float p = d / (float) BLINK_DUR_MS;
        float env = p < 0.40f ? (p / 0.40f) : ((1f - p) / 0.60f);
        return (int) (BLINK_MAX_ALPHA * env);
    }

    /**
     * 自然的轻微摇晃：两组非谐波低频摆动叠加，主摆相位再被一个更慢的分量调制，
     * 因此没有固定周期的机械感；幅度极小且相邻帧变化 &lt;0.3px，属于呼吸/重心微摆而非闪烁。
     */
    private void updatePose(long now) {
        float t = now / 1000f;
        double tau = 2 * Math.PI;
        float a = (float) (tau * t / 5.7 + 0.42 * Math.sin(tau * t / 13.0));
        float b = (float) (tau * t / 3.9 + 1.1);
        float w = getWidth(), h = getHeight();
        swayX = w * SWAY_X * (0.72f * (float) Math.sin(a)
                + 0.28f * (float) Math.sin(0.63f * b + 0.4f));
        swayY = h * SWAY_Y * (0.65f * (float) Math.sin(b)
                + 0.35f * (float) Math.sin(0.7f * a + 1.3f));
        swayRot = SWAY_ROT * (0.70f * (float) Math.sin(0.8f * a + 0.6f)
                + 0.30f * (float) Math.sin(0.45f * b));
    }

    public void setMood(String m) {
        if (m == null || m.length() == 0) return;
        String v = m.toLowerCase().trim();
        boolean valid = false;
        for (String s : MOODS) if (s.equals(v)) { valid = true; break; }
        if (!valid) return;
        if (!v.equals(mood)) {
            mood = v;
            moodAt = SystemClock.elapsedRealtime();
            invalidate();     // 心情变化才重绘一次；常态由 renderLoop 接管
        }
    }

    public void setState(String s) {
        if (s != null) robotState = s;   // 状态由布局右上角 TextView 显示，不触发重绘
    }

    public void setTalking(boolean t) {
        if (t == talking) return;
        talking = t;
        long now = SystemClock.elapsedRealtime();
        if (t) {
            smoothLevel = mouthLevel;
            sillyStart = 0;
            nextSillyAt = now + 1200;
            blinkStart = 0;              // 说话时由 silly 负责眼睛动作，不叠眨眼
        } else {
            mouthLevel = 0f;
            smoothLevel = 0f;
            sillyStart = 0;
            blinkStart = 0;
            nextBlinkAt = now + 1200;
        }
        // 只把渲染节拍立即切到对应档位，循环本身始终唯一
        handler.removeCallbacks(renderLoop);
        handler.post(renderLoop);
    }

    /** 由 MainActivity 的 UI 循环把 BridgeService.mouthLevel 传进来（说话时 40ms 一次）。 */
    public void setMouthLevel(float level) {
        float v = level < 0 ? 0f : (level > 1f ? 1f : level);
        mouthLevel = v;      // 重绘统一由 renderLoop 驱动，避免双重 invalidate
    }

    public String getMood() { return mood; }
    public String getCurrentFrame() { return talking ? "lipsync" : baseFrame(); }

    /** 唯一的动画循环：常态算位姿 + 眨眼调度；说话时做口型低通与 silly 调度。 */
    private final Runnable renderLoop = new Runnable() {
        @Override public void run() {
            long now = SystemClock.elapsedRealtime();
            updatePose(now);
            long tick;
            if (talking) {
                float target = mouthLevel;
                smoothLevel += (target - smoothLevel) * 0.35f;
                if (Math.abs(target - smoothLevel) < 0.01f) smoothLevel = target;
                if (sillyStart > 0) {
                    if (now - sillyStart >= SILLY_DUR_MS) {
                        sillyStart = 0;
                        nextSillyAt = now + 1800 + (now % 1200);   // 1.8~3.0s，一句里 1~2 次
                    }
                } else if (now >= nextSillyAt && smoothLevel > 0.12f) {
                    sillyStart = now;                              // 只在有声音时做鬼脸
                }
                tick = TALK_TICK_MS;
            } else {
                if (blinkStart > 0) {
                    if (now - blinkStart >= BLINK_DUR_MS) {
                        blinkStart = 0;
                        nextBlinkAt = now + 2800 + (now % 2600);   // 2.8~5.4s，不规则间隔
                    }
                } else if (now >= nextBlinkAt) {
                    blinkStart = now;
                }
                tick = blinkStart > 0 ? ACTION_TICK_MS : IDLE_TICK_MS;
            }
            invalidate();
            handler.postDelayed(this, tick);
        }
    };

    /** 低频状态检查：保留「9 秒无新心情自然回落」，但不产生任何逐帧动画。 */
    private final Runnable settleLoop = new Runnable() {
        @Override public void run() {
            long now = SystemClock.elapsedRealtime();
            if (!"neutral".equals(mood) && now - moodAt > 9000 && !talking) setMood("neutral");
            handler.postDelayed(this, 500);
        }
    };

    @Override protected void onDraw(Canvas c) {
        // 所有图层共用同一变换与同一 dst：无 clipRect、无 ROI 边界、无错位
        c.save();
        c.translate(swayX, swayY);
        c.rotate(swayRot, getWidth() / 2f, getHeight() / 2f);
        RectF dst = dstRect();
        long now = SystemClock.elapsedRealtime();
        if (talking) {
            // 连续口型：幅度 0~1 → 3 段，段内相邻两张图整屏 alpha 插值，无硬切边界
            float pos = smoothLevel * 3f;
            int i = (int) pos;
            if (i < 0) i = 0;
            if (i > 2) i = 2;
            float t = pos - i;
            if (t < 0f) t = 0f;
            if (t > 1f) t = 1f;
            drawFrame(c, LIP_FRAMES[i], dst, 255);
            if (t > 0.001f) drawFrame(c, LIP_FRAMES[i + 1], dst, Math.round(255 * t));
            int sa = sillyAlpha(now);
            if (sa > 0) drawFrame(c, "silly", dst, sa);
        } else {
            drawFrame(c, baseFrame(), dst, 255);
            int ba = blinkAlpha(now);
            if (ba > 0) drawFrame(c, "blink", dst, ba);
        }
        c.restore();
    }

    @Override protected void onDetachedFromWindow() {
        handler.removeCallbacks(settleLoop);
        handler.removeCallbacks(renderLoop);
        for (Bitmap b : frames.values()) if (b != null && !b.isRecycled()) b.recycle();
        frames.clear();
        super.onDetachedFromWindow();
    }
}

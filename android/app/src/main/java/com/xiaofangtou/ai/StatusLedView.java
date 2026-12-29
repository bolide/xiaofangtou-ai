package com.xiaofangtou.ai;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RadialGradient;
import android.graphics.Shader;
import android.util.AttributeSet;
import android.view.View;

/** 屏幕右侧状态光点：静态光晕 + 实心圆点，颜色由系统健康等级决定。
 *  刻意不做任何闪烁/呼吸动画，避免回到第 24 章删掉的「一闪一闪」效果。 */
public class StatusLedView extends View {
    public static final int GRAY = 0;    // 启动中 / 尚未采集到状态
    public static final int GREEN = 1;   // 全部正常
    public static final int CYAN = 2;    // 全部正常，但正在说话/执行动作
    public static final int AMBER = 3;   // 降级：麦克风流/云端能力缺失
    public static final int RED = 4;     // 故障：大脑/中枢离线

    private static final int[] COLORS = {
            0xFF6B8BA8, 0xFF3DE0B0, 0xFF7FE3FF, 0xFFFFC857, 0xFFFF5C77
    };
    private static final String[] LABELS = {"启动中", "正常", "工作中", "降级", "故障"};

    private final Paint glow = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint core = new Paint(Paint.ANTI_ALIAS_FLAG);
    private final Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
    private int level = GRAY;

    public StatusLedView(Context c, AttributeSet a) {
        super(c, a);
        ring.setStyle(Paint.Style.STROKE);
        ring.setStrokeWidth(1.2f);
    }

    public void setLevel(int lv) {
        int n = (lv < 0 || lv >= COLORS.length) ? GRAY : lv;
        if (n != level) {
            level = n;
            invalidate();
        }
    }

    public int getLevel() { return level; }

    public static String label(int lv) {
        return LABELS[(lv < 0 || lv >= LABELS.length) ? GRAY : lv];
    }

    public static int color(int lv) {
        return COLORS[(lv < 0 || lv >= COLORS.length) ? GRAY : lv];
    }

    @Override
    protected void onDraw(Canvas canvas) {
        super.onDraw(canvas);
        float cx = getWidth() / 2f;
        float cy = getHeight() / 2f;
        float r = Math.min(getWidth(), getHeight()) / 2f;
        int c = COLORS[level];
        int cr = Color.red(c), cg = Color.green(c), cb = Color.blue(c);

        // 外圈柔光：中心半透明 → 边缘全透明，纯静态
        glow.setShader(new RadialGradient(cx, cy, r,
                Color.argb(120, cr, cg, cb), Color.argb(0, cr, cg, cb),
                Shader.TileMode.CLAMP));
        canvas.drawCircle(cx, cy, r, glow);

        // 实心光点 + 一圈细亮边，保证在深蓝背景上有边界
        core.setColor(c);
        canvas.drawCircle(cx, cy, r * 0.44f, core);
        ring.setColor(Color.argb(110, 255, 255, 255));
        canvas.drawCircle(cx, cy, r * 0.44f, ring);
    }
}

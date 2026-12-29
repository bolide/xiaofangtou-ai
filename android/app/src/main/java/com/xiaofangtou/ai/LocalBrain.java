package com.xiaofangtou.ai;

import android.content.Context;
import android.util.Log;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 设备端本地小模型（规则意图引擎 + 长期记忆），拔掉数据线、无外网时仍可完成对话与动作。
 *
 *  移植自 PC 大脑 brain/providers/llm.py 的 MockLLM 与 brain/memory.py 的关键事实/问答逻辑，
 *  记忆以 JSON 文件持久化在应用私有目录，重启/断电不丢。 */
public class LocalBrain {
    private static final String TAG = "XFT.LocalBrain";
    private static final String FILE = "xft_local_memory.json";
    private final Context ctx;
    private final JSONObject mem = new JSONObject();

    public static class Result {
        public String reply = "";
        public String action = "none";
        public JSONObject args = new JSONObject();
        public String mood = "";
        public String engine = "local-intent";
    }

    public LocalBrain(Context ctx) {
        this.ctx = ctx;
        load();
    }

    private void load() {
        File f = new File(ctx.getFilesDir(), FILE);
        if (!f.exists()) return;
        try {
            String s = new String(readAll(new java.io.FileInputStream(f)), "UTF-8");
            JSONObject o = new JSONObject(s);
            java.util.Iterator<String> it = o.keys();
            while (it.hasNext()) {
                String k = it.next();
                mem.put(k, o.getString(k));
            }
        } catch (Throwable t) {
            Log.w(TAG, "load memory: " + t);
        }
    }

    private void save() {
        try {
            File f = new File(ctx.getFilesDir(), FILE);
            FileOutputStream os = new FileOutputStream(f);
            os.write(mem.toString().getBytes("UTF-8"));
            os.flush();
            os.close();
        } catch (Throwable t) {
            Log.w(TAG, "save memory: " + t);
        }
    }

    public synchronized String get(String key) {
        return mem.optString(key, "");
    }

    public synchronized void set(String key, String value) {
        try {
            mem.put(key, value);
            save();
        } catch (Exception ignored) {}
    }

    /** 注入远程大模型 system prompt 的长期记忆摘要。 */
    public String contextPrompt() {
        StringBuilder sb = new StringBuilder("【长期记忆】\n");
        if (mem.has("用户称呼")) sb.append("- 用户称呼：").append(mem.optString("用户称呼")).append('\n');
        if (mem.has("喜好")) sb.append("- 喜好：").append(mem.optString("喜好")).append('\n');
        if (mem.has("最近看到的物体")) sb.append("- 最近看到的物体：").append(mem.optString("最近看到的物体")).append('\n');
        return sb.toString();
    }

    /** 事实抽取：疑问句一律跳过，避免「我叫什么来着」被误记成名字；只取短实体。 */
    public synchronized void remember(String text) {
        String t = text == null ? "" : text.trim();
        if (t.length() < 2 || t.length() > 60) return;
        if (t.contains("吗") || t.contains("呢") || t.contains("什么") || t.contains("啥")
                || t.contains("谁") || t.contains("哪") || t.contains("多少") || t.contains("？")
                || t.contains("?")) return;

        Matcher m = Pattern.compile("(?:我(?:的)?名字(?:叫|是)|我叫|我是|叫我)([\\u4e00-\\u9fa5A-Za-z0-9]{1,8})").matcher(t);
        if (m.find()) {
            String v = m.group(1);
            if (!v.matches("(小方头|机器人|谁|什么|啥|一个|一只|好|坏|来着|的)")) {
                set("用户称呼", v);
                Log.i(TAG, "remember name=" + v);
            }
        }
        m = Pattern.compile("我(?:最)?(?:喜欢|爱)([\\u4e00-\\u9fa5A-Za-z0-9]{1,10})").matcher(t);
        if (m.find()) {
            String v = m.group(1).replaceAll("(的|呀|啊|呢|吧|哦|啦)$", "");
            if (v.length() >= 1 && !v.matches("(什么|啥|什么来着|你|他|她|它|这个|那个)")) {
                set("喜好", v);
                Log.i(TAG, "remember likes=" + v);
            }
        }
    }

    /** 记忆类问题直接应答，保证离线时也能「记得住」。 */
    private String memoryAnswer(String t) {
        String name = get("用户称呼");
        String likes = get("喜好");
        String obj = get("最近看到的物体");
        if (t.contains("我叫什么") || t.contains("我的名字") || t.contains("记得我叫")
                || t.contains("我叫啥") || t.contains("还记得我吗") || t.contains("记得我是谁")
                || t.contains("我是谁")) {
            return name.isEmpty() ? "你还没告诉我名字呢，说一声我就记住啦～" : "你叫" + name + "呀，我记得呢～";
        }
        if (t.contains("我喜欢什么") || t.contains("我的喜好") || t.contains("记得我喜欢")
                || t.contains("我爱什么")) {
            return likes.isEmpty() ? "你还没跟我说过喜欢什么呢～" : "你跟我说过喜欢" + likes + "～";
        }
        if (t.contains("刚才看到") || t.contains("刚才那个") || t.contains("上次看到")
                || t.contains("还记得那个") || t.contains("刚才认出")) {
            return obj.isEmpty() ? "" : "刚才我看到的是" + obj + "～";
        }
        return "";
    }

    private static int cnNum(String s) {
        switch (s) {
            case "一": return 1;
            case "两": case "二": return 2;
            case "三": return 3;
            case "四": return 4;
            case "五": return 5;
            case "六": return 6;
            case "七": return 7;
            case "八": return 8;
            case "九": return 9;
            case "十": return 10;
            default:
                try { return Integer.parseInt(s); } catch (Exception e) { return 0; }
        }
    }

    private static String firstNum(String t) {
        Matcher m = Pattern.compile("\\d+|[一二两三四五六七八九十]").matcher(t);
        return m.find() ? m.group() : "";
    }

    /** 本地意图解析：返回回复文本 + 待执行动作（由 BridgeService 本机执行）。 */
    public synchronized Result respond(String text) {
        Result r = new Result();
        String t = text == null ? "" : text.trim();
        String low = t.toLowerCase(Locale.ROOT);
        remember(t);

        String memAns = memoryAnswer(t);
        if (!memAns.isEmpty()) {
            r.reply = memAns;
            r.engine = "local-memory";
            return r;
        }

        // 拟人动作（优先级高于泛化「走/转/点头」单词）
        String[][] gestures = {
                {"nod", "点头"}, {"shake", "摇头"}, {"bow", "鞠躬"}, {"greet", "打招呼|挥挥手|挥手|你好呀"},
                {"look_around", "左右看看|东张西望|看看左右"}, {"dance", "跳舞|跳个舞"}, {"spin", "转个圈|转圈"}
        };
        for (String[] g : gestures) {
            for (String kw : g[1].split("\\|")) {
                if (t.contains(kw) && !t.contains("什么") && !t.contains("吗")) {
                    r.reply = "看我的～";
                    r.action = "gesture";
                    try { r.args.put("name", g[0]); } catch (Exception ignored) {}
                    r.mood = "happy";
                    return r;
                }
            }
        }

        if (t.contains("左手") || t.contains("右手") || t.contains("手臂") || t.contains("抬手")
                || t.contains("举起手") || t.contains("小手") || t.contains("胳膊")) {
            r.reply = "我没有可以动的小手，只能点点头、摇摇头，或者转转轮子～";
            return r;
        }

        if (t.contains("停下") || t.contains("别动") || t.contains("急停") || t.contains("站住")
                || low.contains("stop")) {
            r.reply = "好，我停下来了。";
            r.action = "stop";
            return r;
        }

        // 步数化移动（1 秒一步，每步前检查前方障碍）
        Matcher stepM = Pattern.compile("(\\d+|[一二两三四五六七八九十])\\s*步").matcher(t);
        if (stepM.find() && (t.contains("走") || t.contains("前进") || t.contains("往前") || t.contains("向前")
                || t.contains("后退") || t.contains("往后") || t.contains("向后") || t.contains("退后")
                || t.contains("移动"))) {
            int steps = Math.min(10, Math.max(1, cnNum(stepM.group(1))));
            String dir = "forward";
            if (t.contains("左") && !t.contains("左转")) dir = "left";
            else if (t.contains("右") && !t.contains("右转")) dir = "right";
            else if (t.contains("后退") || t.contains("往后") || t.contains("向后") || t.contains("退后")
                    || t.contains("倒退") || low.contains("back")) dir = "back";
            String zh = "forward".equals(dir) ? "往前" : "back".equals(dir) ? "往后"
                    : "left".equals(dir) ? "往左" : "往右";
            r.reply = "好，" + zh + "走" + steps + "步，我看着前面～";
            r.action = "navigate";
            try {
                r.args.put("direction", dir);
                r.args.put("steps", steps);
                r.args.put("avoid", !t.contains("别绕") && !t.contains("不绕"));
            } catch (Exception ignored) {}
            return r;
        }

        if (t.contains("看不清") || t.contains("模糊") || t.contains("对焦") || t.contains("聚焦")) {
            r.reply = "我调调焦距～";
            r.action = "describe";
            return r;
        }
        if (t.contains("前面有东西吗") || t.contains("前面有没有东西") || t.contains("有障碍")
                || t.contains("挡路") || t.contains("查一下障碍")) {
            r.reply = "我看看前面～";
            r.action = "describe";
            return r;
        }
        if (t.contains("看看") || t.contains("看见") || t.contains("观察") || t.contains("前面有什么")
                || t.contains("周围") || t.contains("描述") || t.contains("拍张") || low.contains("what do you see")) {
            r.reply = "我来看看～";
            r.action = "describe";
            return r;
        }
        if (t.contains("手里") || t.contains("手上") || t.contains("拿着") || t.contains("举着")
                || t.contains("这是什么") || t.contains("认一下") || t.contains("认一认")
                || t.contains("识别") || t.contains("什么来着")) {
            r.reply = "让我用本地小模型认一下～";
            r.action = "capture";
            return r;
        }

        if (t.contains("前进") || t.contains("往前") || t.contains("向前") || t.contains("后退")
                || t.contains("往后") || t.contains("向后") || t.contains("倒退") || t.contains("退后")
                || low.contains("move") || low.contains("forward") || low.contains("back")) {
            boolean back = t.contains("后退") || t.contains("往后") || t.contains("向后")
                    || t.contains("倒退") || t.contains("退后") || low.contains("back");
            String ns = firstNum(t);
            double dist = ns.isEmpty() ? 30 : cnNum(ns);
            if (dist <= 0) dist = 30;
            if (t.contains("米") && dist < 10) dist *= 100;
            r.reply = "收到，" + (back ? "后退" : "前进") + (int) dist + "厘米。";
            r.action = "move";
            try { r.args.put("dist", dist); r.args.put("speed", back ? -8 : 8); } catch (Exception ignored) {}
            return r;
        }

        if (t.contains("左转") || t.contains("右转") || t.contains("转向") || t.contains("转")
                || low.contains("turn")) {
            boolean left = t.contains("左") || low.contains("left");
            String ns = firstNum(t);
            int angle = ns.isEmpty() ? 90 : cnNum(ns);
            if (angle <= 0) angle = 90;
            r.reply = "好，" + (left ? "左" : "右") + "转" + angle + "度。";
            r.action = "turn";
            try { r.args.put("angle", left ? angle : -angle); r.args.put("speed", 60); } catch (Exception ignored) {}
            return r;
        }

        if (t.contains("抬头") || t.contains("低头") || t.contains("点头") || low.contains("head")) {
            boolean down = t.contains("低头") || low.contains("down");
            r.reply = down ? "低头看看～" : "好～";
            r.action = "head";
            try { r.args.put("angle", down ? -15 : 15); } catch (Exception ignored) {}
            return r;
        }

        if (t.contains("鬼脸") || t.contains("眨眨眼") || t.contains("笑一个") || t.contains("做个表情")) {
            r.reply = "看我的～";
            r.mood = "silly";
            return r;
        }

        if (t.contains("几点") || t.contains("现在时间") || t.contains("今天几号") || t.contains("星期几")) {
            String fmt = t.contains("几号") || t.contains("星期") ? "M月d日 EEEE" : "H点m分";
            r.reply = "现在是" + new SimpleDateFormat(fmt, Locale.CHINA).format(new Date()) + "～";
            return r;
        }

        if (t.contains("你好") || low.contains("hi") || low.contains("hello")
                || t.contains("你是谁") || t.contains("叫什么") || t.contains("醒来") || t.contains("开机")) {
            r.reply = "你好呀，我是小方头，能看、能听、还能到处走，有什么需要？";
            r.mood = "smile";
            return r;
        }

        if (t.contains("谢谢你") || t.contains("谢谢") || t.contains("棒")) {
            r.reply = "不客气～能帮到你我很开心！";
            r.mood = "happy";
            return r;
        }

        if (t.contains("晚安") || t.contains("拜拜") || t.contains("再见")) {
            r.reply = "拜拜，随时叫我哦～";
            r.mood = "smile";
            return r;
        }

        // 未命中规则：给一句自然回应，绝不静默，并说明当前离线能力边界
        String[] fallback = {"嗯嗯，我听到啦～", "好呀，我记住了～", "嗯，我在呢～", "收到～"};
        r.reply = fallback[Math.abs(t.hashCode()) % fallback.length];
        r.engine = "local-fallback";
        return r;
    }

    private static byte[] readAll(java.io.InputStream is) throws Exception {
        java.io.ByteArrayOutputStream bos = new java.io.ByteArrayOutputStream();
        byte[] buf = new byte[2048];
        int n;
        while ((n = is.read(buf)) > 0) bos.write(buf, 0, n);
        is.close();
        return bos.toByteArray();
    }
}

package com.xiaofangtou.ai;

import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Base64;
import java.util.HashMap;
import java.util.Map;

/** Wi-Fi 直连 DeepSeek（OpenAI 兼容接口），不经过 PC 大脑。
 *  文本对话与开放词表视觉共用同一把设备端密钥；失败返回 null，由本地引擎兜底。 */
public class DeepSeekClient {
    private static final String TAG = "XFT.DeepSeek";
    private static final String PERSONA =
            "你是「小方头」，一个可爱、活泼的 3D 小男孩机器人，能看、能听、能走，没有可活动的手臂。" +
            "用简短、自然、口语化的中文回答，一般不超过 40 字，可适当带「～」表达亲切感。" +
            "不要输出括号动作说明、markdown 或工具名。不要编造自己没做的事。";

    private static Map<String, String> auth(Config cfg) {
        Map<String, String> h = new HashMap<>();
        h.put("Authorization", "Bearer " + cfg.llmApiKey);
        h.put("Content-Type", "application/json; charset=utf-8");
        return h;
    }

    private static String base(Config cfg) {
        String b = cfg.llmApiBase == null ? "https://api.deepseek.com" : cfg.llmApiBase.trim();
        return b.replaceAll("/+$", "") + "/chat/completions";
    }

    public static boolean available(Config cfg) {
        return cfg != null && cfg.remoteLlmEnabled && cfg.llmApiKey != null
                && cfg.llmApiKey.startsWith("sk-") && cfg.llmApiKey.length() > 15;
    }

    /** 对话：带长期记忆上下文与最近几轮历史；返回纯文本回复，失败返回 null。 */
    public static String chat(Config cfg, String memoryContext, String userText, JSONArray history) {
        if (!available(cfg)) return null;
        try {
            JSONObject sys = new JSONObject();
            sys.put("role", "system");
            sys.put("content", PERSONA + "\n" + (memoryContext == null ? "" : memoryContext));
            JSONArray msgs = new JSONArray();
            msgs.put(sys);
            if (history != null) {
                int from = Math.max(0, history.length() - 6);
                for (int i = from; i < history.length(); i++) msgs.put(history.get(i));
            }
            JSONObject u = new JSONObject();
            u.put("role", "user");
            u.put("content", userText);
            msgs.put(u);

            JSONObject payload = new JSONObject();
            payload.put("model", cfg.llmModel == null || cfg.llmModel.isEmpty() ? "deepseek-flash" : cfg.llmModel);
            payload.put("temperature", 0.3);
            payload.put("messages", msgs);
            payload.put("thinking", new JSONObject().put("type", "disabled"));

            HttpUtil.Reply r = HttpUtil.postJson(base(cfg), payload.toString(), 12000, auth(cfg));
            if (r.code != 200) {
                Log.w(TAG, "chat http=" + r.code + " body=" + r.body.substring(0, Math.min(200, r.body.length())));
                return null;
            }
            JSONObject jo = new JSONObject(r.body);
            JSONArray choices = jo.optJSONArray("choices");
            if (choices == null || choices.length() == 0) return null;
            String content = choices.getJSONObject(0).optJSONObject("message").optString("content", "").trim();
            if (content.isEmpty()) {
                content = choices.getJSONObject(0).optJSONObject("message").optString("reasoning_content", "").trim();
            }
            if (!content.isEmpty()) Log.i(TAG, "chat ok: " + content);
            return content.isEmpty() ? null : content;
        } catch (Throwable t) {
            Log.w(TAG, "chat: " + t);
            return null;
        }
    }

    /** 开放词表视觉：把 JPEG base64 发给 DeepSeek VLM，返回「物体名。特征描述」或 null。 */
    public static String describeImage(Config cfg, byte[] jpeg, String question) {
        if (!available(cfg) || jpeg == null || jpeg.length < 500) return null;
        try {
            String b64 = Base64.getEncoder().encodeToString(jpeg);
            JSONObject img = new JSONObject();
            img.put("type", "image_url");
            img.put("image_url", new JSONObject().put("url", "data:image/jpeg;base64," + b64));
            JSONArray content = new JSONArray();
            content.put(new JSONObject().put("type", "text").put("text",
                    "用中文简洁描述图中最靠近镜头的物体，一句话不超过 30 字，先说物体名称再说颜色形状特征；"
                    + "看不清就只回答「看不清」。" + (question == null ? "" : " 用户问：" + question)));
            content.put(img);
            JSONObject u = new JSONObject().put("role", "user").put("content", content);
            JSONArray msgs = new JSONArray();
            msgs.put(new JSONObject().put("role", "system").put("content", PERSONA));
            msgs.put(u);

            JSONObject payload = new JSONObject();
            payload.put("model", cfg.llmModel == null || cfg.llmModel.isEmpty() ? "deepseek-flash" : cfg.llmModel);
            payload.put("temperature", 0.1);
            payload.put("messages", msgs);
            payload.put("thinking", new JSONObject().put("type", "disabled"));

            HttpUtil.Reply r = HttpUtil.postJson(base(cfg), payload.toString(), 20000, auth(cfg));
            if (r.code != 200) {
                Log.w(TAG, "vlm http=" + r.code + " body=" + r.body.substring(0, Math.min(200, r.body.length())));
                return null;
            }
            JSONObject jo = new JSONObject(r.body);
            JSONArray choices = jo.optJSONArray("choices");
            if (choices == null || choices.length() == 0) return null;
            String s = choices.getJSONObject(0).optJSONObject("message").optString("content", "").trim();
            if (s.isEmpty() || s.contains("看不清")) return null;
            return s;
        } catch (Throwable t) {
            Log.w(TAG, "describeImage: " + t);
            return null;
        }
    }
}

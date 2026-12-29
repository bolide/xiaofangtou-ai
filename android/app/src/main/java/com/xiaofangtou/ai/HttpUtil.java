package com.xiaofangtou.ai;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

public class HttpUtil {
    public static class Reply {
        public int code;
        public String body;
        public byte[] bytes;
    }

    public static Reply request(String method, String url, byte[] body, String contentType, int timeoutMs) {
        return request(method, url, body, contentType, timeoutMs, null);
    }

    /** 带自定义请求头的请求（DeepSeek 需要 Authorization: Bearer）。 */
    public static Reply request(String method, String url, byte[] body, String contentType, int timeoutMs,
                                java.util.Map<String, String> headers) {
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) new URL(url).openConnection();
            conn.setRequestMethod(method);
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setDoInput(true);
            if (headers != null) {
                for (java.util.Map.Entry<String, String> e : headers.entrySet()) {
                    conn.setRequestProperty(e.getKey(), e.getValue());
                }
            }
            if (body != null) {
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", contentType);
                conn.setFixedLengthStreamingMode(body.length);
                OutputStream os = conn.getOutputStream();
                os.write(body);
                os.flush();
                os.close();
            }
            Reply r = new Reply();
            r.code = conn.getResponseCode();
            InputStream is = r.code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            r.bytes = readAll(is);
            r.body = r.bytes == null ? "" : new String(r.bytes, StandardCharsets.UTF_8);
            return r;
        } catch (Exception e) {
            Reply r = new Reply();
            r.code = -1;
            r.body = e.toString();
            return r;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    public static Reply get(String url, int timeoutMs) {
        return request("GET", url, null, null, timeoutMs);
    }

    public static Reply postJson(String url, String json, int timeoutMs) {
        return request("POST", url, json.getBytes(StandardCharsets.UTF_8), "application/json; charset=utf-8", timeoutMs);
    }

    public static Reply postJson(String url, String json, int timeoutMs, java.util.Map<String, String> headers) {
        return request("POST", url, json.getBytes(StandardCharsets.UTF_8), "application/json; charset=utf-8", timeoutMs, headers);
    }

    public static Reply postBytes(String url, byte[] data, String contentType, int timeoutMs) {
        return request("POST", url, data, contentType, timeoutMs);
    }

    private static byte[] readAll(InputStream is) throws Exception {
        if (is == null) return new byte[0];
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = is.read(buf)) > 0) bos.write(buf, 0, n);
        is.close();
        return bos.toByteArray();
    }
}

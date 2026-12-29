package com.xiaofangtou.ai;

import android.graphics.ImageFormat;
import android.graphics.Rect;
import android.graphics.YuvImage;
import android.hardware.Camera;
import android.os.Handler;
import android.os.HandlerThread;
import android.util.Log;

import java.io.ByteArrayOutputStream;
import java.util.List;

/** Camera1 低开销取帧：NV21 -> JPEG -> POST /api/frame。 */
public class CameraCapture {
    private static final String TAG = "XFT.Camera";
    private final Config cfg;
    private final Handler worker;
    private Camera camera;
    private volatile boolean running = false;
    private volatile long lastSent = 0;
    private volatile float currentFps = 1.0f;
    private volatile byte[] latestJpeg = null;
    private volatile long latestTs = 0;
    private volatile boolean released = false;
    private byte[] buffer;

    public CameraCapture(Config cfg) {
        this.cfg = cfg;
        HandlerThread ht = new HandlerThread("xft-camera");
        ht.start();
        this.worker = new Handler(ht.getLooper());
    }

    public void setFps(float fps) {
        this.currentFps = fps;
    }

    public void start() {
        if (running) return;
        running = true;
        worker.post(new Runnable() {
            @Override public void run() {
                try {
                    camera = Camera.open(0);
                    Camera.Parameters p = camera.getParameters();
                    // 端侧 EfficientDet-Lite0 需要足够像素才能看清手持小物体：
                    // 旧逻辑只取 <=400x320（实测 352x288 / JPEG 12KB），细节丢失导致置信度低。
                    // 优先 640x480，退而求其次取不超过 640x480 的最大预览尺寸。
                    Camera.Size best = null;
                    List<Camera.Size> sizes = p.getSupportedPreviewSizes();
                    if (sizes != null) {
                        for (Camera.Size s : sizes) {
                            if (s.width == 640 && s.height == 480) { best = s; break; }
                            if (s.width <= 640 && s.height <= 480
                                    && (best == null || s.width * s.height > best.width * best.height)) best = s;
                        }
                    }
                    if (best == null) best = p.getPreviewSize();
                    p.setPreviewSize(best.width, best.height);
                    p.setPreviewFormat(ImageFormat.NV21);
                    // 硬件支持 continuous-video/auto/macro/fullscan（dumpsys 已确认）。
                    // 旧代码完全没设对焦模式，用默认单次 auto，物体远近变化后不会重新合焦。
                    List<String> modes = p.getSupportedFocusModes();
                    String focus = null;
                    if (modes != null) {
                        for (String want : new String[]{Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO,
                                Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE,
                                Camera.Parameters.FOCUS_MODE_AUTO}) {
                            if (modes.contains(want)) { focus = want; break; }
                        }
                    }
                    if (focus != null) p.setFocusMode(focus);
                    camera.setParameters(p);
                    Log.i(TAG, "focus mode=" + (focus == null ? "default" : focus));
                    camera.setPreviewTexture(new android.graphics.SurfaceTexture(0));
                    int bufSize = best.width * best.height * ImageFormat.getBitsPerPixel(ImageFormat.NV21) / 8;
                    buffer = new byte[bufSize];
                    camera.addCallbackBuffer(buffer);
                    final Camera.Size fixedSize = best;
                    camera.setPreviewCallbackWithBuffer(new Camera.PreviewCallback() {
                        @Override public void onPreviewFrame(byte[] data, Camera cam) {
                            long now = System.currentTimeMillis();
                            long interval = (long) (1000f / Math.max(0.2f, currentFps));
                            byte[] jpeg = null;
                            if (now - lastSent >= interval) {
                                lastSent = now;
                                jpeg = toJpeg(data, fixedSize.width, fixedSize.height);
                            }
                            cam.addCallbackBuffer(buffer);
                            if (jpeg != null) {
                                latestJpeg = jpeg;
                                latestTs = now;
                                final byte[] payload = jpeg;
                                worker.post(new Runnable() {
                                    @Override public void run() {
                                        HttpUtil.postBytes(cfg.baseUrl() + "/api/frame?device_id=" + cfg.deviceId,
                                                payload, "image/jpeg", 4000);
                                    }
                                });
                            }
                        }
                    });
                    camera.startPreview();
                    // 部分 MTK HAL 的 continuous-video 实际不重新合焦，周期性触发一次主动对焦兜底
                    final Camera cam = camera;
                    worker.postDelayed(new Runnable() {
                        @Override public void run() {
                            if (!running || camera != cam || cam == null) return;
                            try { cam.autoFocus(null); } catch (Exception ignored) {}
                            worker.postDelayed(this, 2500);
                        }
                    }, 2000);
                    Log.i(TAG, "camera started " + best.width + "x" + best.height);
                } catch (Exception e) {
                    Log.w(TAG, "camera start failed: " + e);
                    running = false;
                }
            }
        });
    }

    private static byte[] toJpeg(byte[] nv21, int w, int h) {
        try {
            YuvImage img = new YuvImage(nv21, ImageFormat.NV21, w, h, null);
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            img.compressToJpeg(new Rect(0, 0, w, h), 85, bos);
            return bos.toByteArray();
        } catch (Exception e) {
            return null;
        }
    }

    /** 最近一帧 JPEG（供设备端小模型本地识别，不再另开摄像头）。 */
    public byte[] captureLatest() {
        return latestJpeg;
    }

    public long latestTimestamp() {
        return latestTs;
    }

    /** 临时释放摄像头给 XRobotHub 的 /detect 使用，之后可 resume。 */
    public void releaseTemporarily() {
        if (released) return;
        released = true;
        worker.post(new Runnable() {
            @Override public void run() {
                try {
                    if (camera != null) {
                        camera.setPreviewCallbackWithBuffer(null);
                        camera.stopPreview();
                        camera.release();
                        camera = null;
                    }
                    Log.i(TAG, "camera temporarily released");
                } catch (Exception ignored) {}
            }
        });
    }

    public void resume() {
        if (!released) return;
        released = false;
        running = false;
        start();
    }

    public boolean isReleased() {
        return released;
    }

    public void stop() {
        running = false;
        worker.post(new Runnable() {
            @Override public void run() {
                try {
                    if (camera != null) {
                        camera.setPreviewCallbackWithBuffer(null);
                        camera.stopPreview();
                        camera.release();
                        camera = null;
                    }
                } catch (Exception ignored) {}
            }
        });
    }
}

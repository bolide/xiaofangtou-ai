package com.xiaofangtou.ai;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Bundle;
import android.os.Handler;
import android.util.Log;
import android.view.View;
import android.view.WindowManager;
import android.widget.ImageView;
import android.widget.TextView;

/** 多元素材展示：全屏图片/文字卡片，到时自动关闭并回到拟人脸蛋界面。 */
public class MediaActivity extends Activity {
    private static final String TAG = "XFT.Media";
    private final Handler handler = new Handler();
    private Runnable closeTask;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setContentView(R.layout.activity_media);

        ImageView image = findViewById(R.id.mediaImage);
        TextView title = findViewById(R.id.mediaTitle);
        TextView caption = findViewById(R.id.mediaCaption);
        TextView hint = findViewById(R.id.mediaHint);

        String mediaType = getIntent().getStringExtra("media_type");
        if (mediaType == null || mediaType.length() == 0) mediaType = "image";
        String t = getIntent().getStringExtra("title");
        String text = getIntent().getStringExtra("card_text");
        String path = getIntent().getStringExtra("path");
        int duration = getIntent().getIntExtra("duration_ms", 4000);
        if (duration < 500) duration = 500;
        if (duration > 30000) duration = 30000;

        title.setText(t == null || t.length() == 0 ? "素材展示" : t);
        caption.setText(text == null ? "" : text);
        hint.setText((duration / 1000) + " 秒后自动关闭 · 点击可提前关闭");

        if ("card".equals(mediaType)) {
            image.setVisibility(View.GONE);
            caption.setTextSize(20);
        } else {
            Bitmap bm = null;
            if (path != null && path.length() > 0) {
                bm = BitmapFactory.decodeFile(path);
            }
            if (bm != null) {
                image.setImageBitmap(bm);
                Log.i(TAG, "show image: " + bm.getWidth() + "x" + bm.getHeight()
                        + " duration=" + duration + "ms title=" + t);
            } else {
                caption.setText("图片没加载出来");
                Log.w(TAG, "image decode failed, path=" + path);
            }
        }

        final Runnable task = new Runnable() {
            @Override public void run() { finish(); }
        };
        closeTask = task;
        handler.postDelayed(task, duration);
        findViewById(android.R.id.content).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { finish(); }
        });
    }

    @Override
    protected void onDestroy() {
        if (closeTask != null) handler.removeCallbacks(closeTask);
        super.onDestroy();
    }
}

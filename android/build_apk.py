#!/usr/bin/env python3
"""用 Android SDK build-tools 直接编译并签名机器人端桥接 APK（无需 Gradle）。

用法：
  XFT_DEV_DIR=<sdk/jdk/签名密钥目录> python android/build_apk.py
  必需环境变量：XFT_DEV_DIR（或 --sdk/--java/--pk8/--pem 显式指定）
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app"
SRC = APP / "src" / "main"
DEV = Path(os.environ.get("XFT_DEV_DIR", str(Path.home() / "xiaofangtou-dev")))
# AOSP 公开 test-key 约定口令；私有签名密钥请用环境变量覆盖，不要写进仓库
KEYSTORE_PASS = os.environ.get("XFT_KEYSTORE_PASS", "android")


def run(cmd: list[str], cwd: Path | None = None) -> str:
    print("+", " ".join(str(c) for c in cmd), flush=True)
    res = subprocess.run([str(c) for c in cmd], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(res.stdout[-4000:])
        print(res.stderr[-4000:], file=sys.stderr)
        raise RuntimeError(f"命令失败({res.returncode}): {cmd[0]}")
    return res.stdout + res.stderr


def find_tool(sdk: Path, tool: str) -> Path:
    bt = sdk / "build-tools"
    versions = sorted([p for p in bt.iterdir() if p.is_dir()], reverse=True) if bt.exists() else []
    for v in versions:
        for suffix in (".exe", ".bat", "") if os.name == "nt" else ("",):
            exe = v / (tool + suffix)
            if exe.exists():
                return exe
    raise FileNotFoundError(f"未找到 {tool}，请先安装 Android SDK build-tools")


def convert_key(pk8: Path, pem: Path, p12: Path) -> Path:
    if p12.exists():
        return p12
    key = p12.with_suffix(".key")
    run(["openssl", "pkcs8", "-in", pk8, "-inform", "DER", "-nocrypt", "-out", key])
    run(["openssl", "pkcs12", "-export", "-inkey", key, "-in", pem, "-out", p12,
         "-passout", "pass:" + KEYSTORE_PASS, "-name", "platform"])
    key.unlink(missing_ok=True)
    return p12


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sdk", default=str(DEV / "android-sdk"))
    ap.add_argument("--java", default=str(DEV / "jdk17"))
    ap.add_argument("--pk8", default=str(DEV / "platform.pk8"))
    ap.add_argument("--pem", default=str(DEV / "platform.x509.pem"))
    ap.add_argument("--out", default=str(ROOT.parent / "deploy" / "assets" / "XiaoFangTouAIBridge.apk"))
    ap.add_argument("--unsigned", action="store_true", help="仅生成 debug 签名（无法获取平台权限，但本 APP 走 HTTP 不依赖该权限）")
    args = ap.parse_args()

    sdk = Path(args.sdk)
    java = Path(args.java)
    android_jar = sdk / "platforms" / "android-27" / "android.jar"
    if not android_jar.exists():
        # 退回到已安装的最高版本
        plats = sorted((sdk / "platforms").glob("android-*/android.jar"), reverse=True)
        if not plats:
            raise FileNotFoundError("请先安装 Android SDK platforms;android-27")
        android_jar = plats[0]
    print("使用 android.jar:", android_jar)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 原地覆盖旧产物，不做整目录 rmtree（避免触发大批量删除保护）
    build = ROOT / "build"
    for sub in ("res", "gen", "classes", "dex"):
        (build / sub).mkdir(parents=True, exist_ok=True)

    aapt2 = find_tool(sdk, "aapt2")
    zipalign = find_tool(sdk, "zipalign")
    d8_jar = find_tool(sdk, "d8").parent / "lib" / "d8.jar"
    if not d8_jar.exists():
        d8_jar = find_tool(sdk, "d8").parent / "d8.jar"
    apksigner_jar = find_tool(sdk, "apksigner").parent / "lib" / "apksigner.jar"
    if not apksigner_jar.exists():
        apksigner_jar = find_tool(sdk, "apksigner").parent / "apksigner.jar"
    javac = java / "bin" / "javac.exe" if os.name == "nt" else java / "bin" / "javac"
    java_exe = java / "bin" / "java.exe" if os.name == "nt" else java / "bin" / "java"

    # 端侧小模型依赖（TFLite / Task Vision AAR 解出的 classes.jar 与 native so）
    model_dir = ROOT.parent / "deploy" / "assets" / "models"
    standalone_dir = ROOT.parent / "deploy" / "assets" / "models" / "standalone"
    dep_jars = [model_dir / n for n in ("mp.jar", "mpcore.jar", "guava-27.0.1-android.jar",
                                        "protobuf-javalite-4.26.1.jar", "flogger-0.6.jar",
                                        "flogger-system-backend-0.6.jar",
                                        "dt-api.jar", "dt-cct.jar", "dt-runtime.jar",
                                        "javax.inject-1.jar")]
    dep_jars += [standalone_dir / "sherpa.jar", standalone_dir / "kotlin-stdlib.jar"]
    provided_jars = [model_dir / n for n in ("annotation-1.1.0.jar", "auto-value-annotations-1.8.1.jar")]
    classpath = os.pathsep.join([str(android_jar)] + [str(p) for p in dep_jars + provided_jars])
    for p in dep_jars + provided_jars:
        if not p.exists():
            raise FileNotFoundError(f"缺少 TFLite 依赖: {p}")

    # 1. 编译资源（assets 内为端侧视觉与端侧语音模型）
    #    sherpa-onnx 的 Android AssetManager 加载需要未压缩的模型/词典，-0 关闭这些后缀压缩
    build_assets = build / "assets"
    shutil.copytree(SRC / "assets", build_assets, dirs_exist_ok=True)
    st = build_assets / "standalone"
    st.mkdir(parents=True, exist_ok=True)
    # 第 40 章：清理历次端侧 TTS 模型残留，避免 build 目录旧文件撑大 APK
    for old in ("tts_zh_CN-huayan-x_low.onnx", "tts_zh_CN-huayan-x_low.onnx.json",
                "tts_aishell3.onnx", "tts_lexicon.txt", "tts_tokens.txt",
                "tts_phone.fst", "tts_date.fst", "tts_number.fst",
                "chaowen.onnx", "chaowen_lexicon.txt", "chaowen_tokens.txt",
                "chaowen_phone.fst", "chaowen_date.fst", "chaowen_number.fst"):
        p = st / old
        if p.exists():
            p.unlink()
    for name in ("asr_model.int8.onnx", "asr_tokens.txt",
                 "xiaoya.onnx", "xiaoya_lexicon.txt", "xiaoya_tokens.txt",
                 "xiaoya_phone.fst", "xiaoya_date.fst", "xiaoya_number.fst"):
        src_model = standalone_dir / name
        if not src_model.exists():
            raise FileNotFoundError(f"缺少端侧语音模型: {src_model}")
        shutil.copy2(src_model, st / name)
    flata = build / "res" / "res.flata"
    run([aapt2, "compile", "--dir", SRC / "res", "-o", flata])
    base_apk = build / "base.apk"
    link_cmd = [aapt2, "link", "-o", base_apk, "-I", android_jar,
                "--java", build / "gen",
                "--manifest", SRC / "AndroidManifest.xml", flata,
                "--auto-add-overlay", "--min-sdk-version", "21", "--target-sdk-version", "27",
                "--version-code", "35", "--version-name", "2.9.23-lanfast",
                "-0", "onnx", "-0", "txt", "-0", "mvn", "-0", "fst"]
    link_cmd += ["-A", build_assets]
    run(link_cmd)

    # 2. 编译 Java
    sources = sorted(SRC.glob("java/**/*.java")) + sorted((build / "gen").glob("**/R.java"))
    run([javac, "-source", "8", "-target", "8", "-encoding", "UTF-8",
         "-bootclasspath", android_jar, "-classpath", classpath, "-d", build / "classes"] + sources)

    class_files = sorted((build / "classes").rglob("*.class"))
    run([java_exe, "-cp", d8_jar, "com.android.tools.r8.D8",
         "--lib", android_jar, "--min-api", "21", "--output", build / "dex"]
        + class_files + [str(p) for p in dep_jars])
    dex = build / "dex" / "classes.dex"
    if not dex.exists():
        raise FileNotFoundError("d8 未产出 classes.dex")

    # 3. 打包 dex 与 armeabi-v7a native 库
    with zipfile.ZipFile(base_apk, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.write(dex, "classes.dex")
        for so in ("libmediapipe_tasks_vision_jni.so",):
            path = model_dir / "jni" / "armeabi-v7a" / so
            if not path.exists():
                raise FileNotFoundError(f"缺少 native 库: {path}")
            zf.write(path, "lib/armeabi-v7a/" + so, compress_type=zipfile.ZIP_STORED)
        for so in ("libonnxruntime.so", "libonnxruntime4j_jni.so",
                   "libsherpa-onnx-c-api.so", "libsherpa-onnx-cxx-api.so",
                   "libsherpa-onnx-jni.so"):
            path = standalone_dir / "aar_1214" / "jni" / "armeabi-v7a" / so
            if not path.exists():
                raise FileNotFoundError(f"缺少端侧语音 native 库: {path}")
            zf.write(path, "lib/armeabi-v7a/" + so, compress_type=zipfile.ZIP_STORED)

    aligned = build / "aligned.apk"
    # 4KB 页对齐所有未压缩 assets（onnxruntime 在 ARMv7 上直接 mmap 模型权重）
    run([zipalign, "-f", "-p", "4096", base_apk, aligned])

    # 4. 签名（优先 AOSP platform test-key，与系统同签名便于后续调用系统能力）
    if args.unsigned:
        keystore = build / "debug.p12"
        run([java / "bin" / "keytool.exe" if os.name == "nt" else java / "bin" / "keytool",
             "-genkeypair", "-alias", "debug", "-keyalg", "RSA", "-keysize", "2048",
             "-validity", "3650", "-storetype", "PKCS12", "-keystore", keystore,
             "-storepass", KEYSTORE_PASS, "-keypass", KEYSTORE_PASS, "-dname", "CN=XFT Dev"])
        alias = "debug"
    else:
        pk8, pem = Path(args.pk8), Path(args.pem)
        if not pk8.exists() or not pem.exists():
            raise FileNotFoundError(f"缺少 AOSP platform key: {pk8} / {pem}")
        keystore = convert_key(pk8, pem, DEV / "platform.p12")
        alias = "platform"
    run([java_exe, "-jar", apksigner_jar, "sign", "--ks", keystore, "--ks-pass", "pass:" + KEYSTORE_PASS,
         "--ks-key-alias", alias, "--key-pass", "pass:" + KEYSTORE_PASS,
         "--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
         "--out", out, aligned])
    run([java_exe, "-jar", apksigner_jar, "verify", "--print-certs", out])
    print("APK 构建完成:", out, out.stat().st_size, "bytes")


if __name__ == "__main__":
    main()

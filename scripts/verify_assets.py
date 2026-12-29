#!/usr/bin/env python3
"""校验随仓库分发的二进制资产是否完整（模型权重、运行库、ADB 工具）。

用法：
  python scripts/verify_assets.py                     # 校验存在性、最小字节数、sha256
  python scripts/verify_assets.py --write-manifest   # 重新生成 third_party/ASSETS.sha256
  python scripts/verify_assets.py --no-hash         # 只查存在性与大小（更快）

设计目的：onnx 权重在以二进制入库时可能被换行转换、被 LFS 指针替换，
或在设备/服务器之间搬运时被截断。这个脚本在开始构建或部署前给出明确结论。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "third_party" / "ASSETS.sha256"

# (说明, 目录, 文件名元组)。路径与 android/build_apk.py、brain/providers/*.py、
# deploy/check_env.py 的约定完全一致，clone 后无需手工搬运。
GROUPS: list[tuple[str, str, tuple[str, ...]]] = [
    ("PC/服务器大脑 ASR 模型", "models/paraformer-zh-small",
     ("model.int8.onnx", "tokens.txt", "0.wav", "1.wav")),
    ("PC/服务器大脑 TTS 模型", "models/tts-xiaoya",
     ("xiaoya.onnx", "xiaoya_lexicon.txt", "xiaoya_tokens.txt",
      "xiaoya_phone.fst", "xiaoya_date.fst", "xiaoya_number.fst")),
    ("端侧 APK 语音模型", "deploy/assets/models/standalone",
     ("asr_model.int8.onnx", "asr_tokens.txt", "xiaoya.onnx", "xiaoya_lexicon.txt",
      "xiaoya_tokens.txt", "xiaoya_phone.fst", "xiaoya_date.fst", "xiaoya_number.fst")),
    ("端侧编译用 Java 库", "deploy/assets/models/standalone",
     ("sherpa.jar", "kotlin-stdlib.jar")),
    ("端侧 sherpa-onnx native 库", "deploy/assets/models/standalone/aar_1214/jni/armeabi-v7a",
     ("libonnxruntime.so", "libonnxruntime4j_jni.so", "libsherpa-onnx-c-api.so",
      "libsherpa-onnx-cxx-api.so", "libsherpa-onnx-jni.so")),
    ("编译期依赖 jar", "deploy/assets/models",
     ("mp.jar", "mpcore.jar", "guava-27.0.1-android.jar", "protobuf-javalite-4.26.1.jar",
      "flogger-0.6.jar", "flogger-system-backend-0.6.jar", "dt-api.jar", "dt-cct.jar",
      "dt-runtime.jar", "javax.inject-1.jar", "annotation-1.1.0.jar",
      "auto-value-annotations-1.8.1.jar")),
    ("编译期视觉 native 库", "deploy/assets/models/jni/armeabi-v7a",
     ("libmediapipe_tasks_vision_jni.so", "libtask_vision_jni.so", "libtensorflowlite_jni.so")),
    ("设备动作中枢", "deploy/assets", ("XRobotHub-v1.0.9.apk",)),
    ("官方 ADB / fastboot 工具", "third_party/platform-tools",
     ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "fastboot.exe",
      "NOTICE.txt", "source.properties")),
]

# 大文件的最小字节数：低于阈值基本可判定为下载不完整、LFS 指针或 assets 解压截断。
MIN_BYTES = {
    "model.int8.onnx": 60_000_000,
    "asr_model.int8.onnx": 60_000_000,
    "xiaoya.onnx": 60_000_000,
    "xiaoya_lexicon.txt": 1_000_000,
    "tokens.txt": 50_000,
    "asr_tokens.txt": 50_000,
    "libonnxruntime.so": 8_000_000,
    "libmediapipe_tasks_vision_jni.so": 5_000_000,
    "adb.exe": 4_000_000,
}


def required_files() -> list[Path]:
    return [ROOT / d / n for _, d, names in GROUPS for n in names]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest() -> None:
    lines = ["# sha256  size  path", "# 由 scripts/verify_assets.py --write-manifest 生成"]
    for p in required_files():
        lines.append(f"{sha256(p)}  {p.stat().st_size}  {p.relative_to(ROOT).as_posix()}")
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"已生成 {MANIFEST.relative_to(ROOT).as_posix()}（{len(lines)-2} 项）")


def load_manifest() -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    if not MANIFEST.exists():
        return out
    for line in MANIFEST.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        parts = line.split(None, 2)
        if len(parts) == 3:
            out[parts[2]] = (parts[0], int(parts[1]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write-manifest", action="store_true", help="重新生成校验清单")
    ap.add_argument("--no-hash", action="store_true", help="跳过 sha256 比对")
    args = ap.parse_args()
    if args.write_manifest:
        write_manifest()
        return 0

    problems: list[str] = []
    manifest = load_manifest()
    checked = 0
    for label, d, names in GROUPS:
        missing = 0
        group_bytes = 0
        for name in names:
            p = ROOT / d / name
            rel = p.relative_to(ROOT).as_posix()
            if not p.exists():
                problems.append(f"缺失 {rel}（{label}）")
                missing += 1
                continue
            size = p.stat().st_size
            group_bytes += size
            need = MIN_BYTES.get(name, 1)
            if size < need:
                problems.append(f"大小异常 {rel}: {size} < {need}（疑似截断或 LFS 指针）")
            if not args.no_hash and rel in manifest:
                want_hash, want_size = manifest[rel]
                if size != want_size:
                    problems.append(f"大小与清单不符 {rel}: {size} != {want_size}")
                elif sha256(p) != want_hash:
                    problems.append(f"内容校验失败 {rel}（sha256 不匹配）")
            checked += 1
        print(f"  {label:24} {len(names)-missing}/{len(names)} 文件  {group_bytes/1e6:7.1f} MB")

    print(f"\n共校验 {checked} 个文件；清单条目 {len(manifest)} 项"
          f"{'（已比对 sha256）' if manifest and not args.no_hash else ''}")
    if problems:
        print("资产校验未通过：")
        for s in problems:
            print("  -", s)
        print("\n处理：重新 clone（确认未启用 Git LFS 指针），或按 docs/LOCAL_MODEL_SETUP.md 重新下载。")
        return 1
    print("资产校验通过：模型权重、运行库与 ADB 工具齐全。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

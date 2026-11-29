# -*- coding: utf-8 -*-
"""whisper.cpp 兜底转写 - ctranslate2 segfault 时的自动降级路线

为什么存在：
    faster-whisper 依赖 ctranslate2 原生库，部分机器 import/构造即 segfault
    （进程直接死，无法在进程内捕获）。whisper.cpp 是纯 C 实现，无
    torch/ctranslate2 依赖，二进制 + ggml 模型免管理员即可运行。
    词级时间轴精度不如 faster-whisper 的 word timestamps，但段级转写完整，
    剪切点/字幕轴仍可用（词级探针能力降级，须按 SKILL.md 告知用户）。

用法（SKILL.md 第 3 步，转写进程异常退出时自动改跑本脚本）:
    python fallback_whispercpp.py <音频或视频文件> [--out 输出目录] [--model base|small]

产出（与 transcribe_local.py 同构，下游脚本无需改动）:
    transcript.json / transcript.srt

自动行为：
    1. ffmpeg 把输入转 16kHz 单声道 wav（whisper.cpp 硬性要求）
    2. 找 whisper.cpp 主程序：WHISPER_CPP_DIR 环境变量 → PATH 里的 whisper-cli/main
       → Windows 下尝试从 GitHub releases 自动下载预编译包（走 gh 镜像）
    3. 找 ggml 模型：本地已有 → 没有(缺)则从 hf-mirror.com 自动下载 ggml-base.bin
    4. 跑转写，解析输出为 transcript.json/srt
"""
import argparse
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
import wave
import zipfile
from pathlib import Path

MODEL_URLS = {
    "base": "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-base.bin",
    "small": "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small.bin",
}
MODEL_SIZE_MB = {"base": 148, "small": 466}

# 预编译包候选（2026-11-29 实测：资产挂在 tag b5907/b5454 下，whisper-bin-x64.zip 约 8MB）
GH_MIRRORS = ["", "https://ghproxy.net/", "https://mirror.ghproxy.com/"]
WIN_BIN_CANDIDATES = [
    "https://github.com/ggerganov/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip",
    "https://github.com/ggerganov/whisper.cpp/releases/download/b5454/whisper-bin-x64.zip",
]
LINUX_BIN_CANDIDATES = [
    "https://github.com/ggerganov/whisper.cpp/releases/download/b5907/whisper-bin-ubuntu-x64.tar.gz",
    "https://github.com/ggerganov/whisper.cpp/releases/download/b5454/whisper-bin-ubuntu-x64.tar.gz",
]

SCRIPT_DIR = Path(__file__).resolve().parent
MODELS_DIR = SCRIPT_DIR / "whispercpp_models"
BIN_DIR = SCRIPT_DIR / "whispercpp_bin"


def die(msg: str):
    sys.exit(msg.strip())


def sh(cmd, **kw):
    print(f"  $ {' '.join(str(c) for c in cmd)}", flush=True)
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                          encoding="utf-8", errors="ignore", **kw)


def find_ffmpeg():
    """PATH 里的 ffmpeg 优先（对齐 SKILL.md 第 0 步探测顺序），其次 imageio-ffmpeg"""
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg  # 第 0 步 pip 装的兜底
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        die("找不到 ffmpeg：请先跑 SKILL.md 第 0 步环境自检补齐（pip install imageio-ffmpeg）")


def to_wav16(src: Path, workdir: Path) -> Path:
    """whisper.cpp 只吃 16kHz 单声道 wav"""
    wav = workdir / (src.stem + "_16k.wav")
    ff = find_ffmpeg()
    r = sh([ff, "-y", "-i", src, "-ac", "1", "-ar", "16000", "-vn", wav])
    if r.returncode != 0 or not wav.exists():
        die(f"ffmpeg 转 16k wav 失败：\n{r.stderr[-800:]}")
    return wav


def wav_duration(wav: Path) -> float:
    with wave.open(str(wav), "rb") as w:
        return w.getnframes() / w.getframerate()


def find_binary() -> Path:
    """找 whisper.cpp 主程序：显式环境变量 → PATH → 技能目录缓存 → 自动下载"""
    names = ["whisper-cli", "whisper-cli.exe", "main", "main.exe"]
    env_dir = os.environ.get("WHISPER_CPP_DIR")
    if env_dir and Path(env_dir).is_dir():
        for n in names:
            p = Path(env_dir) / n
            if p.exists():
                return p
    for n in names:  # PATH
        p = shutil.which(n)
        if p:
            return Path(p)
    if BIN_DIR.is_dir():  # 本技能以前下载过（可能在子目录，递归找；whisper-cli 优先）
        prio = {"whisper-cli.exe": 0, "whisper-cli": 0, "main.exe": 1, "main": 1}
        found = [p for p in BIN_DIR.rglob("*") if p.is_file() and p.name in names]
        found.sort(key=lambda p: prio.get(p.name, 9))
        if found:
            return found[0]
    if sys.platform == "win32":
        return auto_download_win()
    if sys.platform.startswith("linux"):
        return auto_download_linux()
    die("""
未找到 whisper.cpp 主程序（本机是 macOS，无法自动下载预编译包）。
安装后设置 WHISPER_CPP_DIR 再重跑：
  - macOS: brew install whisper-cpp
安装后把目录写进环境变量 WHISPER_CPP_DIR，或把主程序复制到 scripts/whispercpp_bin/
""")


def _try_download(candidates, dest: Path, extract_kind: str, exe_names) -> Path:
    """候选 URL × 镜像逐个试，解压后在 BIN_DIR 里找主程序"""
    import tarfile
    for url in candidates:
        for mirror in GH_MIRRORS:
            full = mirror + url if mirror else url
            print(f"[下载] {full}", flush=True)
            try:
                urllib.request.urlretrieve(full, dest)
                if dest.stat().st_size < 1_000_000:
                    continue  # 镜像返回错误页
                if extract_kind == "zip":
                    with zipfile.ZipFile(dest) as z:
                        z.extractall(BIN_DIR)
                else:
                    with tarfile.open(dest) as t:
                        t.extractall(BIN_DIR)
                dest.unlink()
                # 包内可能套一层目录；whisper-cli 优先（main.exe 已弃用，拒绝执行）
                found = sorted(BIN_DIR.rglob("*"))
                prio = {"whisper-cli.exe": 0, "whisper-cli": 0, "main.exe": 1, "main": 1}
                found = [p for p in found if p.is_file() and p.name.lower() in [n.lower() for n in exe_names]]
                found.sort(key=lambda p: prio.get(p.name.lower(), 9))
                if found:
                    return found[0]
            except Exception as e:
                print(f"  失败：{type(e).__name__}: {e}", flush=True)
                continue
    return None


def auto_download_win() -> Path:
    """Windows：GitHub releases 预编译包（直连失败自动换镜像）"""
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BIN_DIR / "whisper-bin.zip"
    p = _try_download(WIN_BIN_CANDIDATES, tmp, "zip", ("whisper-cli.exe", "main.exe"))
    if p:
        return p
    die("""
Windows 预编译包自动下载失败（网络受限）。
手动方案（任选其一，装好后设置 WHISPER_CPP_DIR 指向所在目录再重跑本脚本）：
  1. 浏览器打开 https://github.com/ggerganov/whisper.cpp/releases
     下载 whisper-bin-x64.zip 解压到任意目录
  2. 或让智能体代下（它能联网）后解压并告知目录
""")


def auto_download_linux() -> Path:
    """Linux：GitHub releases ubuntu x64 预编译包"""
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BIN_DIR / "whisper-bin.tar.gz"
    p = _try_download(LINUX_BIN_CANDIDATES, tmp, "tar", ("whisper-cli", "main"))
    if p:
        import stat
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
        return p
    die("""
Linux 预编译包自动下载失败（网络受限）。
手动方案：git clone https://github.com/ggerganov/whisper.cpp
  cmake -B build && cmake --build build -j
装好后设置 WHISPER_CPP_DIR 指向主程序所在目录再重跑。
""")


def find_model(name: str) -> Path:
    """找 ggml 模型，没有就自动下载（走 hf-mirror 国内镜像）"""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    target = MODELS_DIR / f"ggml-{name}.bin"
    if not target.exists():
        env_m = os.environ.get("WHISPER_GGML_MODEL")
        if env_m and Path(env_m).exists():
            return Path(env_m)
        url = MODEL_URLS[name]
        print(f"[下载] ggml-{name}.bin（约 {MODEL_SIZE_MB[name]}MB，走国内镜像，一次性）", flush=True)
        tmp = target.with_suffix(".part")
        try:
            urllib.request.urlretrieve(url, tmp)
            tmp.rename(target)
        except Exception as e:
            die(f"""
ggml 模型下载失败（{type(e).__name__}: {e}）。
手动方案：浏览器/curl 下载
  {url}
放到 {target}
""")
    return target


def run_whispercpp(binary: Path, model: Path, wav: Path, lang: str, workdir: Path):
    prefix = workdir / "wcpp_out"
    cmd = [binary, "-m", model, "-f", wav, "-l", lang, "-of", prefix,
           "-oj", "-pp", "-t", str(os.cpu_count() or 4)]
    r = sh(cmd)
    jf = prefix.with_suffix(".json")
    if not jf.exists():
        # json 输出不可用（老版本），退回 txt 解析
        tf = prefix.with_suffix(".txt")
        if not tf.exists():
            die(f"whisper.cpp 未产出结果（返回码 {r.returncode}）\n{r.stdout[-500:]}\n{r.stderr[-500:]}")
        text = tf.read_text(encoding="utf-8", errors="ignore").strip()
        return None, text
    data = json.loads(jf.read_text(encoding="utf-8"))
    rows = []
    for seg in data.get("transcription", []):
        frm = seg["offsets"]["from"] / 1000.0
        to = seg["offsets"]["to"] / 1000.0
        rows.append({"start": round(frm, 3), "end": round(to, 3),
                     "text": seg.get("text", "").strip(), "avg_logprob": None})
    return rows, None


def fmt_ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default=None)
    ap.add_argument("--model", default="base", choices=["base", "small"])
    ap.add_argument("--lang", default="zh")
    args = ap.parse_args()

    src = Path(args.input)
    if not src.exists():
        die(f"ERROR: 文件不存在 {src}")
    out_dir = Path(args.out) if args.out else src.parent / (src.stem + "_transcript")
    out_dir.mkdir(parents=True, exist_ok=True)
    workdir = out_dir / "_wcpp_work"
    workdir.mkdir(exist_ok=True)

    print(f"[whisper.cpp 兜底路线] 输入 {src.name}，模型 {args.model}", flush=True)
    print("      （说明：本路线无词级时间戳，词级探针能力降级为段级；产出结构与主路线一致）", flush=True)

    t0 = time.time()
    wav = to_wav16(src, workdir)
    binary = find_binary()
    print(f"  主程序: {binary}", flush=True)
    model = find_model(args.model)
    print(f"  模型:   {model}", flush=True)
    print(f"[1/2] 转写中（素材约 {wav_duration(wav):.0f}s，预计 0.3~2 倍时长）...", flush=True)
    rows, plain_text = run_whispercpp(binary, model, wav, args.lang, workdir)

    if rows is None:  # txt 兜底：整段文本按固定切分给粗时间轴
        n = max(1, round(wav_duration(wav) / 4))
        step = wav_duration(wav) / n
        chunks = [plain_text[i:i + max(1, len(plain_text) // n)] for i in range(0, len(plain_text), max(1, len(plain_text) // n))]
        rows = [{"start": round(i * step, 3), "end": round((i + 1) * step, 3),
                 "text": c.strip(), "avg_logprob": None} for i, c in enumerate(chunks)]

    t1 = time.time()
    data = {"source": str(src), "model": f"whisper.cpp-{args.model}",
            "language": args.lang, "duration": round(wav_duration(wav), 2),
            "transcribe_seconds": round(t1 - t0, 1), "segments": rows,
            "engine": "whisper.cpp (fallback)"}
    (out_dir / "transcript.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    srt = [f"{i}\n{fmt_ts(r['start'])} --> {fmt_ts(r['end'])}\n{r['text']}\n" for i, r in enumerate(rows, 1)]
    (out_dir / "transcript.srt").write_text("\n".join(srt), encoding="utf-8")

    print(f"[2/2] 完成：{len(rows)} 段，用时 {t1 - t0:.1f}s", flush=True)
    print(f"  -> {out_dir / 'transcript.json'}")
    print(f"  -> {out_dir / 'transcript.srt'}")


if __name__ == "__main__":
    main()

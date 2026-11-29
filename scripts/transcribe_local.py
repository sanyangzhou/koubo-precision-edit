#!/usr/bin/env python
"""本地转写工具 - 口播精剪技能第 3 步用

用法:
    python transcribe_local.py <音频或视频文件> [--out 输出目录] [--model auto|medium|small|large-v3]

产出:
    transcript.json  每段 {start, end, text, avg_logprob}
    transcript.srt   可直接用的字幕
    模型缓存于本地缓存目录，下载走国内镜像（hf-mirror.com），之后离线可用。

跨平台说明（2026-11-29）:
    - 模型缓存不再写死盘符：优先用 HF_HOME 环境变量，其次默认用户缓存目录
    - --model auto 按机器核数自动选档（>=12核 medium / >=6核 small / 其余 base），
      CPU 慢的机器用小模型换速度
    - 模型下载失败时输出人话指引，不再"没反应"
    - 进程崩溃（ctranslate2 segfault，无法在进程内捕获）由 SKILL.md 流程判定，
      用 scripts/fallback_whispercpp.py 自动兜底
"""
import os
import sys
import json
import argparse

# 国内镜像必须在 import huggingface 相关模块之前设置
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
# 模型缓存目录：不再写死盘符（旧版 E:/... 在别人机器上不存在）
# 用户可用 HF_HOME 环境变量覆盖；否则用默认用户缓存 ~/.cache/huggingface
if "HF_HOME" not in os.environ and os.path.isdir("E:/") :
    os.environ["HF_HOME"] = "E:/workbuddy_models/hf_home"  # 本机有 E 盘时延续旧约定
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("OMP_NUM_THREADS", "4")

import time
from pathlib import Path


MODEL_SIZE_MB = {
    "tiny": 75, "base": 140, "small": 480, "medium": 1500, "large-v3": 3000,
}


def auto_model() -> str:
    """按 CPU 核数自动选模型档位。核数越少越要用小模型换速度。"""
    cores = os.cpu_count() or 4
    if cores >= 12:
        return "medium"
    if cores >= 6:
        return "small"
    return "base"


def fmt_ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def load_model(name: str):
    """加载模型，所有可捕获的失败都给出人话指引。"""
    from faster_whisper import WhisperModel
    try:
        return WhisperModel(name, device="cpu", compute_type="int8")
    except Exception as e:
        msg = f"""
ERROR: 转写模型加载失败（{type(e).__name__}: {e}）

两种可能：
1) 首次使用需要下载 {MODEL_SIZE_MB.get(name, '?')}MB 模型，网络不通/太慢。
   已配置国内镜像 hf-mirror.com，重试一次通常可解决；
   若仍失败，检查代理设置或手动下载后放入模型缓存目录。
2) faster-whisper 已装但底层库损坏 → 重装: pip install --force-reinstall faster-whisper

注意：若上面这行都没打印、进程直接消失或返回码为负数（segfault），
属于 ctranslate2 原生层崩溃，无法在进程内捕获——按 SKILL.md 第 0 步
改跑 scripts/fallback_whispercpp.py（whisper.cpp 纯 C 兜底路线）。
"""
        sys.exit(msg.strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default=None)
    ap.add_argument("--model", default="auto",
                    choices=["auto", "tiny", "base", "small", "medium", "large-v3"])
    ap.add_argument("--lang", default="zh")
    args = ap.parse_args()

    model_name = auto_model() if args.model == "auto" else args.model
    cores = os.cpu_count() or 4
    if args.model == "auto":
        print(f"[0/3] --model auto: 检测到 {cores} 核 CPU，自动选用 {model_name} 模型", flush=True)

    src = Path(args.input)
    if not src.exists():
        sys.exit(f"ERROR: 文件不存在 {src}")
    out_dir = Path(args.out) if args.out else src.parent / (src.stem + "_transcript")
    out_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    print(f"[1/3] 加载模型 {model_name}（CPU int8）...", flush=True)
    if not os.environ.get("KOUBO_QUIET"):
        print(f"      ⏳ 首次使用需下载约 {MODEL_SIZE_MB.get(model_name, '?')}MB 模型"
              f"（已走国内镜像，之后离线可用）；转写模型就绪后即开始。", flush=True)
    model = load_model(model_name)

    # 探测素材时长，给耗时预期，避免用户以为卡死
    try:
        import subprocess
        ff = os.environ.get("KOUBO_FFMPEG", "ffmpeg")
        p = subprocess.run([ff, "-i", str(src)], capture_output=True, text=True, encoding="utf-8", errors="ignore")
        dur = 0.0
        for line in p.stderr.splitlines():
            if "Duration:" in line:
                hh, mm, ss = line.split("Duration:")[1].split(",")[0].strip().split(":")
                dur = int(hh) * 3600 + int(mm) * 60 + float(ss)
                break
        if dur > 0:
            est_low, est_high = dur * 0.8, dur * 3.0
            print(f"      素材 {dur:.0f}s，CPU 转写预计 {est_low:.0f}~{est_high:.0f}s"
                  f"（低核数机器取上限），有实时进度输出，请耐心等待。", flush=True)
    except Exception:
        pass  # 时长探测失败不影响主流程

    print(f"[2/3] 转写 {src.name} ...", flush=True)
    segments, info = model.transcribe(
        str(src),
        language=args.lang,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300},
        beam_size=5,
        condition_on_previous_text=False,
    )

    rows = []
    total = max(info.duration, 0.1)
    for seg in segments:
        rows.append({
            "start": round(seg.start, 3),
            "end": round(seg.end, 3),
            "text": seg.text.strip(),
            "avg_logprob": round(seg.avg_logprob, 3),
        })
        pct = min(100, seg.end / total * 100)
        print(f"  [{pct:5.1f}%] [{seg.start:8.2f} -> {seg.end:8.2f}] {seg.text.strip()}", flush=True)

    t1 = time.time()

    # transcript.json
    data = {
        "source": str(src),
        "model": model_name,
        "language": info.language,
        "duration": round(info.duration, 2),
        "transcribe_seconds": round(t1 - t0, 1),
        "segments": rows,
    }
    (out_dir / "transcript.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # transcript.srt
    srt_lines = []
    for i, r in enumerate(rows, 1):
        srt_lines.append(f"{i}\n{fmt_ts(r['start'])} --> {fmt_ts(r['end'])}\n{r['text']}\n")
    (out_dir / "transcript.srt").write_text("\n".join(srt_lines), encoding="utf-8")

    print(f"[3/3] 完成：{len(rows)} 段，用时 {t1 - t0:.1f}s（素材 {info.duration:.1f}s）")
    print(f"  -> {out_dir / 'transcript.json'}")
    print(f"  -> {out_dir / 'transcript.srt'}")


if __name__ == "__main__":
    main()

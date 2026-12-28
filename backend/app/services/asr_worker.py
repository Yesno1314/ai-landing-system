"""faster-whisper 转写子进程。

单独进程跑模型的理由（都是踩过的坑）：
1. 模型加载后常驻数百 MB，和 Web 进程抢内存时会被 OOM 直接杀掉，连错误都留不下；
   放子进程里，最坏情况只是这一个转写失败，主服务照常回「转写失败 + 原因」。
2. 加载模型是 CPU 密集的同步操作，放在子进程里主服务还能继续响应其它请求。

用法：python asr_worker.py <audio_path> <language> <model_size> <model_dir>
输出：最后一行是 JSON：{"ok":true,"text":...,"segments":[...],"duration":..} 或 {"ok":false,"detail":...}
"""
import json
import os
import shutil
import subprocess
import sys


def load_audio_16k(path: str):
    """用 ffmpeg 解成 16k 单声道 float32，绕开 PyAV 与 av>=19 的 metadata_errors 不兼容。"""
    import numpy as np
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("缺少 ffmpeg，无法解码音频")
    cmd = [ff, "-nostdin", "-loglevel", "error", "-i", path,
           "-f", "f32le", "-ac", "1", "-ar", "16000", "-acodec", "pcm_f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg 解码失败：" + proc.stderr.decode("utf-8", "ignore")[:200])
    return np.frombuffer(proc.stdout, np.float32)


def main() -> int:
    path, language, model_size, model_dir = (sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "zh",
                                             sys.argv[3] if len(sys.argv) > 3 else "small",
                                             sys.argv[4] if len(sys.argv) > 4 else "")
    try:
        from faster_whisper import WhisperModel
        kw = {"device": "cpu", "compute_type": "int8"}
        if model_dir:
            kw["download_root"] = model_dir
        model = WhisperModel(model_size, **kw)
        audio = load_audio_16k(path)
        prompt = ("以下是财税服务公司的普通话会议/通话记录，请输出带标点的书面中文。"
                  if (language or "zh").startswith("zh") else None)
        segs, info = model.transcribe(audio, language=language or None, vad_filter=True,
                                      initial_prompt=prompt, condition_on_previous_text=False)
        parts = [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
                 for s in segs if s.text.strip()]
        out = {"ok": True, "text": "".join(p["text"] for p in parts), "segments": parts,
               "duration": getattr(info, "duration", None),
               "language": getattr(info, "language", language)}
    except Exception as e:                                  # 交给父进程转成中文原因
        out = {"ok": False, "detail": f"{type(e).__name__}: {e}"[:300]}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

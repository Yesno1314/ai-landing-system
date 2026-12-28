"""语音转写适配器：有引擎就真转，没有就明确说不支持，绝不返回编造的文本。

引擎优先级：
1. faster-whisper（推荐，CPU 可用，int8 量化）
2. openai-whisper（原始实现，慢一些）
3. 都没有 → engine=none，返回安装指引

之所以不做「假装转写」：转写结果会进知识库/客户记录，假文本比没有更糟。
"""
import logging
import os
import shutil
import tempfile

log = logging.getLogger(__name__)

INSTALL_HINT = (
    "当前环境未安装本地语音识别引擎。可选：\n"
    "1) pip install faster-whisper（推荐，首次使用会自动下载模型，约 500MB）；\n"
    "2) pip install openai-whisper（依赖 torch，体积更大）；\n"
    "3) 已安装后重启服务，本页会自动识别为可用。"
)

# 模型缓存：默认放 data/whisper-models，可用 WHISPER_MODEL_DIR 覆盖。
# 每次转写都重新加载模型会慢十几秒，这里做进程内缓存（键：模型规格）。
DATA_DIR = os.environ.get("APP_DATA_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data")
MODEL_DIR = os.environ.get("WHISPER_MODEL_DIR") or os.path.join(DATA_DIR, "whisper-models")
WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "asr_worker.py")
ASR_TIMEOUT = int(os.environ.get("ASR_TIMEOUT", "900"))   # 单个音频最长转写时长（秒）


def model_dir() -> str:
    return MODEL_DIR


def model_ready(model_size: str = "small") -> bool:
    """判断模型文件是否已下载（不触发下载）。"""
    name = f"models--Systran--faster-whisper-{model_size}"
    return os.path.isdir(os.path.join(MODEL_DIR, name))


def _try(module: str):
    try:
        return __import__(module)
    except Exception:
        return None


def engine() -> str:
    """返回可用引擎名：faster-whisper / whisper / none。"""
    if _try("faster_whisper") is not None:
        return "faster-whisper"
    if _try("whisper") is not None:
        return "whisper"
    return "none"


def status() -> dict:
    eng = engine()
    ready_model = model_ready() if eng == "faster-whisper" else False
    ver = ""
    if eng == "faster-whisper":
        try:
            import faster_whisper
            ver = getattr(faster_whisper, "__version__", "")
        except Exception:
            ver = ""
    if eng == "none":
        detail = INSTALL_HINT
    elif eng == "faster-whisper" and not ready_model:
        detail = (f"引擎已就绪（faster-whisper {ver}），但 {MODEL_DIR} 下还没有 small 模型；"
                  f"首次转写会自动下载约 500MB，或先跑一次 scripts/pretest_asr.py 预下载")
    else:
        detail = f"本地引擎可用（{eng} {ver}），small 模型已就绪，可上传音频转写"
    return {
        "available": eng != "none",
        "engine": eng,
        "version": ver,
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "model_dir": MODEL_DIR,
        "model_ready": ready_model,
        "detail": detail,
    }


def _load_audio_16k(path: str):
    """用 ffmpeg 解成 16k 单声道 float32（保留给直跑同一进程的旧路径/测试）。"""
    import subprocess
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


def _transcribe_faster(path: str, language: str, model_size: str) -> dict:
    """在独立子进程里跑 faster-whisper。

    主服务不再常驻模型：内存峰值被隔离在子进程内，即使被 OOM 杀掉，
    主服务也能如实返回「转写失败 + 原因」，不会整站被打挂。
    """
    import json as _json
    import subprocess
    import sys
    cmd = [sys.executable, WORKER, path, language or "", model_size, MODEL_DIR]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=ASR_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"转写超过 {ASR_TIMEOUT} 秒仍未完成，请切短音频或改用 base 模型")
    if proc.returncode != 0:
        if proc.returncode < 0:
            raise RuntimeError(f"转写子进程被系统终止（signal {-proc.returncode}），"
                               f"通常是内存不足；建议改用 base 模型或给机器加内存")
        err = (proc.stderr.decode("utf-8", "ignore") or "").strip().splitlines()
        tail = err[-1][:200] if err else "无错误输出"
        try:
            data = _json.loads((proc.stdout.decode("utf-8", "ignore").strip().splitlines() or ["{}"])[-1])
            raise RuntimeError(data.get("detail") or tail)
        except _json.JSONDecodeError:
            raise RuntimeError(f"转写子进程失败（{proc.returncode}）：{tail}")
    lines = [l for l in proc.stdout.decode("utf-8", "ignore").strip().splitlines() if l.startswith("{")]
    if not lines:
        raise RuntimeError("转写子进程没有返回结果")
    data = _json.loads(lines[-1])
    if not data.get("ok"):
        raise RuntimeError(data.get("detail") or "转写失败")
    return {"text": data.get("text", ""), "segments": data.get("segments") or [],
            "duration": data.get("duration"), "language": data.get("language", language)}


def _transcribe_whisper(path: str, language: str, model_size: str) -> dict:
    import whisper
    model = whisper.load_model(model_size)
    out = model.transcribe(path, language=language)
    parts = [{"start": round(s["start"], 2), "end": round(s["end"], 2), "text": s["text"].strip()}
             for s in out.get("segments", []) if s.get("text", "").strip()]
    return {"text": out.get("text", "").strip(), "segments": parts,
            "duration": parts[-1]["end"] if parts else None,
            "language": out.get("language", language)}


def transcribe(path: str, language: str = "zh", model_size: str = "small") -> dict:
    """转写音频文件；不可用时返回 status=unavailable 与原因，不伪造文本。"""
    eng = engine()
    if eng == "none":
        return {"ok": False, "status": "unavailable", "engine": "none",
                "text": "", "segments": [], "detail": INSTALL_HINT}
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return {"ok": False, "status": "bad_file", "engine": eng, "text": "",
                "segments": [], "detail": "音频文件不存在或为空"}
    try:
        if eng == "faster-whisper":
            out = _transcribe_faster(path, language, model_size)
        else:
            out = _transcribe_whisper(path, language, model_size)
    except Exception as e:                                # 模型下载失败、格式不支持都要如实回报
        log.warning("asr failed: %s", e)
        return {"ok": False, "status": "failed", "engine": eng, "text": "", "segments": [],
                "detail": f"{type(e).__name__}: {e}"[:300]}
    if not out.get("text"):
        return {"ok": False, "status": "empty", "engine": eng, "text": "", "segments": [],
                "detail": "没有识别到语音内容（可能是静音或纯音乐）"}
    out.update({"ok": True, "status": "done", "engine": eng})
    return out


def save_upload(data: bytes, filename: str, max_mb: int = 25) -> str:
    """把上传音频落到临时文件，返回路径；超限抛 ValueError。"""
    if len(data) > max_mb * 1024 * 1024:
        raise ValueError(f"音频超过 {max_mb}MB 上限")
    suffix = os.path.splitext(filename or "")[1].lower() or ".mp3"
    if suffix not in (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".webm", ".mp4"):
        raise ValueError(f"不支持的音频格式：{suffix}")
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path

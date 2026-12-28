"""本地 OCR：调用系统 tesseract（chi_sim+eng）。失败不抛错，返回空串由上层降级。"""
import subprocess
from pathlib import Path


def ocr_image(path: str | Path) -> str:
    try:
        p = subprocess.run(
            ["tesseract", str(path), "stdout", "-l", "chi_sim+eng", "--psm", "6"],
            capture_output=True, timeout=40,
        )
        if p.returncode != 0:
            return ""
        return p.stdout.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def ocr_many(paths) -> str:
    texts = [ocr_image(p) for p in paths]
    return "\n".join(t for t in texts if t)

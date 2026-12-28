"""语音转写：把会议/沟通录音变成可检索的文字（V1.3）。

- 有本地引擎（faster-whisper / whisper）就真转写，返回带时间轴的片段；
- 没有引擎时**明确告诉用户不可用**并给安装方式，绝不返回编造文本；
- 可顺手把转写结果存成知识库文档，形成「录音 → 文字 → 可检索」的闭环。
"""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from ..core.db import execute, now
from ..core.security import audit, client_ip, require
from ..services import asr, asr_jobs
from ..services.kb import reindex_doc

router = APIRouter(prefix="/api/asr", tags=["语音转写"])

ROLES = ("admin", "implement", "accountant", "sales", "media")


@router.get("/status")
async def status(user: dict = Depends(require(*ROLES))):
    return asr.status()


@router.post("/transcribe")
def transcribe(request: Request,
               file: UploadFile = File(...),
               language: str = Form("zh"),
               model_size: str = Form("small"),
               as_kb_doc: bool = Form(False),
               title: str = Form(""),
               category: str = Form("通用"),
               roles: str = Form(""),
               user: dict = Depends(require(*ROLES))):
    data = file.file.read()   # 同步端点（线程池执行），避免转写期间堵住事件循环
    try:
        path = asr.save_upload(data, file.filename or "")
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        out = asr.transcribe(path, language=language or "zh",
                             model_size=model_size if model_size in ("tiny", "base", "small",
                                                                     "medium", "large-v3")
                             else "small")
    finally:
        import os
        try:
            os.remove(path)
        except OSError:
            pass

    result = {"status": out.get("status"), "engine": out.get("engine"),
              "text": out.get("text", ""), "segments": out.get("segments", []),
              "detail": out.get("detail", ""), "duration": out.get("duration"),
              "kb_doc_id": None, "chunks": 0}
    if not out.get("ok"):
        # 不可用/失败都如实返回，不写库、不产生假记录
        audit(user, "语音转写未完成", "asr", "", f"{out.get('status')}：{out.get('detail', '')[:80]}",
              client_ip(request))
        return result

    if as_kb_doc:
        doc_title = (title.strip() or f"录音转写 {now()[:16]}")
        did = execute("INSERT INTO kb_docs(title,category,tags,content,source,roles,chunk_count,"
                      "created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,0,?,?,?)",
                      (doc_title, category or "通用", "语音转写",
                       out["text"].strip(), f"语音转写：{file.filename or ''}",
                       roles, user["id"], now(), now()))
        result["kb_doc_id"] = did
        result["chunks"] = reindex_doc(did)

    audit(user, "语音转写", "asr", result["kb_doc_id"] or "",
          f"{file.filename}（{len(out.get('text', ''))} 字，引擎 {out.get('engine')}）",
          client_ip(request))
    return result


# ---------------------------------------------------------------- 后台任务（V1.5 / M9-04）
@router.get("/jobs")
async def list_jobs(scope: str = "mine", limit: int = 20, user: dict = Depends(require(*ROLES))):
    uid = 0 if (scope == "all" and user["role"] in ("admin", "implement")) else user["id"]
    return {"items": asr_jobs.list_jobs(uid, limit), "stats": asr_jobs.stats()}


@router.get("/jobs/{jid}")
async def job_detail(jid: int, user: dict = Depends(require(*ROLES))):
    j = asr_jobs.get(jid)
    if not j:
        raise HTTPException(404, "任务不存在")
    if j["user_id"] != user["id"] and user["role"] not in ("admin", "implement"):
        raise HTTPException(403, "只能查看自己提交的转写任务")
    return j


@router.post("/jobs")
def create_job(request: Request,
               file: UploadFile = File(...),
               language: str = Form("zh"),
               model_size: str = Form("small"),
               as_kb_doc: bool = Form(False),
               title: str = Form(""),
               category: str = Form("通用"),
               user: dict = Depends(require(*ROLES))):
    """上传即返回任务号，转写在后台排队跑；页面轮询 /api/asr/jobs/{id} 看进度。"""
    data = file.file.read()
    try:
        j = asr_jobs.create(user, data, file.filename or "", language or "zh", model_size,
                            as_kb_doc, title, category)
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "提交后台转写", "asr_job", j["id"],
          f"{file.filename}（{len(data) / 1024:.0f} KB）", client_ip(request))
    return j

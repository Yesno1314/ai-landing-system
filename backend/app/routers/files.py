import hashlib
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..core.config import UPLOAD_DIR
from ..core.db import execute, now, row, rows
from ..core.security import audit, current_user

router = APIRouter(prefix="/api/files", tags=["文件"])

ALLOWED = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".pdf", ".xlsx", ".xls", ".csv", ".txt"}
MAX_SIZE = 10 * 1024 * 1024


def save_upload(file: UploadFile, user: dict, biz_type: str = "", biz_id: int = 0) -> dict:
    suffix = Path(file.filename or "file").suffix.lower()
    if suffix not in ALLOWED:
        raise HTTPException(400, f"不支持的文件类型：{suffix or '未知'}")
    data = file.file.read()
    if len(data) > MAX_SIZE:
        raise HTTPException(400, "单个文件不能超过 10MB")
    if not data:
        raise HTTPException(400, "文件为空")
    stored = f"{uuid.uuid4().hex}{suffix}"
    path = UPLOAD_DIR / stored
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    fid = execute("INSERT INTO files(name,stored_name,path,mime,size,sha256,uploader_id,biz_type,biz_id,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (file.filename, stored, str(path), file.content_type or "", len(data), sha,
                   user["id"], biz_type, biz_id, now()))
    return {"id": fid, "name": file.filename, "size": len(data), "mime": file.content_type,
            "sha256": sha, "biz_type": biz_type, "biz_id": biz_id}


@router.post("")
async def upload(file: UploadFile = File(...), biz_type: str = Form(""), biz_id: int = Form(0),
                 user: dict = Depends(current_user)):
    meta = save_upload(file, user, biz_type, biz_id)
    audit(user, "上传文件", "file", meta["id"], meta["name"])
    return meta


@router.get("")
async def list_files(biz_type: str = "", biz_id: int = 0, user: dict = Depends(current_user)):
    sql = "SELECT id,name,mime,size,biz_type,biz_id,uploader_id,created_at FROM files WHERE 1=1"
    args = []
    if biz_type:
        sql += " AND biz_type=?"
        args.append(biz_type)
    if biz_id:
        sql += " AND biz_id=?"
        args.append(biz_id)
    sql += " ORDER BY id DESC LIMIT 200"
    return rows(sql, args)


@router.get("/{fid}/raw")
async def raw(fid: int, user: dict = Depends(current_user)):
    f = row("SELECT * FROM files WHERE id=?", (fid,))
    if not f:
        raise HTTPException(404, "文件不存在")
    p = Path(f["path"])
    if not p.exists():
        raise HTTPException(410, "文件已丢失")
    return FileResponse(str(p), filename=f["name"], media_type=f["mime"] or "application/octet-stream")

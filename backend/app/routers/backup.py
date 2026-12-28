"""备份与恢复接口（仅管理层）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..core.config import DB_PATH
from ..core.security import audit, client_ip, require
from ..services import backup as bk

router = APIRouter(prefix="/api/backup", tags=["备份与恢复"])


@router.get("")
async def list_backups(user: dict = Depends(require("admin"))):
    items = bk.list_backups()
    cfg = bk.remote_config()
    ok, note = bk.remote_ready(cfg)
    return {"items": items, "keep": bk.KEEP, "hours": bk.HOURS,
            "db_size": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
            "dir": str(bk.BACKUP_DIR),
            "remote": {"kind": cfg["kind"], "dir": cfg["dir"], "url": cfg["url"],
                       "keep": cfg["keep"], "token_set": bool(cfg["token"]),
                       "ready": ok, "note": note}}


class RemoteIn(BaseModel):
    kind: str = "none"          # none / dir / http
    dir: str = ""
    url: str = ""
    token: str = ""             # 留空表示不改原 token
    keep: int = 10


@router.get("/remote")
async def get_remote(user: dict = Depends(require("admin"))):
    cfg = bk.remote_config()
    ok, note = bk.remote_ready(cfg)
    return {"kind": cfg["kind"], "dir": cfg["dir"], "url": cfg["url"], "keep": cfg["keep"],
            "token_set": bool(cfg["token"]), "ready": ok, "note": note}


@router.put("/remote")
async def put_remote(body: RemoteIn, request: Request, user: dict = Depends(require("admin"))):
    from ..core.db import set_setting
    if body.kind not in ("none", "dir", "http"):
        raise HTTPException(400, "kind 只能是 none/dir/http")
    set_setting("backup.remote_kind", body.kind)
    set_setting("backup.remote_dir", (body.dir or "").strip())
    set_setting("backup.remote_url", (body.url or "").strip())
    if body.token:
        set_setting("backup.remote_token", body.token.strip())
    set_setting("backup.remote_keep", str(max(1, min(int(body.keep or 10), 200))))
    cfg = bk.remote_config()
    ok, note = bk.remote_ready(cfg)
    audit(user, "配置异地备份", "backup", "", f"{body.kind} {body.dir or body.url}；{note}",
          ip=client_ip(request))
    return {"ok": True, "ready": ok, "note": note, "kind": cfg["kind"], "keep": cfg["keep"]}


@router.post("/{name}/sync")
async def sync_backup(name: str, request: Request, user: dict = Depends(require("admin"))):
    try:
        r = bk.sync(name)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "同步备份到异地", "backup", name,
          f"{r['status']}；sha256 {'一致' if r['sha_ok'] else '不一致'}；{r['detail']}",
          ip=client_ip(request))
    return r


@router.post("/{name}/remote-verify")
async def verify_remote(name: str, request: Request, user: dict = Depends(require("admin"))):
    try:
        r = bk.remote_verify(name)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "核对异地备份", "backup", name, r["detail"], ip=client_ip(request))
    return r


@router.post("")
async def create_backup(request: Request, user: dict = Depends(require("admin"))):
    meta = bk.create(kind="manual", note="手动备份", by=user["name"])
    audit(user, "手动备份数据库", "backup", meta["name"],
          f"{meta['tables']} 表，{round(meta['size'] / 1024, 1)} KB", ip=client_ip(request))
    return meta


@router.post("/{name}/verify")
async def verify_backup(name: str, request: Request, user: dict = Depends(require("admin"))):
    try:
        r = bk.verify(name)
    except LookupError as e:
        raise HTTPException(404, str(e))
    audit(user, "校验备份", "backup", name, "通过" if r["ok"] else f"未通过：{r['detail']}",
          ip=client_ip(request))
    return r


@router.post("/{name}/drill")
async def drill_backup(name: str, request: Request, user: dict = Depends(require("admin"))):
    try:
        r = bk.drill(name)
    except LookupError as e:
        raise HTTPException(404, str(e))
    audit(user, "恢复演练", "backup", name,
          f"{'成功' if r['ok'] else '失败'}，{r['tables']} 表，{r['elapsed_ms']}ms",
          ip=client_ip(request))
    return r


@router.post("/{name}/restore")
async def restore_backup(name: str, request: Request, user: dict = Depends(require("admin"))):
    try:
        r = bk.restore(name, by=user["name"])
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "恢复数据库", "backup", name,
          f"恢复前快照 {r['pre_restore']}，{r['tables']} 表", ip=client_ip(request))
    return r


@router.get("/{name}/download")
async def download(name: str, user: dict = Depends(require("admin"))):
    path = (bk.BACKUP_DIR / name).resolve()
    if not str(path).startswith(str(bk.BACKUP_DIR.resolve())) or not path.exists():
        raise HTTPException(404, "备份文件不存在")
    return FileResponse(str(path), filename=name, media_type="application/octet-stream")

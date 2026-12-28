import datetime as dt

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..ai import gateway
from ..core.config import EXPORT_DIR
from ..core.db import execute, now, row, rows
from ..core.security import audit, current_user

router = APIRouter(prefix="/api/media", tags=["新媒体"])

STATUS = ["选题", "草稿", "已发布", "归档"]


class SearchIn(BaseModel):
    keyword: str = ""
    industry: str = ""
    platform: str = ""


class DecomposeIn(BaseModel):
    title: str = ""
    text: str = ""


class ContentIn(BaseModel):
    title: str
    platform: str = "抖音"
    keyword: str = ""
    source_url: str = ""
    hot_score: float = 0
    summary: str = ""
    structure: str = ""
    hook: str = ""
    industry: str = ""
    status: str = "选题"
    body: str = ""


class ContentPatch(BaseModel):
    title: str | None = None
    platform: str | None = None
    summary: str | None = None
    structure: str | None = None
    hook: str | None = None
    industry: str | None = None
    status: str | None = None
    body: str | None = None
    keyword: str | None = None


def _own(cid: int, user: dict) -> dict:
    c = row("SELECT * FROM contents WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "内容不存在")
    if user["role"] not in ("admin", "implement") and c["owner_id"] != user["id"]:
        raise HTTPException(403, "无权操作该内容")
    return c


@router.get("/contents")
async def list_contents(q: str = "", status: str = "", platform: str = "",
                        user: dict = Depends(current_user)):
    sql = "SELECT c.*,u.name owner_name FROM contents c LEFT JOIN users u ON u.id=c.owner_id WHERE 1=1"
    args = []
    if user["role"] not in ("admin", "implement"):
        sql += " AND c.owner_id=?"
        args.append(user["id"])
    if q:
        sql += " AND (c.title LIKE ? OR c.keyword LIKE ? OR c.summary LIKE ?)"
        args += [f"%{q}%"] * 3
    if status:
        sql += " AND c.status=?"
        args.append(status)
    if platform:
        sql += " AND c.platform=?"
        args.append(platform)
    return rows(sql + " ORDER BY c.updated_at DESC, c.id DESC LIMIT 300", args)


@router.post("/search")
async def search(body: SearchIn, user: dict = Depends(current_user)):
    return gateway.hot_contents(body.keyword, body.industry, body.platform, user_id=user["id"])


@router.post("/decompose")
async def decompose(body: DecomposeIn, user: dict = Depends(current_user)):
    if not body.title and not body.text:
        raise HTTPException(400, "请提供标题或原文")
    return gateway.decompose(body.title, body.text, user_id=user["id"])


@router.post("/contents")
async def create(body: ContentIn, user: dict = Depends(current_user)):
    if body.status not in STATUS:
        raise HTTPException(400, "状态不合法")
    cid = execute("INSERT INTO contents(title,platform,keyword,source_url,hot_score,summary,structure,"
                  "hook,industry,status,body,owner_id,created_at,updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (body.title, body.platform, body.keyword, body.source_url, body.hot_score,
                   body.summary, body.structure, body.hook, body.industry, body.status,
                   body.body, user["id"], now(), now()))
    audit(user, "保存选题", "content", cid, body.title)
    return {"id": cid}


@router.get("/contents/{cid}")
async def get_content(cid: int, user: dict = Depends(current_user)):
    c = _own(cid, user)
    c["owner_name"] = (row("SELECT name FROM users WHERE id=?", (c["owner_id"],)) or {}).get("name", "")
    return c


@router.patch("/contents/{cid}")
async def patch(cid: int, body: ContentPatch, user: dict = Depends(current_user)):
    _own(cid, user)
    sets, args = [], []
    for f in ("title", "platform", "summary", "structure", "hook", "industry", "status",
              "body", "keyword"):
        v = getattr(body, f)
        if v is not None:
            if f == "status" and v not in STATUS:
                raise HTTPException(400, "状态不合法")
            sets.append(f"{f}=?")
            args.append(v)
    if not sets:
        raise HTTPException(400, "没有需要修改的字段")
    sets.append("updated_at=?")
    args.append(now())
    args.append(cid)
    execute(f"UPDATE contents SET {','.join(sets)} WHERE id=?", args)
    audit(user, "修改内容", "content", cid, "")
    return {"ok": True}


@router.delete("/contents/{cid}")
async def delete(cid: int, user: dict = Depends(current_user)):
    _own(cid, user)
    execute("DELETE FROM contents WHERE id=?", (cid,))
    audit(user, "删除内容", "content", cid, "")
    return {"ok": True}


@router.get("/contents/{cid}/export")
async def export_content(cid: int, fmt: str = "md", user: dict = Depends(current_user)):
    c = _own(cid, user)
    body = c["body"] or c["summary"] or ""
    try:
        struct = c["structure"]
    except Exception:
        struct = ""
    md = (f"# {c['title']}\n\n"
          f"- 平台：{c['platform']}\n- 关键词：{c['keyword']}\n- 行业：{c['industry']}\n"
          f"- 状态：{c['status']}\n\n"
          f"## 开场钩子\n\n{c['hook'] or '（待补充）'}\n\n"
          f"## 脚本结构\n\n{struct or '（待补充）'}\n\n"
          f"## 正文草稿\n\n{body or '（待补充）'}\n")
    if fmt == "md":
        p = EXPORT_DIR / f"{c['title'][:20]}_{dt.datetime.now():%H%M%S}.md"
        p.write_text(md, encoding="utf-8")
        return FileResponse(str(p), filename=p.name, media_type="text/markdown")
    try:
        from docx import Document
    except ImportError:
        raise HTTPException(501, "服务端未安装 python-docx，请改用 Markdown 导出")
    doc = Document()
    doc.add_heading(c["title"], level=1)
    doc.add_paragraph(f"平台：{c['platform']}　关键词：{c['keyword']}　状态：{c['status']}")
    for title, text in (("开场钩子", c["hook"]), ("脚本结构", struct), ("正文草稿", body)):
        doc.add_heading(title, level=2)
        doc.add_paragraph(text or "（待补充）")
    p = EXPORT_DIR / f"{c['title'][:20]}_{dt.datetime.now():%H%M%S}.docx"
    doc.save(str(p))
    return FileResponse(str(p), filename=p.name,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

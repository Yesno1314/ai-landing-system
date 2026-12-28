from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..ai import gateway
from ..core.db import get_setting, rows
from ..core.security import current_user

router = APIRouter(prefix="/api/ai", tags=["AI 能力"])


class ExtractIn(BaseModel):
    text: str = ""
    file_ids: list[int] = []


def _paths(file_ids: list[int]) -> list[Path]:
    out = []
    for fid in file_ids:
        r = rows("SELECT path FROM files WHERE id=?", (fid,))
        if not r:
            raise HTTPException(400, f"文件 {fid} 不存在")
        p = Path(r[0]["path"])
        if p.exists():
            out.append(p)
    return out


@router.post("/extract-customer")
async def extract_customer(body: ExtractIn, user: dict = Depends(current_user)):
    if not body.text.strip() and not body.file_ids:
        raise HTTPException(400, "请上传截图或粘贴文本")
    return gateway.extract("customer", body.text, _paths(body.file_ids), user["id"])


@router.post("/extract-lead")
async def extract_lead(body: ExtractIn, user: dict = Depends(current_user)):
    if not body.text.strip() and not body.file_ids:
        raise HTTPException(400, "请上传聊天截图或粘贴对话文本")
    return gateway.extract("lead", body.text, _paths(body.file_ids), user["id"])


@router.get("/status")
async def status(user: dict = Depends(current_user)):
    mode = gateway.provider_mode()
    return {
        "provider": mode,
        "configured": bool(get_setting("ai.base_url") and get_setting("ai.api_key")),
        "base_url": get_setting("ai.base_url"),
        "model_text": get_setting("ai.model_text"),
        "model_vision": get_setting("ai.model_vision"),
        "local_ocr": True,
        "note": ("已接入大模型通道：截图走多模态抽取，报告结论由模型生成"
                 if mode == "openai" else
                 "当前为本地模式：截图走本地 OCR（chi_sim）+ 规则抽取，报告结论由规则引擎生成；"
                 "配置 API 地址与密钥后自动切换到大模型通道"),
    }


@router.get("/calls")
async def calls(limit: int = 100, user: dict = Depends(current_user)):
    return rows("SELECT * FROM ai_calls ORDER BY id DESC LIMIT ?", (min(limit, 500),))

"""同行对标与火因分析接口（V2.3 / M17-01）。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core.security import audit, client_ip, require
from ..services import benchmark as bm

router = APIRouter(prefix="/api/benchmark", tags=["同行对标"])
ROLES = ("admin", "implement", "media")


class BenchIn(BaseModel):
    platform: str = "抖音"
    title: str
    author: str = ""
    url: str = ""
    industry: str = ""
    keyword: str = ""
    publish_at: str = ""
    likes: int = 0
    comments: int = 0
    shares: int = 0
    saves: int = 0
    follower_count: int = 0
    duration_sec: int = 0
    hook: str = ""
    structure: str = ""
    body_text: str = ""


class CompareIn(BaseModel):
    benchmark_id: int
    content_id: int


@router.get("")
async def list_items(q: str = "", platform: str = "", industry: str = "",
                     user: dict = Depends(require(*ROLES))):
    return bm.list_items(q, platform, industry)


@router.post("")
async def create(body: BenchIn, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        r = bm.create(body.model_dump(), user["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    audit(user, "新增对标", "peer_benchmarks", r["id"], body.title, ip=client_ip(request))
    return r


@router.get("/{bid}")
async def detail(bid: int, user: dict = Depends(require(*ROLES))):
    try:
        return bm.get(bid)
    except LookupError as e:
        raise HTTPException(404, str(e))


@router.post("/{bid}/why")
async def why(bid: int, user: dict = Depends(require(*ROLES))):
    try:
        return bm.why_of(bm.get(bid))
    except LookupError as e:
        raise HTTPException(404, str(e))


@router.post("/compare")
async def compare(body: CompareIn, user: dict = Depends(require(*ROLES))):
    try:
        return bm.compare(body.benchmark_id, body.content_id)
    except LookupError as e:
        raise HTTPException(404, str(e))


@router.post("/from-content/{cid}")
async def from_content(cid: int, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        r = bm.from_content(cid, user["id"])
    except LookupError as e:
        raise HTTPException(404, str(e))
    audit(user, "内容转对标", "peer_benchmarks", r["id"], str(cid), ip=client_ip(request))
    return r


@router.delete("/{bid}")
async def delete(bid: int, request: Request, user: dict = Depends(require(*ROLES))):
    try:
        r = bm.delete(bid)
    except LookupError as e:
        raise HTTPException(404, str(e))
    audit(user, "删除对标", "peer_benchmarks", bid, "", ip=client_ip(request))
    return r

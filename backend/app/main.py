"""AI 落地系统应用入口。

启动：uvicorn app.main:app --host 0.0.0.0 --port 8099  （在 backend 目录执行）
"""
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .core.config import FRONTEND_DIR
from .core.db import init_db
from .routers import (benchmark, ai, asr, audit, auth, customers, dashboard, files, finance, followup,
                      agent, knowledge, leads, media, messages, monthly, portal, reports,
                      statements, system, tickets, payroll, contracts, batch, schedules, users,
                      ledgers, orgs, openapi, backup, esign, inbox)

app = FastAPI(title="AI 落地系统 V2.3", version="2.3.0",
              description="财税服务企业 AI 落地系统：客户档案 / 经营分析 / 销售线索 / 新媒体 / "
                          "客户消息中心 / 自动化跟进 / 企业知识库（混合检索）/ 客户门户 / 客户月报 / "
                          "发票解析 / 外发通道（邮件·机器人）/ 语音转写 / 服务工单 / 工资个税 / "
                          "合同续费 / 批量与定时作业")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

from .core.db import execute as _exec
import time as _time


@app.middleware("http")
async def _api_call_log(request, call_next):
    """开放 API 的逐次调用日志：只记 /api/open/v1 的访问，供设置页看用量与排障。"""
    api_key_id = None
    started = _time.time()
    response = await call_next(request)
    try:
        if request.url.path.startswith("/api/open/v1"):
            api_key_id = getattr(request.state, "api_key_id", None)
            if api_key_id:
                _exec("INSERT INTO api_call_logs(key_id,method,path,status,ms,ip,created_at) "
                      "VALUES(?,?,?,?,?,?,?)",
                      (api_key_id, request.method, request.url.path, response.status_code,
                       int((_time.time() - started) * 1000),
                       (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
                        or (request.client.host if request.client else "-")),
                       _time.strftime("%Y-%m-%d %H:%M:%S")))
    except Exception:
        pass
    return response


for r in (auth, users, customers, finance, reports, leads, media, files, ai, asr, audit,
          messages, followup, knowledge, monthly, portal, statements, tickets, payroll, contracts,
          batch, schedules, dashboard,
          system, agent, ledgers, orgs, openapi, backup, esign, inbox, benchmark):
    app.include_router(r.router)


_SCHED_TASK = None


@app.on_event("startup")
async def _startup():
    global _SCHED_TASK
    init_db(seed=True)
    from .services import asr_jobs
    n = asr_jobs.recover_stale()          # 上次进程被杀时排队中的转写任务标为「中断」，不假装完成
    if n:
        import logging
        logging.getLogger("app").warning("已把 %s 个中断的语音转写任务标记为「中断」", n)
    if os.getenv("APP_SCHEDULER", "1") != "0":
        import asyncio
        from .services import scheduler as _sc
        _SCHED_TASK = asyncio.create_task(_sc.loop())   # 每 60s 看一次定时批量作业
    if os.getenv("APP_BACKUP", "1") != "0":
        import asyncio
        from .services import backup as _bk
        asyncio.create_task(asyncio.to_thread(_bk.auto_loop))   # 自动备份（默认 6 小时一张，留 10 张）


@app.exception_handler(ValueError)
async def _value_error(request, exc):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


@app.get("/sign.html", include_in_schema=False)
async def sign_page():
    """合同在线签署页：/sign.html?t=<token>，客户免登录，靠 token 定位合同。"""
    return FileResponse(str(FRONTEND_DIR / "sign.html"))


@app.get("/portal.html", include_in_schema=False)
async def portal_page():
    """客户只读门户：链接形如 /portal.html?t=<token>，无需登录。"""
    return FileResponse(str(FRONTEND_DIR / "portal.html"))


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

"""FastAPI 应用入口。"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.routers import access_router, account_router, integrations_router, system_router
from app.routers import agent
from app.core.config import settings
from app.core.database import AsyncSessionLocal, close_db, init_db
from app.core.deps import ApiError
from app.core.seed import async_seed
from app.utils.redis_util import async_close_redis, async_get_redis_client
from app.services.agent.knowledge.worker import async_knowledge_worker
from app.services.agent.automation.scheduled import async_scheduler_worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    from app.core.tenancy import set_context

    set_context(None, True)  # 种子写入跨租户（平台初始化）
    async with AsyncSessionLocal() as session:
        await async_seed({"session": session})
        from app.services.access.security.url_policy import async_refresh_url_policy

        await async_refresh_url_policy({"session": session, "force": True})
    # 存量用户文件目录统一迁入 tenant_{tid}/user_{id}（无公司账号归 tenant_platform）
    import os as _os

    from sqlalchemy import select as _select
    from app.models import AgentAttachment, RoundtableConfig, User as _User, UserSkill, VectorDocument
    from app.services.agent.runtime.scope_bridge import (
        WORKSPACE_ROOT,
        migrate_user_dirs,
        user_root,
    )

    async with AsyncSessionLocal() as session:
        rows = (await session.execute(_select(_User.id, _User.tenant_id))).all()
        user_tenant = {uid: tid for uid, tid in rows}
        moved = migrate_user_dirs(user_tenant)
        # 同步改写数据库里保存的旧绝对路径（Skills / 附件 / 知识库源文件 / 圆桌工作区）
        changed_paths = 0
        for model, attr in (
            (UserSkill, "directory"),
            (AgentAttachment, "path"),
            (VectorDocument, "source_path"),
            (RoundtableConfig, "workspace_path"),
        ):
            items = (await session.execute(_select(model))).scalars().all()
            for item in items:
                uid = getattr(item, "user_id", None)
                if not uid:
                    continue
                old_prefix = str(WORKSPACE_ROOT / f"user_{uid}")
                new_prefix = str(user_root(user_tenant.get(uid), uid))
                value = str(getattr(item, attr) or "")
                if value == old_prefix or value.startswith(old_prefix + _os.sep):
                    setattr(item, attr, new_prefix + value[len(old_prefix):])
                    changed_paths += 1
        if changed_paths:
            await session.commit()
        if moved or changed_paths:
            logger.info(
                "用户目录统一迁移：移动 %s 个目录，修正 %s 条路径",
                moved,
                changed_paths,
            )
    redis = await async_get_redis_client()
    if redis is not None:
        logger.info("Redis 已连接：%s:%s（限流走 Redis）", settings.redis_host, settings.redis_port)
    else:
        logger.warning(
            "Redis 不可用（%s:%s），限流降级为进程内",
            settings.redis_host, settings.redis_port,
        )
    logger.info("后端已启动：%s:%s%s", settings.host, settings.port, settings.api_prefix)
    stop = asyncio.Event()
    worker = asyncio.create_task(async_knowledge_worker({"stop": stop}))
    scheduler = asyncio.create_task(async_scheduler_worker({"stop": stop}))
    yield
    stop.set()
    worker.cancel()
    scheduler.cancel()
    await async_close_redis()
    await close_db()


app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)


def _api_openapi() -> dict:
    """为未声明模型的 JSON 响应补齐统一响应信封。"""
    if app.openapi_schema is not None:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    envelope = {
        "type": "object",
        "properties": {
            "code": {"type": "integer"},
            "data": {},
            "msg": {"type": "string"},
        },
        "required": ["code", "data", "msg"],
    }
    schema.setdefault("components", {}).setdefault("schemas", {})["ApiResponse"] = envelope
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            for response in operation.get("responses", {}).values():
                content = response.get("content", {}) if isinstance(response, dict) else {}
                media = content.get("application/json")
                if media and media.get("schema") == {}:
                    media["schema"] = {"$ref": "#/components/schemas/ApiResponse"}
    app.openapi_schema = schema
    return schema


app.openapi = _api_openapi

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from app.core.metrics import MetricsMiddleware

app.add_middleware(MetricsMiddleware)


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "data": None, "msg": exc.msg},
    )


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.status_code, "data": None, "msg": str(exc.detail)},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    field = ".".join(str(x) for x in first.get("loc", [])[1:]) or "参数"
    return JSONResponse(
        status_code=400,
        content={"code": 400, "data": None, "msg": f"{field}：{first.get('msg', '参数不合法')}"},
    )


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError):
    logger.warning("数据库唯一约束冲突：%s", exc.orig)
    return JSONResponse(
        status_code=409,
        content={"code": 409, "data": None, "msg": "数据冲突：请检查用户名/邮箱/手机号是否重复"},
    )


for router in (
    system_router,
    account_router,
    access_router,
    integrations_router,
    agent.router,
    agent.admin_router,
    agent.public_router,
):
    app.include_router(router, prefix=settings.api_prefix)

# 标准 A2A（JSON-RPC 1.0）与现有 A2A Lite 并存；缺少 a2a-sdk 时降级跳过。
try:
    from app.services.agent.collaboration.standard_a2a import register_standard_a2a

    register_standard_a2a({"app": app})
except ImportError:
    logger.warning("未安装 a2a-sdk，标准 A2A 接口未启用")

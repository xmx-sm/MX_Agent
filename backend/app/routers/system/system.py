"""公开与系统路由：只做参数解析和响应包装。"""

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings

from app.core.database import get_db
from app.core.deps import SuperAdmin, ok, require_permission
from app.schemas import EmailSendIn
from app.services.integrations import email as email_service
from app.services.system import site as site_service
from app.services.system import status as status_service
from app.services.system import ai_troubleshoot as ai_troubleshoot_service

router = APIRouter(tags=["系统"])


@router.get("/health")
async def health():
    return ok({"status": "ok"})


@router.get("/metrics", include_in_schema=False)
async def metrics(
    x_metrics_token: str = Header(default="", alias="X-Metrics-Token"),
):
    """Prometheus 指标暴露端点（可选 X-Metrics-Token 保护）。"""
    if not settings.metrics_enabled:
        raise HTTPException(status_code=404, detail="metrics disabled")
    if settings.metrics_token and x_metrics_token != settings.metrics_token:
        raise HTTPException(status_code=403, detail="metrics token invalid")
    from app.core.metrics import render_metrics

    return PlainTextResponse(
        render_metrics(version=settings.app_version, app_name=settings.app_name),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@router.get("/public/site")
async def site_info(db: AsyncSession = Depends(get_db)):
    return ok(await site_service.async_site_info({"session": db}))


@router.get("/system/status")
async def system_status(
    _=Depends(require_permission("system.status")),
    db: AsyncSession = Depends(get_db),
):
    return ok(await status_service.async_status({"session": db}))


@router.post("/system/ai-troubleshoot")
async def ai_troubleshoot(
    body: dict | None = None,
    operator=Depends(require_permission("system.status")),
    db: AsyncSession = Depends(get_db),
):
    """AI 排障：汇总系统状态/指标/失败任务并给出诊断建议（需 system.status 权限）。"""
    question = str((body or {}).get("question") or "")
    return ok(await ai_troubleshoot_service.async_ai_troubleshoot(
        {"session": db, "user": operator, "question": question}))


@router.post("/admin/email/test")
async def send_test_email(
    body: EmailSendIn, _: SuperAdmin, db: AsyncSession = Depends(get_db)
):
    data = await email_service.async_send_email(
        {
            "session": db,
            "to": body.to,
            "subject": body.subject,
            "content": body.content,
        }
    )
    return ok(data, "邮件已发送")

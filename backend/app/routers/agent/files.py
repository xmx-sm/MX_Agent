"""个人文件管理路由。"""

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import ok, require_permission
from app.models import User
from app.services.agent.files import service as files_service

router = APIRouter()


@router.get("/files")
async def files_overview(
    user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    return ok(await files_service.async_overview({"session": db, "user": user}))


@router.post("/files/upload")
async def files_upload(
    user: User = Depends(require_permission("ai.use")),
    file: UploadFile = File(...),
    category: str = Form("workspace"),
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await files_service.async_upload(
            {"session": db, "user": user, "file": file, "category": category}
        ),
        "文件已上传",
    )

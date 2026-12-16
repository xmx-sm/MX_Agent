"""Agent 对话路由。"""

from fastapi import APIRouter, Query, Depends, File, Form, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import ApiError, CurrentUser, SuperAdmin, ok, require_permission
from app.models import User
from app.schemas import (
    KnowledgeSearchIn,
    LibraryCreateIn,
    LibraryShareIn,
    LibraryUpdateIn,
    ParseConfigIn,
    SubagentSaveIn,
    SuperAgentSaveIn,
    SuperConversationIn,
    A2APeerIn,
    A2AInvokeIn,
    RagSearchIn,
    ScheduledSaveIn,
    ScheduledToggleIn,
    McpSaveIn,
    ToggleIn,
    ChatStreamIn,
    ConversationBranchIn,
    ConversationCreateIn,
    ConversationRenameIn,
    ModelFetchIn,
    ModelTestIn,
    ToolConfigIn,
    CredentialProfileIn,
    TtsIn,
    UserAgentConfigIn,
    UserFileAccessIn,
)
from app.services.agent.conversation import conversations as conv_service
from app.services.agent.resources import mcps as mcp_service
from app.services.agent import knowledge as knowledge_service
from app.services.agent.knowledge import rag as rag_service
from app.services.agent.resources import skills as skill_service
from app.services.agent.resources import subagents as subagent_service
from app.services.agent.collaboration import super_agent as super_service
from app.services.agent.collaboration import a2a as a2a_service
from app.services.agent.automation import scheduled as scheduled_service
from app.services.agent.media import speech as speech_service
from app.services.agent.analytics import stats as stats_service
from app.services.agent.conversation import attachments as attachment_service
from app.services.agent.config import user_config as user_config_service
from app.services.agent.runtime import file_access as file_access_service
from app.services.access.tools import tool_config as tool_config_service
from app.services.agent.runtime.stream_manager import resume_events
from app.services.agent.runtime import llm_test
from app.services.llm import providers as agent_config_service
from app.utils.mask import SENTINEL



router = APIRouter()


@router.get("/credential-profiles")
async def list_credential_profiles(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    category: str = Query(default=""),
    include_system: bool = Query(default=False),
):
    if include_system:
        if not category:
            # 合并返回所有类别的系统默认可读配置
            result = []
            for item in tool_config_service.CATEGORIES:
                result.extend(
                    await tool_config_service.async_list_available_profiles(
                        {"session": db, "user_id": user.id, "category": item}
                    )
                )
            return ok(result)
        return ok(
            await tool_config_service.async_list_available_profiles(
                {"session": db, "user_id": user.id, "category": category}
            )
        )
    return ok(
        await tool_config_service.async_list_profiles(
            {"session": db, "user_id": user.id, "category": category}
        )
    )


@router.post("/credential-profiles")
async def save_credential_profile(
    body: CredentialProfileIn,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tool_config_service.async_save_profile(
            {"session": db, "user": user, "data": body.model_dump()}
        ),
        "凭证配置已保存",
    )


@router.delete("/credential-profiles/{profile_id}")
async def delete_credential_profile(
    profile_id: str,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    return ok(
        await tool_config_service.async_delete_profile(
            {"session": db, "user": user, "profile_id": profile_id}
        ),
        "凭证配置已删除",
    )


@router.get("/tool-config/{category}")
async def get_tool_config(
    category: str, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tool_config_service.async_view(
            {"session": db, "user_id": user.id, "category": category}
        )
    )


@router.put("/tool-config/{category}")
async def save_tool_config(
    category: str, body: ToolConfigIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tool_config_service.async_save(
            {
                "session": db,
                "user": user,
                "category": category,
                "data": body.model_dump(),
            }
        ),
        "工具配置已保存",
    )


@router.delete("/tool-config/{category}")
async def reset_tool_config(
    category: str, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    return ok(
        await tool_config_service.async_reset(
            {"session": db, "user": user, "category": category}
        ),
        "已恢复系统默认",
    )


@router.post("/tool-config/{category}/test")
async def test_tool_config(
    category: str,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    profile_id: str | None = Query(default=None),
):
    if category == "email":
        data = await tool_config_service.async_test_email(
            {"session": db, "user_id": user.id, "profile_id": profile_id}
        )
    elif category == "db":
        data = await tool_config_service.async_test_db(
            {"session": db, "user_id": user.id, "profile_id": profile_id}
        )
    else:
        raise ApiError("未知工具配置类别")
    return ok(data, "连接成功")


@router.get("/workspace")
async def get_workspace(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    """个人工作区路径与当前 Agent 可访问文件夹。"""
    from pathlib import Path

    view = await file_access_service.async_file_access_view(
        {"session": db, "user": user}
    )
    workspace = Path(view["workspace"])
    return ok(
        {
            "root": str(workspace.parent),
            "workspace": str(workspace),
            "file_tools_enabled": True,
            "folders": view["folders"],
            "categories": view["categories"],
            "note": view["note"],
        }
    )


@router.get("/file-access")
async def get_file_access(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    """查看个人文件访问范围与当前可访问文件夹。"""
    return ok(
        await file_access_service.async_file_access_view(
            {"session": db, "user": user}
        )
    )


@router.put("/file-access")
async def save_file_access(
    body: UserFileAccessIn,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """保存个人文件访问设置（只能关闭管理员已开放的文件夹）。"""
    return ok(
        await file_access_service.async_save_user_file_access(
            {
                "session": db,
                "user": user,
                "data": body.model_dump(exclude_none=True),
            }
        ),
        "文件访问设置已保存",
    )


@router.delete("/file-access")
async def reset_file_access(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    """恢复跟随管理员默认的文件访问设置。"""
    return ok(
        await file_access_service.async_reset_user_file_access(
            {"session": db, "user": user}
        ),
        "已恢复跟随管理员默认",
    )



@router.get("/providers")
async def user_providers(_: CurrentUser):
    return ok(agent_config_service.PROVIDERS)


@router.get("/config")
async def get_agent_config(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    return ok(await user_config_service.async_view({"session": db, "user": user}))


@router.put("/config")
async def save_agent_config(
    body: UserAgentConfigIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    return ok(
        await user_config_service.async_save(
            {"session": db, "user": user, "data": body.model_dump()}
        ),
        "Agent 配置已保存",
    )


@router.delete("/config")
async def reset_agent_config(user: CurrentUser, db: AsyncSession = Depends(get_db)):
    return ok(
        await user_config_service.async_reset({"session": db, "user": user}),
        "已恢复跟随系统默认",
    )


@router.post("/models")
async def fetch_user_models(
    body: ModelFetchIn, user: CurrentUser, db: AsyncSession = Depends(get_db)
):
    effective = await user_config_service.async_effective({"session": db, "user": user})
    api_key = body.api_key
    if not api_key or api_key == SENTINEL:
        api_key = str(effective.get("api_key") or "")
    base_url = body.base_url or str(effective.get("base_url") or "")
    provider = body.provider or str(effective.get("provider") or "")
    return ok(
        await agent_config_service.async_fetch_models(
            {
                "provider": provider,
                "base_url": base_url,
                "api_key": api_key,
            }
        ),
        "模型列表已获取",
    )


@router.post("/models/test")
async def test_user_model(
    body: ModelTestIn, user: User = Depends(require_permission("ai.use")),
    db: AsyncSession = Depends(get_db),
):
    """用真实对话引擎发一句话，确认模型能否正常应答（无需新建对话窗口）。"""
    return ok(
        await llm_test.async_test_chat(
            {"session": db, "user": user, "data": body.model_dump()}
        ),
        "模型可正常对话",
    )

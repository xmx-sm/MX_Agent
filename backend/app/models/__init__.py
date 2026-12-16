"""ORM 模型统一出口。"""

from app.models.agent import (
    A2AInvocation,
    A2APeer,
    A2ASessionMap,
    AgentAsyncTask,
    AgentAttachment,
    AgentConversation,
    AgentMessage,
    AgentModelCall,
    AgentToolConfirmation,
    StructuredOutputProfile,
    SuperAgentConfig,
    SuperAgentMember,
    RoundtableConfig,
    RoundtableMember,
    ModelPreset,
    UserAgentConfig,
    UserMcp,
    SystemMcp,
    UserScheduledJob,
    UserSkill,
    UserSubagent,
    VectorChunk,
    VectorDocument,
    VectorLibrary,
    VectorLibraryShare,
    VectorLog,
)
from app.models.common import new_id, utc_now
from app.models.tenant import Tenant
from app.models.account import RefreshTokenSession, UserApiKey, Identity, Department, User, UserPermissionState
from app.models.access import (
    PermissionDecisionAudit,
    ToolApprovalRequest,
    ToolCredentialProfile,
    SystemCredentialProfile,
    ToolPermissionAudit,
    ToolPolicy,
    UserToolConfig,
    UserToolMode,
    UserToolPermission,
)
from app.models.integrations import BotIdentityMap, BotSessionMap, BotWorker, UserBot
from app.models.system import Menu, RolePermission, SystemConfig, TenantConfig, UserMenuPref

__all__ = [
    "AgentConversation",
    "AgentAsyncTask",
    "AgentMessage",
    "AgentModelCall",
    "AgentAttachment",
    "AgentToolConfirmation",
    "UserAgentConfig",
    "StructuredOutputProfile",
    "UserSkill",
    "UserMcp",
    "SystemMcp",
    "UserSubagent",
    "VectorLibrary",
    "VectorDocument",
    "VectorLog",
    "VectorChunk",
    "VectorLibraryShare",
    "SuperAgentConfig",
    "SuperAgentMember",
    "RoundtableConfig",
    "RoundtableMember",
    "ModelPreset",
    "A2APeer",
    "A2AInvocation",
    "A2ASessionMap",
    "UserScheduledJob",
    "RefreshTokenSession",
    "UserApiKey",
    "Identity",
    "Department",
    "User",
    "UserPermissionState",
    "UserToolMode",
    "UserToolPermission",
    "UserToolConfig",
    "ToolPermissionAudit",
    "PermissionDecisionAudit",
    "ToolApprovalRequest",
    "ToolCredentialProfile",
    "SystemCredentialProfile",
    "ToolPolicy",
    "BotSessionMap",
    "BotIdentityMap",
    "BotWorker",
    "UserBot",
    "SystemConfig",
    "RolePermission",
    "Menu",
    "UserMenuPref",
    "TenantConfig",
    "Tenant",
    "new_id",
    "utc_now",
]


def _inject_tenant_columns() -> None:
    """给租户内表统一注入 tenant_id 列（集中一处，避免逐模型编辑）。"""
    from sqlalchemy import Column, String

    from app.core.database import Base
    from app.core.tenancy import TENANT_TABLES, register_tenant_stamp

    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if table is None or table.name not in TENANT_TABLES:
            continue
        if "tenant_id" in table.c:
            continue
        col = Column("tenant_id", String(36), nullable=True, index=True)
        table.append_column(col)
        mapper.add_property("tenant_id", col)
    register_tenant_stamp(Base)


_inject_tenant_columns()

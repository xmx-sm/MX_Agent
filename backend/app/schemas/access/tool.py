"""AI 工具权限请求模型。"""

from pydantic import BaseModel, Field


class ToolItemIn(BaseModel):
    group: str
    tool: str = ""


class ToolSetIn(BaseModel):
    mode: str = "all"
    items: list[ToolItemIn] = Field(default_factory=list)


class ToolNarrowIn(BaseModel):
    group: str
    tool: str = ""
    enabled: bool = False


class ToolBulkIn(BaseModel):
    """批量设置工具可使用/需审批：scope=available|approval。"""

    scope: str = "available"
    enabled: bool = True


class ToolPolicyIn(BaseModel):
    new_user_mode: str = "all"
    items: list[ToolItemIn] = Field(default_factory=list)
    approvals: list[ToolItemIn] = Field(default_factory=list)

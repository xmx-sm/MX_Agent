"""工具连接配置请求模型。"""

from typing import Any

from pydantic import BaseModel, Field


class ToolConfigIn(BaseModel):
    use_default: bool = True
    profile_id: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class CredentialProfileIn(BaseModel):
    id: str = ""
    category: str = ""
    name: str = ""
    description: str = ""
    ai_readable: bool | None = None
    is_default: bool | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    source: str = "user"
    set_default: bool = False

"""Agent 资源：Skills / MCP / 子智能体请求模型。"""

from typing import Any

from pydantic import BaseModel, Field


class ToggleIn(BaseModel):
    is_active: bool = True


class McpSaveIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    mcp_type: str = "http"
    url: str = ""
    command: str = ""
    args: list[Any] = Field(default_factory=list)
    env: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class SubagentSaveIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    system_prompt: str
    llm_config: dict = Field(default_factory=dict)
    model_profile_id: str = ""
    credential_profile_ids: dict[str, str] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    mode: str = "auto"
    is_active: bool = True
    memory_enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    ephemeral: bool = False
    ttl_seconds: int | None = None


class MemoryToggleIn(BaseModel):
    enabled: bool


class MemoryWriteIn(BaseModel):
    content: str = ""

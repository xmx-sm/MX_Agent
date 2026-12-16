"""Agent 模型配置请求模型。"""

from pydantic import BaseModel, Field


class ModelFetchIn(BaseModel):
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    key_config: str = ""


class ModelTestIn(BaseModel):
    model_source: str = "own"  # system | own | custom | preset
    preset_id: str = ""
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float | None = None
    max_tokens: int | None = None
    context_window: int | None = None
    stream: bool | None = None
    think: bool | None = None
    thinking_budget: int | None = None
    reasoning_effort: str = ""
    system_prompt: str = ""
    prompt: str = ""
    timeout: int = 60


class UserAgentConfigIn(BaseModel):
    use_system_default: bool = False
    provider: str = "openai-compatible"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 4096
    context_window: int = 131072
    stream: bool = True
    think: bool = False
    thinking_budget: int = 0
    reasoning_effort: str = "medium"
    memory_enabled: bool = False
    system_prompt: str = ""
    structured_output_enabled: bool | None = None
    structured_output_fields: list[dict] | None = None
    structured_output_profile_id: str | None = None
    generation_configured: bool | None = None
    thinking_configured: bool | None = None


class StructuredProfileIn(BaseModel):
    id: str = ""
    name: str = ""
    description: str = ""
    fields: list[dict] = Field(default_factory=list)
    provider: str = "openai-compatible"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 4096
    context_window: int = 131072
    think: bool = False
    thinking_budget: int = 0
    reasoning_effort: str = "medium"
    system_prompt: str = ""


class ApiKeyCreateIn(BaseModel):
    name: str = ""
    profile_id: str = ""
    allow_tools: bool = True
    allowed_tools: list[str] = Field(default_factory=list)
    allow_structured_output: bool = True
    allowed_profile_ids: list[str] = Field(default_factory=list)
    rate_limit_per_minute: int = 0


class ApiKeyUpdateIn(BaseModel):
    name: str | None = None
    profile_id: str | None = None
    allow_tools: bool | None = None
    allowed_tools: list[str] | None = None
    allow_structured_output: bool | None = None
    allowed_profile_ids: list[str] | None = None
    rate_limit_per_minute: int | None = None


class AgentInvokeIn(BaseModel):
    input: str
    conversation_id: str | None = None
    structured_output: bool | None = None
    fields: list[dict] | None = None
    profile_id: str = ""
    profile_name: str = ""
    tools_enabled: bool = False


class AgentAsyncInvokeIn(AgentInvokeIn):
    callback_url: str = ""
    idempotency_key: str = ""


class FileAccessToggleIn(BaseModel):
    read: bool | None = None
    write: bool | None = None


class UserFileAccessIn(BaseModel):
    workspace: bool | FileAccessToggleIn | None = None
    personal: bool | FileAccessToggleIn | None = None
    department: bool | FileAccessToggleIn | None = None
    company: bool | FileAccessToggleIn | None = None
    system: bool | FileAccessToggleIn | None = None

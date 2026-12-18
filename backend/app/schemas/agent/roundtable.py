"""圆桌论坛请求模型。"""

from pydantic import BaseModel, Field


class ModelPresetIn(BaseModel):
    id: str | None = None
    name: str
    description: str = ""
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


class RoundtableSaveIn(BaseModel):
    id: str | None = None
    name: str = "圆桌论坛"
    description: str = ""
    enabled: bool = False
    max_rounds: int = 8
    relay: str = "mention"
    auto_start: bool = False
    moderator_member_id: str | None = None
    workspace_enabled: bool = False
    members: list[dict] = Field(default_factory=list)


class RoundtableConversationIn(BaseModel):
    roundtable_id: str
    title: str | None = None


class RoundtableStreamIn(BaseModel):
    conversation_id: str
    content: str = Field(default="", max_length=100000)
    attachment_ids: list[str] = Field(default_factory=list)
    max_rounds: int | None = None
    mode: str = "auto"  # auto / step

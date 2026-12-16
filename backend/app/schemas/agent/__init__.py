"""Agent 领域请求模型统一出口。"""

from app.schemas.agent.automation import ScheduledSaveIn, ScheduledToggleIn
from app.schemas.agent.chat import ChatConfirmIn, ChatStreamIn, ConversationCreateIn, TtsIn
from app.schemas.agent.collaboration import (
    A2AInboundIn,
    A2AInvokeIn,
    A2APeerIn,
    SuperAgentSaveIn,
    SuperConversationIn,
)
from app.schemas.agent.config import (
    AgentInvokeIn,
    AgentAsyncInvokeIn,
    ApiKeyCreateIn,
    ApiKeyUpdateIn,
    ModelFetchIn,
    ModelTestIn,
    UserAgentConfigIn,
    UserFileAccessIn,
    StructuredProfileIn,
)
from app.schemas.agent.conversation import ConversationBranchIn, ConversationRenameIn
from app.schemas.agent.knowledge import (
    KnowledgeSearchIn,
    LibraryCreateIn,
    LibraryShareIn,
    LibraryUpdateIn,
    ParseConfigIn,
    RagSearchIn,
)
from app.schemas.agent.resources import (
    MemoryToggleIn,
    MemoryWriteIn,
    McpSaveIn,
    SubagentSaveIn,
    ToggleIn,
)
from app.schemas.agent.roundtable import (
    ModelPresetIn,
    RoundtableConversationIn,
    RoundtableSaveIn,
    RoundtableStreamIn,
)

__all__ = [
    "ChatStreamIn",
    "ChatConfirmIn",
    "ConversationCreateIn",
    "TtsIn",
    "ConversationRenameIn",
    "ConversationBranchIn",
    "ModelFetchIn",
    "ModelTestIn",
    "UserAgentConfigIn",
    "UserFileAccessIn",
    "StructuredProfileIn",
    "ApiKeyCreateIn",
    "ApiKeyUpdateIn",
    "AgentInvokeIn",
    "AgentAsyncInvokeIn",
    "KnowledgeSearchIn",
    "LibraryCreateIn",
    "LibraryUpdateIn",
    "LibraryShareIn",
    "ParseConfigIn",
    "RagSearchIn",
    "MemoryToggleIn",
    "MemoryWriteIn",
    "McpSaveIn",
    "SubagentSaveIn",
    "ToggleIn",
    "SuperAgentSaveIn",
    "SuperConversationIn",
    "RoundtableSaveIn",
    "RoundtableConversationIn",
    "RoundtableStreamIn",
    "ModelPresetIn",
    "A2APeerIn",
    "A2AInvokeIn",
    "A2AInboundIn",
    "ScheduledSaveIn",
    "ScheduledToggleIn",
]

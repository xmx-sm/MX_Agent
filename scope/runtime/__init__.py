# -*- coding: utf-8 -*-
"""Scope 独立 Agent Runtime。

不启动 FastAPI、不依赖原项目数据库结构，可直接作为 Python 模块导入使用。
"""

from .agent_engine import AgentDefinition, ReActEngine, VersionRegistry
from .collaboration import MultiAgentCoordinator, PeerRegistry
from .config import RuntimeConfig
from .evaluation import (
    evaluate_answer_accuracy, evaluate_memory_retrieval,
    evaluate_permission_filter, evaluate_retrieval, evaluate_retrieval_async,
)
from .errors import (
    ConfigError, DelegationLimitError, IdentityError, MaxTurnsExceeded,
    PermissionDenied, RuntimeErrorBase, StepTimeoutError, TaskNotFound,
    TaskStateError, TaskTimeoutError, ToolExecutionError, ToolNotFound,
    ToolValidationError,
)
from .llm import FunctionModelClient, ModelResponse, OpenAICompatClient, create_model_client
from .memory import MemoryManager
from .runtime import ScopeRuntime, create_runtime
from .scheduler import Scheduler
from .security import (
    Identity, IdentityResolver, PermissionChecker, get_current_identity,
    mask_value,
)
from .store import Store, normalize_database_url
from .tasks import TaskManager
from .tools import MCPToolAdapter, ToolRegistry, ToolSpec
from .troubleshooting import Troubleshooter

__all__ = [
    "ScopeRuntime", "create_runtime", "RuntimeConfig", "Store",
    "normalize_database_url", "Identity", "IdentityResolver",
    "PermissionChecker", "get_current_identity", "mask_value",
    "ToolRegistry", "ToolSpec", "MCPToolAdapter",
    "MemoryManager", "ReActEngine", "AgentDefinition", "VersionRegistry",
    "TaskManager", "Scheduler", "MultiAgentCoordinator", "PeerRegistry",
    "Troubleshooter", "evaluate_retrieval", "evaluate_retrieval_async",
    "evaluate_answer_accuracy", "evaluate_permission_filter",
    "evaluate_memory_retrieval",
    "ModelResponse", "FunctionModelClient", "OpenAICompatClient",
    "create_model_client",
    "RuntimeErrorBase", "ConfigError", "IdentityError", "PermissionDenied",
    "ToolNotFound", "ToolValidationError", "ToolExecutionError",
    "TaskNotFound", "TaskStateError", "StepTimeoutError", "TaskTimeoutError",
    "MaxTurnsExceeded", "DelegationLimitError",
]

# -*- coding: utf-8 -*-
"""独立运行时异常类型。"""

from __future__ import annotations


class RuntimeErrorBase(Exception):
    """运行时基础异常。"""

    code = "runtime_error"

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.message = str(message)
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class ConfigError(RuntimeErrorBase):
    code = "config_error"


class IdentityError(RuntimeErrorBase):
    code = "identity_error"


class PermissionDenied(RuntimeErrorBase):
    code = "permission_denied"


class ToolNotFound(RuntimeErrorBase):
    code = "tool_not_found"


class ToolValidationError(RuntimeErrorBase):
    code = "tool_validation_error"


class ToolExecutionError(RuntimeErrorBase):
    code = "tool_execution_error"


class TaskNotFound(RuntimeErrorBase):
    code = "task_not_found"


class TaskStateError(RuntimeErrorBase):
    code = "task_state_error"


class StepTimeoutError(RuntimeErrorBase):
    code = "step_timeout"


class TaskTimeoutError(RuntimeErrorBase):
    code = "task_timeout"


class MaxTurnsExceeded(RuntimeErrorBase):
    code = "max_turns_exceeded"


class DelegationLimitError(RuntimeErrorBase):
    code = "delegation_limit"


__all__ = [
    "RuntimeErrorBase",
    "ConfigError",
    "IdentityError",
    "PermissionDenied",
    "ToolNotFound",
    "ToolValidationError",
    "ToolExecutionError",
    "TaskNotFound",
    "TaskStateError",
    "StepTimeoutError",
    "TaskTimeoutError",
    "MaxTurnsExceeded",
    "DelegationLimitError",
]

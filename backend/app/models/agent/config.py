"""用户级 Agent 模型配置。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.common import new_id

from app.core.database import Base
from app.models.common import utc_now


class UserAgentConfig(Base):
    """用户级 Agent 配置（覆盖系统默认）。"""

    __tablename__ = "user_agent_configs"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    use_system_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    provider: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    base_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    api_key: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.7)
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=4096)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=131072)
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    think: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    thinking_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reasoning_effort: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    memory_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    memory_configured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    generation_configured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    thinking_configured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    structured_output_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    structured_output_fields: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    structured_output_profile_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class StructuredOutputProfile(Base):
    """结构化输出配置快照：自定义字段 + 模型参数组合，可保存多份供不同场景选用。"""

    __tablename__ = "structured_output_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_structured_profile_user_name"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    fields: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    provider: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    base_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    api_key: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.7)
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=4096)
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=131072)
    think: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    thinking_budget: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reasoning_effort: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )

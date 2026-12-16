"""Skills、MCP 与子智能体配置模型。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.common import new_id, utc_now


class UserSkill(Base):
    __tablename__ = "user_skills"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_user_skill_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    directory: Mapped[str] = mapped_column(String(1000), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class UserMcp(Base):
    __tablename__ = "user_mcps"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_user_mcp_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mcp_type: Mapped[str] = mapped_column(String(20), nullable=False, default="http")
    url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    command: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    args: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    env: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    headers: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    scope: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SystemMcp(Base):
    """超管配置的系统级默认 MCP 服务（全局，可配置多个并分别启用）。"""

    __tablename__ = "system_mcps"
    __table_args__ = (UniqueConstraint("name", name="uq_system_mcp_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mcp_type: Mapped[str] = mapped_column(String(20), nullable=False, default="http")
    url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    command: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    args: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    env: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    headers: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class UserSubagent(Base):
    __tablename__ = "user_subagents"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_user_subagent_name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    llm_config: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    model_profile_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    credential_profile_ids: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    tools: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="auto")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    memory_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    use_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ephemeral: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

"""数据库连接与建表。"""

from collections.abc import AsyncGenerator

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy import text

from app.core.config import settings


class Base(DeclarativeBase):
    pass


engine_options: dict = {"echo": False, "pool_pre_ping": True}
if settings.database_url.startswith("postgresql"):
    engine_options.update(
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
    )
engine = create_async_engine(settings.db_app_url or settings.database_url, **engine_options)
# 迁移/建表用 owner 连接（database_url）；运行时 engine 可为受 RLS 约束的非超级用户。
migration_engine = (
    create_async_engine(settings.database_url, **engine_options)
    if settings.db_app_url and settings.db_app_url != settings.database_url
    else engine
)


class _TenantSessionCtx:
    """租户感知会话：按 contextvar 在专用连接上设置 RLS GUC，退出时 RESET。

    生成期工具与后台任务通过 asyncio.create_task 继承请求上下文，自动获得正确租户。
    无上下文（未设租户且非 bypass）时 GUC 为空，RLS 默认拒绝（fail closed）。
    """

    def __init__(self) -> None:
        self._conn = None
        self._session = None

    async def __aenter__(self) -> AsyncSession:
        from app.core.tenancy import apply_guc, current_tenant, is_bypass

        self._conn = await engine.connect().__aenter__()
        await apply_guc(self._conn, current_tenant(), is_bypass())
        # 结束 GUC 设置事务（会话级 GUC 保留），让会话拥有自身事务，commit 才能真正落库。
        await self._conn.commit()
        self._session = AsyncSession(bind=self._conn, expire_on_commit=False)
        return self._session

    async def __aexit__(self, exc_type, exc, tb) -> None:
        from app.core.tenancy import reset_guc

        try:
            await self._session.close()
            if exc_type is None:
                await self._conn.commit()
            else:
                await self._conn.rollback()
            await reset_guc(self._conn)
        finally:
            await self._conn.close()


class _TenantSessionFactory:
    def __call__(self) -> _TenantSessionCtx:
        return _TenantSessionCtx()


AsyncSessionLocal = _TenantSessionFactory()


async def get_db(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """租户感知会话：从 JWT 解析 tenant_id / 平台标记，设置上下文与会话 GUC。"""
    from app.core.tenancy import set_context, reset_context, tenant_from_request

    tid, bypass = tenant_from_request(request)
    tokens = set_context(tid, bypass)
    try:
        async with AsyncSessionLocal() as session:
            yield session
    finally:
        reset_context(tokens)


async def init_db() -> None:
    """导入全部模型并建表（存量表不会自动补列，新增列需手工 ALTER）。"""
    from app import models  # noqa: F401  确保模型注册到 Base.metadata

    async with migration_engine.begin() as conn:
        # 多 worker / 多实例同时启动时，串行化建表与幂等迁移，避免竞争。
        if conn.dialect.name == "postgresql":
            await conn.execute(text("SELECT pg_advisory_xact_lock(727272)"))
            # 迁移以 bypass 运行，FORCE RLS 下回填/建角色不受租户策略阻挡。
            await conn.execute(text("SELECT set_config('app.bypass_rls', 'on', false)"))
        await conn.run_sync(Base.metadata.create_all)
        # create_all 不会给存量表补列：这里做已知列的幂等迁移
        if conn.dialect.name == "postgresql":
            await conn.execute(
                text("ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar VARCHAR(500)")
            )
            await conn.execute(
                text(
                    "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                    "token_version INTEGER NOT NULL DEFAULT 0"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE menus ADD COLUMN IF NOT EXISTS "
                    "leader_only BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_tool_permissions ADD COLUMN IF NOT EXISTS "
                    "require_approval BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_tool_permissions ADD COLUMN IF NOT EXISTS "
                    "approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_tool_permissions ADD COLUMN IF NOT EXISTS "
                    "approval_sources TEXT NOT NULL DEFAULT '{}'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_agent_configs ADD COLUMN IF NOT EXISTS "
                    "think BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_agent_configs ADD COLUMN IF NOT EXISTS "
                    "thinking_budget INTEGER NOT NULL DEFAULT 0"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_agent_configs ADD COLUMN IF NOT EXISTS "
                    "reasoning_effort VARCHAR(20) NOT NULL DEFAULT 'medium'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS "
                    "cache_input_tokens INTEGER NOT NULL DEFAULT 0"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS "
                    "attachments TEXT NOT NULL DEFAULT '[]'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_agent_configs ADD COLUMN IF NOT EXISTS "
                    "memory_enabled BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_agent_configs ADD COLUMN IF NOT EXISTS "
                    "memory_configured BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            for column, ddl in (
                ("structured_output_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("structured_output_fields", "TEXT NOT NULL DEFAULT '[]'"),
                ("structured_output_profile_id", "VARCHAR(36) NOT NULL DEFAULT ''"),
                ("generation_configured", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("thinking_configured", "BOOLEAN NOT NULL DEFAULT FALSE"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE user_agent_configs ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            await conn.execute(
                text(
                    "ALTER TABLE user_tool_configs ADD COLUMN IF NOT EXISTS "
                    "profile_id VARCHAR(36) NOT NULL DEFAULT ''"
                )
            )
            for column, ddl in (
                ("profile_id", "VARCHAR(36) NOT NULL DEFAULT ''"),
                ("allow_tools", "BOOLEAN NOT NULL DEFAULT TRUE"),
                ("allowed_tools", "TEXT NOT NULL DEFAULT '[]'"),
                ("allow_structured_output", "BOOLEAN NOT NULL DEFAULT TRUE"),
                ("allowed_profile_ids", "TEXT NOT NULL DEFAULT '[]'"),
                ("rate_limit_per_minute", "INTEGER NOT NULL DEFAULT 0"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE user_api_keys ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            await conn.execute(
                text(
                    "ALTER TABLE tool_credential_profiles ADD COLUMN IF NOT EXISTS "
                    "description VARCHAR(500) NOT NULL DEFAULT ''"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE tool_credential_profiles ADD COLUMN IF NOT EXISTS "
                    "ai_readable BOOLEAN NOT NULL DEFAULT TRUE"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE tool_credential_profiles ADD COLUMN IF NOT EXISTS "
                    "scope VARCHAR(20) NOT NULL DEFAULT 'user'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE tool_credential_profiles ADD COLUMN IF NOT EXISTS "
                    "created_by VARCHAR(36) NOT NULL DEFAULT ''"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_mcps ADD COLUMN IF NOT EXISTS "
                    "scope VARCHAR(20) NOT NULL DEFAULT 'user'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_mcps ADD COLUMN IF NOT EXISTS "
                    "created_by VARCHAR(36) NOT NULL DEFAULT ''"
                )
            )
            for column, ddl in (
                ("callback_secret", "VARCHAR(128) NOT NULL DEFAULT ''"),
                ("callback_attempts", "INTEGER NOT NULL DEFAULT 0"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE agent_async_tasks ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            await conn.execute(
                text(
                    "ALTER TABLE user_subagents ADD COLUMN IF NOT EXISTS "
                    "model_profile_id VARCHAR(36) NOT NULL DEFAULT ''"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_subagents ADD COLUMN IF NOT EXISTS "
                    "credential_profile_ids TEXT NOT NULL DEFAULT '{}'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS "
                    "structured_output TEXT NOT NULL DEFAULT ''"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE vector_documents ADD COLUMN IF NOT EXISTS "
                    "parse_requested BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
            for column, ddl in (
                ("auto_parse", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("parse_interval", "INTEGER NOT NULL DEFAULT 300"),
                ("last_scan_at", "TIMESTAMPTZ"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE vector_libraries ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            for column, ddl in (
                ("origin", "VARCHAR(20)"),
                ("super_agent_id", "VARCHAR(36)"),
                ("super_agent_member_id", "VARCHAR(36)"),
                ("parent_conversation_id", "VARCHAR(36)"),
                ("roundtable_id", "VARCHAR(36)"),
                ("roundtable_state", "TEXT NOT NULL DEFAULT '{}'"),
                ("profile_id", "VARCHAR(36) NOT NULL DEFAULT ''"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE agent_conversations ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            for column, ddl in (
                ("speaker", "VARCHAR(100)"),
                ("speaker_member_id", "VARCHAR(36)"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            await conn.execute(
                text(
                    "ALTER TABLE user_subagents ADD COLUMN IF NOT EXISTS "
                    "llm_config TEXT NOT NULL DEFAULT '{}'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_subagents ADD COLUMN IF NOT EXISTS "
                    "memory_enabled BOOLEAN NOT NULL DEFAULT TRUE"
                )
            )
            for column, ddl in (
                ("tags", "TEXT NOT NULL DEFAULT '[]'"),
                ("use_count", "INTEGER NOT NULL DEFAULT 0"),
                ("last_used_at", "TIMESTAMPTZ"),
                ("ephemeral", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("expires_at", "TIMESTAMPTZ"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE user_subagents ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            for table in (
                "user_subagents",
                "user_agent_configs",
                "user_tool_configs",
                "user_scheduled_jobs",
                "a2a_peers",
                "user_skills",
                "user_mcps",
                "vector_libraries",
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS "
                        "source VARCHAR(20) NOT NULL DEFAULT 'user'"
                    )
                )
            await conn.execute(
                text(
                    "ALTER TABLE tool_policies ADD COLUMN IF NOT EXISTS "
                    "default_approvals TEXT NOT NULL DEFAULT '[]'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE user_mcps ADD COLUMN IF NOT EXISTS "
                    "headers TEXT NOT NULL DEFAULT '{}'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE a2a_peers ADD COLUMN IF NOT EXISTS "
                    "allowed_tools TEXT NOT NULL DEFAULT '[]'"
                )
            )
            await conn.execute(
                text(
                    "ALTER TABLE a2a_peers ADD COLUMN IF NOT EXISTS "
                    "protocol_config TEXT NOT NULL DEFAULT '{}'"
                )
            )
            for column, ddl in (
                ("relay", "VARCHAR(10) NOT NULL DEFAULT 'mention'"),
                ("auto_start", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("workspace_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("workspace_path", "VARCHAR(1000) NOT NULL DEFAULT ''"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE roundtable_configs ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            for column, ddl in (
                ("model_source", "VARCHAR(10) NOT NULL DEFAULT 'own'"),
                ("preset_id", "VARCHAR(36)"),
                ("tools_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("allowed_tools", "TEXT NOT NULL DEFAULT '[]'"),
            ):
                await conn.execute(
                    text(
                        f"ALTER TABLE roundtable_members ADD COLUMN IF NOT EXISTS "
                        f"{column} {ddl}"
                    )
                )
            await _migrate_tenancy(conn)
            await _migrate_identities(conn)
            await _migrate_org(conn)
            await _migrate_bots(conn)
            await _ensure_app_role(conn)
            await _enable_rls(conn)


DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"


async def _migrate_tenancy(conn) -> None:
    """多租户：加 tenant_id / is_platform_admin 列、默认租户回填。

    分阶段：本函数只加列与回填，RLS 由 _enable_rls 在鉴权上下文接好后启用。
    """
    from app.core.tenancy import TENANT_TABLES

    await conn.execute(
        text("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_platform_admin BOOLEAN NOT NULL DEFAULT FALSE")
    )
    for table in TENANT_TABLES:
        await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(36)"))
        await conn.execute(
            text(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON {table} (tenant_id)")
        )
    # 默认租户（存量单租户数据归入）
    await conn.execute(
        text(
            "INSERT INTO tenants (id, name, plan, is_active, created_at, updated_at) "
            "VALUES (:id, '默认租户', 'free', TRUE, now(), now()) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {"id": DEFAULT_TENANT_ID},
    )
    for table in TENANT_TABLES:
        if table == "users":
            # 平台超管 tenant_id 恒为 NULL，回填须排除，避免每次启动被重置。
            await conn.execute(
                text(f"UPDATE {table} SET tenant_id = :tid WHERE tenant_id IS NULL AND is_platform_admin = FALSE"),
                {"tid": DEFAULT_TENANT_ID},
            )
        else:
            await conn.execute(
                text(f"UPDATE {table} SET tenant_id = :tid WHERE tenant_id IS NULL"),
                {"tid": DEFAULT_TENANT_ID},
            )
    # 仅把默认租户内、尚未升级的存量 super_admin 升为平台运营方（幂等，不误伤租户超管）。
    await conn.execute(
        text(
            "UPDATE users SET is_platform_admin = TRUE, tenant_id = NULL "
            "WHERE role = 'super_admin' AND is_platform_admin = FALSE AND tenant_id = :tid"
        ),
        {"tid": DEFAULT_TENANT_ID},
    )


async def _migrate_identities(conn) -> None:
    """身份与成员分离：加 users.identity_id，去除全局唯一约束，按 username 回填 identities。"""
    from app.models.common import new_id

    await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS identity_id VARCHAR(36)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_identity_id ON users (identity_id)"))
    # 先删 username/email/phone 的全局唯一约束（连同其支撑索引），再删残余独立唯一索引。
    cons = (await conn.execute(text(
        "SELECT conname FROM pg_constraint WHERE conrelid='users'::regclass AND contype='u'"
    ))).scalars().all()
    for name in cons:
        cols = (await conn.execute(text(
            "SELECT a.attname FROM pg_constraint c JOIN unnest(c.conkey) k ON true "
            "JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k "
            "WHERE c.conname=:n AND c.conrelid='users'::regclass"
        ), {"n": name})).scalars().all()
        if cols and set(cols) <= {"username", "email", "phone"}:
            await conn.execute(text(f'ALTER TABLE users DROP CONSTRAINT IF EXISTS "{name}"'))
    idx = (await conn.execute(text(
        "SELECT indexname FROM pg_indexes WHERE tablename='users' AND indexdef LIKE '%UNIQUE%' "
        "AND (indexdef LIKE '%username%' OR indexdef LIKE '%email%' OR indexdef LIKE '%phone%')"
    ))).scalars().all()
    for name in idx:
        await conn.execute(text(f'DROP INDEX IF EXISTS "{name}"'))
    # 回填：存量 user 按 username 生成/复用 identity
    rows = (await conn.execute(text(
        "SELECT id, username, email, password_hash, is_active FROM users WHERE identity_id IS NULL"
    ))).all()
    for uid, uname, email, ph, active in rows:
        iid = (await conn.execute(text("SELECT id FROM identities WHERE login_name=:n"), {"n": uname})).scalar()
        if not iid:
            await conn.execute(text(
                "INSERT INTO identities (id, login_name, email, password_hash, is_active, created_at, updated_at) "
                "VALUES (:id,:n,:e,:p,:a,now(),now()) ON CONFLICT (login_name) DO NOTHING"
            ), {"id": new_id(), "n": uname, "e": email, "p": ph, "a": active})
            iid = (await conn.execute(text("SELECT id FROM identities WHERE login_name=:n"), {"n": uname})).scalar()
        await conn.execute(text("UPDATE users SET identity_id=:i WHERE id=:u"), {"i": iid, "u": uid})


async def _migrate_org(conn) -> None:
    """部门与知识库共享范围：加列、替换共享唯一约束、回填存量共享。"""
    await conn.execute(text("ALTER TABLE users ADD COLUMN IF NOT EXISTS department_id VARCHAR(36)"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_department_id ON users (department_id)"))
    await conn.execute(text(
        "ALTER TABLE vector_library_shares ADD COLUMN IF NOT EXISTS scope_type VARCHAR(20) NOT NULL DEFAULT 'user'"
    ))
    await conn.execute(text("ALTER TABLE vector_library_shares ADD COLUMN IF NOT EXISTS target_id VARCHAR(36)"))
    await conn.execute(text(
        "UPDATE vector_library_shares SET target_id = target_user_id WHERE target_id IS NULL"
    ))
    await conn.execute(text("ALTER TABLE vector_library_shares ALTER COLUMN target_user_id DROP NOT NULL"))
    # 旧唯一约束 (library_id, target_user_id) → 新 (library_id, scope_type, target_id)
    await conn.execute(text("ALTER TABLE vector_library_shares DROP CONSTRAINT IF EXISTS uq_vector_share_target"))
    await conn.execute(text("DROP INDEX IF EXISTS uq_vector_share_target"))
    await conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_vector_share_scope "
        "ON vector_library_shares (library_id, scope_type, target_id)"
    ))


async def _migrate_bots(conn) -> None:
    """机器人归属与双模：加 scope_type/scope_id/mode，存量回填为个人。"""
    await conn.execute(text("ALTER TABLE user_bots ADD COLUMN IF NOT EXISTS scope_type VARCHAR(20) NOT NULL DEFAULT 'user'"))
    await conn.execute(text("ALTER TABLE user_bots ADD COLUMN IF NOT EXISTS scope_id VARCHAR(36)"))
    await conn.execute(text("ALTER TABLE user_bots ADD COLUMN IF NOT EXISTS mode VARCHAR(20) NOT NULL DEFAULT 'callback'"))
    await conn.execute(text("UPDATE user_bots SET scope_id = user_id WHERE scope_type = 'user' AND scope_id IS NULL"))
    await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_user_bots_scope_id ON user_bots (scope_id)"))


async def _ensure_app_role(conn) -> None:
    """创建/更新非超级用户应用角色并授权（仅当配置了 db_app_url）。"""
    if not settings.db_app_url or settings.db_app_url == settings.database_url:
        return
    from sqlalchemy.engine import make_url

    url = make_url(settings.db_app_url)
    role = str(url.username)
    pwd = (url.password or "").replace("'", "''")
    ident = role.replace('"', '""')
    exists = (await conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname=:r"), {"r": role})).first()
    if exists:
        await conn.execute(text(f'ALTER ROLE "{ident}" LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD \'{pwd}\''))
    else:
        await conn.execute(
            text(f'CREATE ROLE "{ident}" LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD \'{pwd}\'')
        )
    await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{ident}"'))
    await conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{ident}"'))
    await conn.execute(text(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{ident}"'))
    await conn.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{ident}"'))
    await conn.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO "{ident}"'))


async def _enable_rls(conn) -> None:
    """对租户内表启用 FORCE RLS + 租户隔离策略。

    超级用户连接会绕过 RLS；运行时改用非超级用户应用角色（db_app_url）后才真正强制。
    """
    from app.core.tenancy import TENANT_TABLES

    policy = (
        "USING (current_setting('app.bypass_rls', true) = 'on' "
        "OR tenant_id = current_setting('app.tenant_id', true)) "
        "WITH CHECK (current_setting('app.bypass_rls', true) = 'on' "
        "OR tenant_id = current_setting('app.tenant_id', true))"
    )
    for table in TENANT_TABLES:
        await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        await conn.execute(text(f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
        await conn.execute(text(f"CREATE POLICY tenant_isolation ON {table} {policy}"))


async def close_db() -> None:
    await engine.dispose()
    if migration_engine is not engine:
        await migration_engine.dispose()

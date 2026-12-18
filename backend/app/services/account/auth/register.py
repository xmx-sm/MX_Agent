"""注册业务：自助开户（建身份 + 租户 + 成员），支持同身份加入新租户。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ApiError, user_public
from app.core.security import hash_password, verify_password
from app.models import Identity, Tenant, User
from app.services.account.auth.rate_limit import async_rate_limit
from app.services.account.auth.token import async_issue_tokens
from app.services.config.service import async_get_config
from app.services.access.tools.policy import async_apply_new_user
from app.services.account.user.common import clean_optional


async def async_register(params: dict) -> dict:
    """注册用户

    参数：session / data / ip
    """
    session: AsyncSession = params["session"]
    data: dict = params["data"]
    ip: str = params["ip"]

    await async_rate_limit(
        {
            "session": session,
            "key": f"rl:register:{ip}",
            "max_key": "register_max_attempts",
            "window_key": "register_window_seconds",
            "max_default": 5,
            "window_default": 1800,
        }
    )
    if not await async_get_config(
        {"session": session, "key": "allow_register", "default": True}
    ):
        raise ApiError("当前未开放注册，请联系管理员")

    username = data["username"].strip()
    nickname = clean_optional({"value": data.get("nickname")}) or username
    email = clean_optional({"value": data.get("email")})
    phone = clean_optional({"value": data.get("phone")})
    password = data["password"]

    min_length = int(
        await async_get_config(
            {"session": session, "key": "password_min_length", "default": 6}
        )
    )
    if len(password) < min_length:
        raise ApiError(f"密码长度不能少于 {min_length} 位")

    # 身份级唯一：登录名/邮箱全局唯一。已存在则须密码匹配方可加入新租户。
    stmt = select(Identity).where(Identity.login_name == username)
    if email:
        stmt = select(Identity).where(
            (Identity.login_name == username) | (Identity.email == email)
        )
    identity = (await session.execute(stmt)).scalars().first()
    if identity is not None:
        if not verify_password(password, identity.password_hash):
            raise ApiError("该账号已注册，请直接登录或更换账号/邮箱")
    else:
        identity = Identity(
            login_name=username,
            email=email,
            password_hash=hash_password(password),
            is_active=True,
        )
        session.add(identity)
        await session.flush()

    tenant_name = clean_optional({"value": data.get("tenant_name")}) or f"{nickname}的组织"
    tenant = Tenant(name=tenant_name[:120])
    session.add(tenant)
    await session.flush()

    default_role = str(
        await async_get_config(
            {"session": session, "key": "default_role", "default": "user"}
        )
        or "user"
    ).strip().lower()
    if default_role not in ("user", "admin"):
        default_role = "user"

    user = User(
        identity_id=identity.id,
        username=username,
        nickname=nickname,
        email=email,
        phone=phone,
        password_hash=identity.password_hash,
        # 自助注册角色遵循系统配置 default_role（默认普通用户 user）；
        # 绝不授予平台超级管理员，租户内更高权限仍需由平台超管分配。
        role=default_role,
        is_platform_admin=False,
        tenant_id=tenant.id,
        is_active=True,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    await async_apply_new_user({"session": session, "user": user})
    return {
        "user": user_public(user),
        "tokens": await async_issue_tokens({"session": session, "user": user}),
    }
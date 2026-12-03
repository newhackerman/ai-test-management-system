"""
认证相关功能
"""

from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.user import User
from .database import get_db_session
from .security import is_session_active, verify_token

# HTTP Bearer 认证
security = HTTPBearer()


class _UserAttrDict(dict):
    """同时支持 `user.id` 属性访问与 `user["id"]` 字典访问的兼容容器。

    历史上 core.auth / core.security 的 get_current_user 返回 dict，
    但大量路由层使用 `current_user.id` 属性访问，会抛
    `'dict' object has no attribute 'id'`。这里用 dict 子类统一两者，
    避免批量改 import 引入回归风险。
    """

    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError:
            # 对布尔/标志类属性返回安全默认值，避免 AttributeError 中断业务逻辑
            if name in ("is_admin", "is_superuser", "is_staff"):
                return False
            if name in ("role", "role_id", "role_ids"):
                return None
            raise AttributeError(name)

    def __setattr__(self, name: str, value):
        self[name] = value


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db_session),
) -> _UserAttrDict:
    """
    获取当前用户信息

    Args:
        credentials: HTTP认证凭据

    Returns:
        _UserAttrDict: 用户信息（同时支持 .attr 与 ["key"] 访问）

    Raises:
        HTTPException: 认证失败时抛出异常
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = verify_token(credentials.credentials)
        if payload is None:
            raise credentials_exception

        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception

        # 查库校验：用户须存在且为 ACTIVE，会话须未撤销。只做校验，不改变
        # 返回的字典字段（is_admin/is_superuser/role 仍按旧规则取自令牌
        # 或安全默认值；JWT 里不含这些字段，见 audit.py 的说明）。
        user = (
            await db.execute(select(User).where(User.id == int(user_id)))
        ).scalar_one_or_none()
        if not await is_session_active(db, user, payload.get("sid")):
            raise credentials_exception

        return _UserAttrDict(
            {
                "id": int(user_id),
                "username": payload.get("username"),
                "email": payload.get("email"),
                "is_active": payload.get("is_active", True),
                "is_superuser": payload.get(
                    "is_superuser", payload.get("is_admin", False)
                ),
                "is_admin": payload.get("is_admin", payload.get("is_superuser", False)),
                "role": payload.get("role"),
            }
        )

    except Exception:
        raise credentials_exception


async def get_current_user_optional(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(
        HTTPBearer(auto_error=False)
    ),
    db: AsyncSession = Depends(get_db_session),
) -> Optional[_UserAttrDict]:
    """
    获取当前用户信息（可选）

    Args:
        credentials: HTTP认证凭据

    Returns:
        Optional[_UserAttrDict]: 用户信息，认证失败返回None
    """
    # 原先是同步函数却直接返回未 await 的 get_current_user() 协程，
    # 调用方拿到协程对象而非用户信息；且 security 默认 auto_error=True，
    # 无凭据时抛 401 而不是返回 None。这里一并修正。
    if not credentials:
        return None
    try:
        return await get_current_user(credentials, db)
    except HTTPException:
        return None


def require_permission(permission: str):
    """
    权限装饰器

    Args:
        permission: 所需权限
    """

    def decorator(func):
        async def wrapper(*args, **kwargs):
            # 这里可以实现权限检查逻辑
            return await func(*args, **kwargs)

        return wrapper

    return decorator


def require_role(role: str):
    """
    角色装饰器

    Args:
        role: 所需角色
    """

    def decorator(func):
        async def wrapper(*args, **kwargs):
            # 这里可以实现角色检查逻辑
            return await func(*args, **kwargs)

        return wrapper

    return decorator

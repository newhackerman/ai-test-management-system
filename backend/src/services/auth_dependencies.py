"""
认证依赖项模块
提供FastAPI路由所需的认证依赖函数
"""

from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.database import get_db_session
from ..core.security import is_session_active
from ..models.permission import Permission, RolePermission, UserPermission
from ..models.user import User, UserRole, UserStatus
from ..utils.jwt import jwt_service

# 安全方案
security = HTTPBearer()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db_session),
) -> User:
    """获取当前用户"""
    token = credentials.credentials

    # 验证token
    payload = jwt_service.verify_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的访问令牌",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的访问令牌",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 查询用户
    query = select(User).where(User.id == int(user_id))
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户账户不可用",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 会话须仍有效（登出后旧令牌立即失效）
    if not await is_session_active(db, user, payload.get("sid")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="会话已失效，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return user


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """获取当前激活用户"""
    if current_user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="用户账户未激活"
        )
    return current_user


async def get_current_superuser(current_user: User = Depends(get_current_user)) -> User:
    """获取当前超级用户"""
    if not current_user.is_superuser:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="权限不足")
    return current_user


# ---------------------------------------------------------------------------
# Permission guard (security batch 2: B-02 / B-05)
#
# Same semantics as the existing guards in api/users.py and
# api/permissions.py (superuser passes, otherwise the named permission
# code is required, 403 detail "需要权限: <code>"), except the granted
# codes are resolved from the database -- role permissions
# (role_permissions via user_roles) union direct grants
# (user_permissions), active permissions only, mirroring
# api/auth.py::_get_user_roles_permissions. The older guards only look
# at a ``permissions`` attribute that get_current_user never populates,
# so in practice only superusers pass them; resolving grants from the
# DB keeps non-superuser roles that were actually granted a code
# (e.g. ops -> audit:view, tester -> test:view) working.
# ---------------------------------------------------------------------------


def _user_id_of(user) -> int:
    if user is None:
        return 0
    if isinstance(user, dict):
        return int(user.get("id") or user.get("user_id") or user.get("sub") or 0)
    return int(getattr(user, "id", 0) or 0)


def _attached_permission_codes(user) -> set:
    """Permission codes already attached to the user object, if any."""
    if isinstance(user, dict):
        perms = user.get("permissions") or []
    else:
        try:
            perms = getattr(user, "permissions", None) or []
        except Exception:
            perms = []
    codes = set()
    for perm in perms:
        if isinstance(perm, str):
            codes.add(perm)
        elif isinstance(perm, dict):
            if perm.get("code"):
                codes.add(perm["code"])
        elif getattr(perm, "code", None):
            codes.add(perm.code)
    return codes


def _codes_satisfy(granted: set, required) -> bool:
    for code in required:
        for grant in granted:
            if grant == "*" or grant == code:
                return True
            if grant.endswith(":*") and code.startswith(grant[:-1]):
                return True
    return False


def _is_superuser_attr(user) -> bool:
    if isinstance(user, dict):
        return bool(user.get("is_superuser"))
    return bool(getattr(user, "is_superuser", False))


def _permission_codes_query(user_id: int):
    role_perms = (
        select(Permission.code)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user_id, Permission.is_active == True)  # noqa: E712
    )
    direct_perms = (
        select(Permission.code)
        .join(UserPermission, UserPermission.permission_id == Permission.id)
        .where(
            UserPermission.user_id == user_id, Permission.is_active == True
        )  # noqa: E712
    )
    return role_perms, direct_perms


async def user_has_any_permission(session, user, *codes: str) -> bool:
    """True for superusers and users granted any of ``codes``.

    ``session`` is an AsyncSession. The superuser flag is re-checked in
    the DB because some auth paths hand back a token-derived dict whose
    is_superuser is always False (see api/audit.py).
    """
    if _is_superuser_attr(user):
        return True
    if _codes_satisfy(_attached_permission_codes(user), codes):
        return True
    user_id = _user_id_of(user)
    if not user_id or session is None:
        return False
    row = (
        await session.execute(select(User.is_superuser).where(User.id == user_id))
    ).first()
    if row and row[0]:
        return True
    granted = set()
    for query in _permission_codes_query(user_id):
        granted.update((await session.execute(query)).scalars().all())
    return _codes_satisfy(granted, codes)


def user_has_any_permission_sync(session, user, *codes: str) -> bool:
    """Sync-session variant of :func:`user_has_any_permission`."""
    if _is_superuser_attr(user):
        return True
    if _codes_satisfy(_attached_permission_codes(user), codes):
        return True
    user_id = _user_id_of(user)
    if not user_id or session is None:
        return False
    row = session.execute(select(User.is_superuser).where(User.id == user_id)).first()
    if row and row[0]:
        return True
    granted = set()
    for query in _permission_codes_query(user_id):
        granted.update(session.execute(query).scalars().all())
    return _codes_satisfy(granted, codes)


async def require_any_permission(session, user, *codes: str) -> None:
    if not await user_has_any_permission(session, user, *codes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"需要权限: {codes[0]}",
        )


def require_any_permission_sync(session, user, *codes: str) -> None:
    if not user_has_any_permission_sync(session, user, *codes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"需要权限: {codes[0]}",
        )


async def get_optional_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(
        HTTPBearer(auto_error=False)
    ),
    db: AsyncSession = Depends(get_db_session),
) -> Optional[User]:
    """获取可选的当前用户（允许匿名访问）"""
    if not credentials:
        return None

    try:
        return await get_current_user(credentials, db)
    except HTTPException:
        return None

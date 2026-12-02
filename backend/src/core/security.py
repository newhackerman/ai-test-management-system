"""
安全相关工具函数
"""

import secrets
import string
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Union

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import EmailStr
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.user import User, UserSession, UserStatus
from .config import settings
from .database import get_db_session

# 密码加密上下文
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# HTTP Bearer 认证
security = HTTPBearer()


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    验证密码

    Args:
        plain_password: 明文密码
        hashed_password: 哈希密码

    Returns:
        bool: 密码是否匹配
    """
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """
    获取密码哈希值

    Args:
        password: 明文密码

    Returns:
        str: 哈希密码
    """
    return pwd_context.hash(password)


def create_access_token(
    data: Dict[str, Any], expires_delta: Optional[timedelta] = None
) -> str:
    """
    创建访问令牌

    Args:
        data: 令牌数据
        expires_delta: 过期时间

    Returns:
        str: 访问令牌
    """
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(
            minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
        )

    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(
        to_encode, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM
    )
    return encoded_jwt


def verify_token(token: str) -> Optional[Dict[str, Any]]:
    """
    验证令牌

    Args:
        token: 访问令牌

    Returns:
        Optional[Dict[str, Any]]: 令牌数据，验证失败返回None
    """
    try:
        payload = jwt.decode(
            token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
        )
        return payload
    except JWTError:
        return None


async def is_session_active(
    db: AsyncSession, user: Optional[User], session_id: Optional[str]
) -> bool:
    """会话是否仍有效：用户须存在且为 ACTIVE，会话行须存在并处于激活态。

    登出/禁用/删除账号后，旧令牌（访问令牌与刷新令牌）凭此立即失效。
    注意：只校验会话的激活态，不校验会话行的 expires_at——刷新令牌
    有效期（7 天）长于会话行超时（60 分钟），按 expires_at 校验会破坏
    正常刷新；访问令牌本身另有 JWT exp 兜底。无 sid 的旧令牌（修复前
    签发）无法对应会话，一律视为失效，持有人需重新登录。
    """
    if not session_id or not user or user.status != UserStatus.ACTIVE:
        return False
    row = (
        await db.execute(
            select(UserSession).where(
                and_(
                    UserSession.user_id == user.id,
                    UserSession.session_token == session_id,
                    UserSession.is_active == True,  # noqa: E712
                )
            )
        )
    ).scalar_one_or_none()
    return row is not None


def generate_random_password(length: int = 12) -> str:
    """
    生成随机密码

    Args:
        length: 密码长度

    Returns:
        str: 随机密码
    """
    # 确保密码包含大小写字母、数字和特殊字符
    lowercase = string.ascii_lowercase
    uppercase = string.ascii_uppercase
    digits = string.digits
    special = string.punctuation

    # 从每个类别中至少选择一个字符
    password = [
        secrets.choice(lowercase),
        secrets.choice(uppercase),
        secrets.choice(digits),
        secrets.choice(special),
    ]

    # 填充剩余长度
    all_chars = lowercase + uppercase + digits + special
    for _ in range(length - 4):
        password.append(secrets.choice(all_chars))

    # 打乱字符顺序
    secrets.SystemRandom().shuffle(password)

    return "".join(password)


def generate_secure_token(length: int = 32) -> str:
    """
    生成安全令牌

    Args:
        length: 令牌长度

    Returns:
        str: 安全令牌
    """
    return secrets.token_urlsafe(length)


def is_valid_email(email: str) -> bool:
    """
    验证邮箱格式

    Args:
        email: 邮箱地址

    Returns:
        bool: 邮箱格式是否有效
    """
    try:
        EmailStr.validate(email)
        return True
    except:
        return False


def is_strong_password(password: str) -> bool:
    """
    检查密码强度

    Args:
        password: 密码

    Returns:
        bool: 密码是否足够强
    """
    if len(password) < settings.MIN_PASSWORD_LENGTH:
        return False

    # 检查密码复杂度
    has_lowercase = any(c.islower() for c in password)
    has_uppercase = any(c.isupper() for c in password)
    has_digit = any(c.isdigit() for c in password)
    has_special = any(c in string.punctuation for c in password)

    # 至少包含三种类型的字符
    complexity_score = sum([has_lowercase, has_uppercase, has_digit, has_special])
    return complexity_score >= 3


def sanitize_input(input_str: str) -> str:
    """
    清理输入字符串，防止XSS攻击

    Args:
        input_str: 输入字符串

    Returns:
        str: 清理后的字符串
    """
    # 这里可以实现更复杂的输入清理逻辑
    # 例如移除HTML标签、JavaScript代码等
    return input_str.strip()


class _UserAttrDict(dict):
    """同时支持 `user.id` 属性访问与 `user["id"]` 字典访问的兼容容器。

    历史上 core.security 的 get_current_user 返回 dict，但大量路由层使用
    `current_user.id` 属性访问，会抛 `'dict' object has no attribute 'id'`。
    这里用 dict 子类统一两者，避免批量改 import 引入回归风险。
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

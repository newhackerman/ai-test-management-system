import logging
import os
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.database import get_async_session
from ..core.security import is_session_active
from ..models.permission import Permission, RolePermission, UserPermission
from ..models.role import Role
from ..models.user import User, UserRole, UserStatus
from ..schemas.auth import LoginRequest, LoginResponse, RegisterRequest
from ..schemas.user import UserCreate, UserResponse
from ..services.auth import AuthService
from ..services.user import UserService
from ..utils.auth_rate_limit import (
    check_forgot_password_rate_limit,
    check_login_rate_limit,
    check_register_rate_limit,
    check_reset_password_rate_limit,
    increment_reset_password_failure,
    record_login_failure,
)
from ..utils.error_responses import (
    bad_request_error,
    internal_server_error,
    locked_error,
    mfa_required_error,
    unauthorized_error,
)
from ..utils.auth_cookies import (
    clear_refresh_cookie,
    get_refresh_cookie,
    has_csrf_header,
    set_refresh_cookie,
)
from ..utils.avatar_image import AvatarImageError, validate_and_reencode_avatar
from ..utils.ip import IPUtils
from ..utils.jwt import jwt_service

logger = logging.getLogger(__name__)
router = APIRouter()
security = HTTPBearer(auto_error=False)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
AVATAR_DIR = PROJECT_ROOT / "static" / "avatars"
MAX_AVATAR_SIZE = 5 * 1024 * 1024
ALLOWED_AVATAR_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def _build_allowed_frontend_origins() -> set:
    """
    构建允许作为重置链接前端的来源白名单（scheme://host[:port]）。

    来源优先级：
      1) FRONTEND_URL / FRONTEND_BASE_URL 环境变量
      2) settings.BACKEND_CORS_ORIGINS（CORS 已允许的来源）
      3) settings.FRONTEND_URL / settings.BASE_URL
      4) 开发兜底 http://127.0.0.1:5173
    """
    from ..core.config import get_settings

    settings = get_settings()
    allowed = set()

    def _add(raw):
        if not raw:
            return
        if isinstance(raw, (list, tuple)):
            for item in raw:
                _add(item)
            return
        try:
            parsed = urlparse(str(raw))
            if parsed.scheme in ("http", "https") and parsed.netloc:
                allowed.add(f"{parsed.scheme}://{parsed.netloc}")
        except Exception:
            pass

    _add(os.getenv("FRONTEND_URL"))
    _add(os.getenv("FRONTEND_BASE_URL"))
    _add(getattr(settings, "BACKEND_CORS_ORIGINS", None))
    _add(getattr(settings, "FRONTEND_URL", None))
    _add(getattr(settings, "BASE_URL", None))
    # 开发兜底，确保本地始终可用
    allowed.add("http://127.0.0.1:5173")
    allowed.add("http://localhost:5173")
    allowed.add("http://127.0.0.1:5174")
    allowed.add("http://localhost:5174")
    allowed.add("http://127.0.0.1:5175")
    allowed.add("http://localhost:5175")
    return allowed


def _get_frontend_base_url(request: Request) -> str:
    """
    生成前端重置密码链接的 base_url。

    安全：仅当请求头 origin/referer 命中预配置的白名单时才采用，
    否则一律回退到配置默认值。这样可以防止攻击者通过伪造
    Origin: https://evil.com 头，把指向钓鱼站点的重置链接投递到受害者邮箱，
    进而窃取重置令牌。

    匹配严格基于 scheme://host[:port]，避免 evil.com.attacker.com 这类绕过。
    """
    allowed = _build_allowed_frontend_origins()

    for header_name in ("origin", "referer"):
        header_value = request.headers.get(header_name)
        if not header_value:
            continue
        try:
            parsed = urlparse(header_value)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin in allowed:
                return origin.rstrip("/")
        except Exception:
            continue

    return (
        os.getenv("FRONTEND_URL")
        or os.getenv("FRONTEND_BASE_URL")
        or "http://127.0.0.1:5173"
    ).rstrip("/")


async def get_auth_service(
    session: AsyncSession = Depends(get_async_session),
) -> AuthService:
    """获取认证服务实例"""
    return AuthService(session)


async def get_user_service(
    session: AsyncSession = Depends(get_async_session),
) -> UserService:
    """获取用户服务实例"""
    return UserService(session)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    session: AsyncSession = Depends(get_async_session),
) -> Optional[User]:
    """获取当前用户"""
    if not credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="需要认证")

    token = credentials.credentials
    payload = jwt_service.verify_token(token)

    if not payload or payload.get("type") != "access":
        raise unauthorized_error("无效的访问令牌")

    user_id = payload.get("sub")
    if not user_id:
        raise unauthorized_error("无效的用户ID")

    # 查找用户
    user_service = UserService(session)
    user = await user_service.get_user_by_id(int(user_id))

    if not user:
        raise unauthorized_error("用户不存在")

    # 账号状态：禁用/删除/锁定后旧令牌立即失效，不能只靠令牌过期时间。
    if user.status != UserStatus.ACTIVE:
        raise unauthorized_error("用户账户不可用")

    # 会话状态：登出后旧令牌立即失效（令牌须携带会话 sid）。
    if not await is_session_active(session, user, payload.get("sid")):
        raise unauthorized_error("会话已失效，请重新登录")

    return user


@router.post("/login", response_model=LoginResponse)
async def login(
    request: LoginRequest,
    http_request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
):
    """用户登录"""
    # B-10：IP+账号双维度失败限流预检（超限 429，成功不计数）
    await check_login_rate_limit(http_request, request.username)
    client_ip = IPUtils.get_client_ip(http_request)
    user_agent = http_request.headers.get("user-agent", "")

    try:
        result = await auth_service.login(
            username=request.username,
            password=request.password,
            client_ip=client_ip,
            user_agent=user_agent,
            remember_me=request.remember_me,
            mfa_code=request.mfa_code,
        )

        if not result["success"]:
            if result.get("error_code") != "MFA_REQUIRED":
                await record_login_failure(http_request, request.username)
            # 账户被锁定返回 423（RFC 4918），与 401 凭据错误区分开；
            # 其余失败（用户不存在/密码错误/其他非 ACTIVE 状态）仍返回 401。
            if result.get("error_code") == "ACCOUNT_LOCKED":
                raise locked_error(result["message"], "登录验证失败")
            # MFA 账号密码正确但未提交二次验证码：返回带 MFA_REQUIRED
            # 错误码的 401，客户端据此提示输入验证码，而不是当作密码错误。
            if result.get("error_code") == "MFA_REQUIRED":
                raise mfa_required_error(result["message"], "登录验证失败")
            raise unauthorized_error(result["message"], "登录验证失败")

        # F-01: refresh token goes into an HttpOnly cookie scoped to
        # /api/v1/auth.  Browser clients identify themselves with the
        # CSRF custom header and never see the refresh token in JS;
        # script/API clients (no header) keep receiving it in the
        # body for Bearer-style refresh, as before.
        set_refresh_cookie(response, result["refresh_token"], http_request)
        browser_client = has_csrf_header(http_request)
        return LoginResponse(
            access_token=result["access_token"],
            refresh_token=None if browser_client else result["refresh_token"],
            token_type="bearer",
            expires_in=3600,  # 1小时
            user=result["user"],
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"登录失败: {e}")
        raise internal_server_error("登录失败", str(e))


@router.post("/refresh")
async def refresh_token(
    http_request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
):
    """刷新令牌。

    两条链路：脚本/API 客户端在 body 传 refresh_token（原有行为）；
    浏览器不传 body，凭 HttpOnly cookie 刷新，此时必须带 CSRF
    自定义头 X-Requested-With: XMLHttpRequest（跨站简单请求无法
    设置自定义头，配合 SameSite 防伪造刷新）。刷新成功后重发
    cookie 续期其 Max-Age；刷新失败清 cookie，避免浏览器反复
    用失效 cookie 静默续期。
    """
    try:
        body = await http_request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    refresh_token = body.get("refresh_token")
    from_cookie = False
    if not refresh_token:
        refresh_token = get_refresh_cookie(http_request)
        from_cookie = bool(refresh_token)
        if from_cookie and not has_csrf_header(http_request):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="缺少 CSRF 校验头",
            )
    if not refresh_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="缺少刷新令牌"
        )

    try:
        result = await auth_service.refresh_token(refresh_token)

        if not result["success"]:
            if from_cookie:
                # Return (not raise) so the cookie-clearing header is
                # actually sent; HTTPException responses drop headers
                # set on the injected Response.
                failure = JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": result["message"]},
                )
                clear_refresh_cookie(failure, http_request)
                return failure
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail=result["message"]
            )

        if from_cookie:
            # 续期 cookie 的 Max-Age（令牌本身不轮换，与原刷新语义一致）
            set_refresh_cookie(response, refresh_token, http_request)
        return {
            "access_token": result["access_token"],
            "token_type": "bearer",
            "expires_in": 3600,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"令牌刷新失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="令牌刷新失败"
        )


@router.post("/logout")
async def logout(
    http_request: Request,
    response: Response,
    auth_service: AuthService = Depends(get_auth_service),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    all_devices: bool = False,
):
    """用户登出。

    默认只撤销本次登录的会话（从令牌取 sid）；all_devices=true 时
    撤销该账号全部会话。两种凭据都可登出：Bearer access token
    （脚本/API 与正常浏览器链路），或 HttpOnly refresh cookie +
    CSRF 自定义头（access 已过期时浏览器仍能真正撤销会话并清
    cookie，否则失效 access 会让登出 401、cookie 残留并在下次
    打开页面时静默续期“复活”登录）。只撤销凭据自身指向的会话，
    无凭据 401，cookie 无 CSRF 头 403 且不撤销不清 cookie。
    无论撤销结果如何，成功路径都清 refresh cookie。
    """
    user_id = None
    session_id = None

    if credentials:
        payload = jwt_service.verify_token(credentials.credentials)
        if payload and payload.get("type") == "access" and payload.get("sub"):
            user_id = int(payload["sub"])
            session_id = payload.get("sid")

    if user_id is None:
        cookie_token = get_refresh_cookie(http_request)
        if cookie_token:
            if not has_csrf_header(http_request):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="缺少 CSRF 校验头",
                )
            payload = jwt_service.verify_token(cookie_token)
            if payload and payload.get("type") == "refresh" and payload.get("sub"):
                user_id = int(payload["sub"])
                session_id = payload.get("sid")

    if user_id is None:
        # 无有效凭据：仍清掉浏览器可能残留的失效 cookie 后再 401。
        # 直接返回 JSONResponse，抛 HTTPException 会丢弃清 cookie 头。
        failure = JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": "未登录用户"},
        )
        clear_refresh_cookie(failure, http_request)
        return failure

    try:
        await auth_service.logout(
            user_id, session_id=session_id, all_devices=all_devices
        )
    except Exception as e:
        logger.error(f"登出失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="登出失败"
        )

    clear_refresh_cookie(response, http_request)
    return {"message": "登出成功"}


async def _get_user_roles_permissions(db: AsyncSession, user_id: int):
    """查用户真实的角色与权限。

    角色来自 user_roles；权限是角色权限（role_permissions）与用户直接
    授权（user_permissions）的并集，只取已激活的权限，按 code 去重排序。
    """
    role_rows = await db.execute(
        select(Role.code, Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id, Role.is_active == True)  # noqa: E712
        .order_by(Role.code)
    )
    roles = [{"code": code, "name": name} for code, name in role_rows.all()]

    perm_rows = await db.execute(
        select(Permission.code, Permission.name, Permission.module, Permission.action)
        .join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user_id, Permission.is_active == True)  # noqa: E712
    )
    direct_rows = await db.execute(
        select(Permission.code, Permission.name, Permission.module, Permission.action)
        .join(UserPermission, UserPermission.permission_id == Permission.id)
        .where(
            UserPermission.user_id == user_id, Permission.is_active == True
        )  # noqa: E712
    )
    by_code = {}
    for code, name, module, action in list(perm_rows.all()) + list(direct_rows.all()):
        by_code[code] = {"code": code, "name": name, "module": module, "action": action}
    permissions = [by_code[code] for code in sorted(by_code)]
    return roles, permissions


@router.get("/me")
async def get_current_user_info(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_session),
):
    """获取当前用户信息"""
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录用户"
        )

    roles, permissions = await _get_user_roles_permissions(db, current_user.id)

    return {
        "user_info": {
            "user_id": str(current_user.id),
            "username": current_user.username,
            "email": current_user.email,
            "nickname": current_user.nickname,
            "avatar": current_user.avatar,
            "phone": current_user.phone,
            "bio": current_user.bio,
            "gender": current_user.gender.value if current_user.gender else None,
            "birthday": current_user.birthday,
            "location": current_user.location,
            "website": current_user.website,
            "language": current_user.language,
            "timezone": current_user.timezone,
            "theme": current_user.theme,
            "email_notifications": current_user.email_notifications,
            "sms_notifications": current_user.sms_notifications,
            "push_notifications": current_user.push_notifications,
            "mfa_enabled": current_user.mfa_enabled,
            "last_login_at": current_user.last_login_at,
            "last_login_ip": current_user.last_login_ip,
            "password_updated_at": current_user.password_updated_at,
            "failed_login_attempts": current_user.failed_login_attempts,
            "is_active": current_user.is_active,
            "is_superuser": current_user.is_superuser,
            "created_at": current_user.created_at,
            "updated_at": current_user.updated_at,
        },
        "permissions": permissions,
        "roles": roles,
    }


@router.get("/profile")
async def get_user_profile(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_session),
):
    """获取用户档案信息（与/me相同，为前端兼容性）"""
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录用户"
        )

    roles, permissions = await _get_user_roles_permissions(db, current_user.id)

    return {
        "user_info": {
            "user_id": str(current_user.id),
            "username": current_user.username,
            "email": current_user.email,
            "nickname": current_user.nickname,
            "avatar": current_user.avatar,
            "phone": current_user.phone,
            "bio": current_user.bio,
            "gender": current_user.gender.value if current_user.gender else None,
            "birthday": current_user.birthday,
            "location": current_user.location,
            "website": current_user.website,
            "language": current_user.language,
            "timezone": current_user.timezone,
            "theme": current_user.theme,
            "email_notifications": current_user.email_notifications,
            "sms_notifications": current_user.sms_notifications,
            "push_notifications": current_user.push_notifications,
            "mfa_enabled": current_user.mfa_enabled,
            "last_login_at": current_user.last_login_at,
            "last_login_ip": current_user.last_login_ip,
            "password_updated_at": current_user.password_updated_at,
            "failed_login_attempts": current_user.failed_login_attempts,
            "is_active": current_user.is_active,
            "is_superuser": current_user.is_superuser,
            "created_at": current_user.created_at,
            "updated_at": current_user.updated_at,
        },
        "permissions": permissions,
        "roles": roles,
    }


@router.put("/profile")
async def update_user_profile(
    request: dict,
    current_user: User = Depends(get_current_user),
    user_service: UserService = Depends(get_user_service),
    db: AsyncSession = Depends(get_async_session),
):
    """Update current user's profile and preferences."""
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录用户"
        )

    allowed_fields = {
        "email",
        "nickname",
        "avatar",
        "phone",
        "bio",
        "gender",
        "birthday",
        "location",
        "website",
        "language",
        "timezone",
        "theme",
        "email_notifications",
        "sms_notifications",
        "push_notifications",
    }
    update_data = {
        field: request[field] for field in allowed_fields if field in request
    }

    if "real_name" in request and "nickname" not in update_data:
        update_data["nickname"] = request["real_name"]

    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="没有可更新的字段"
        )

    try:
        updated_user = await user_service.update_user(current_user.id, update_data)
        return await get_user_profile(updated_user, db)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.error(f"更新个人资料失败: {e}")
        raise internal_server_error("更新个人资料失败", str(e))


@router.post("/profile/avatar")
async def upload_profile_avatar(
    http_request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    user_service: UserService = Depends(get_user_service),
    db: AsyncSession = Depends(get_async_session),
):
    """Upload the current user's avatar and persist the resulting URL.

    B-09：不只信 Content-Type——魔数嗅探 + PIL 完整解码 + 统一重编码
    为 PNG 后才落盘；内容不合法返回 400 且不改用户头像（不留坏 URL）。
    文件名仍由服务端生成，路径穿越不成立。
    """
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录用户"
        )

    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_AVATAR_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="只能上传 JPG、PNG、WEBP 或 GIF 图片",
        )

    content = await file.read(MAX_AVATAR_SIZE + 1)
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="头像文件不能为空"
        )
    if len(content) > MAX_AVATAR_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="头像文件不能超过 5MB"
        )

    try:
        png_bytes = validate_and_reencode_avatar(content, content_type)
    except AvatarImageError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="头像文件内容不是有效的图片",
        )

    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"user_{current_user.id}_{uuid.uuid4().hex}.png"
    file_path = AVATAR_DIR / filename
    old_avatar = current_user.avatar or ""
    avatar_url = (
        f"{str(http_request.base_url).rstrip('/')}/static/avatars/{filename}"
    )

    try:
        file_path.write_bytes(png_bytes)
        updated_user = await user_service.update_user(
            current_user.id, {"avatar": avatar_url}
        )
        # 此前 get_user_profile(updated_user) 漏传 db，Depends 对象被当
        # session 用必抛错：文件被删但头像 URL 已落库，留坏 URL 且 500
        # 泄露内部错误。显式传 db 修复该注入 bug。
        response = await get_user_profile(updated_user, db)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"头像上传失败: {e}")
        if file_path.exists():
            file_path.unlink()
        # 回滚头像 URL，避免指向已删除文件
        try:
            await user_service.update_user(
                current_user.id, {"avatar": old_avatar or None}
            )
        except Exception:
            logger.exception("头像 URL 回滚失败 user_id=%s", current_user.id)
        raise internal_server_error("头像上传失败")

    # 成功后才删旧头像文件
    if "/static/avatars/" in old_avatar:
        old_path = AVATAR_DIR / os.path.basename(
            old_avatar.rsplit("/static/avatars/", 1)[-1]
        )
        if old_path.exists() and old_path != file_path:
            old_path.unlink()

    response["success"] = True
    response["avatar_url"] = avatar_url
    return response


@router.post("/register")
async def register(
    request: RegisterRequest,
    http_request: Request,
    auth_service: AuthService = Depends(get_auth_service),
):
    """用户注册"""
    # B-10：IP+邮箱双维度注册限流（超限 429）
    await check_register_rate_limit(http_request, request.email)
    client_ip = IPUtils.get_client_ip(http_request)

    try:
        result = await auth_service.register(
            username=request.username,
            email=request.email,
            password=request.password,
            full_name=request.full_name,
            client_ip=client_ip,
            phone=request.phone,
        )

        if not result["success"]:
            raise bad_request_error(result["message"], "用户注册失败")

        return {"message": result["message"], "user_id": result["user_id"]}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"注册失败: {e}")
        raise internal_server_error("注册失败", str(e))


@router.post("/forgot-password")
async def forgot_password(
    request: dict,
    http_request: Request,
    auth_service: AuthService = Depends(get_auth_service),
):
    """忘记密码"""
    email = request.get("email")
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="缺少邮箱参数"
        )

    # 速率限制：防邮件轰炸与用户枚举侧信道（超限抛 429）
    await check_forgot_password_rate_limit(http_request, email)

    client_ip = IPUtils.get_client_ip(http_request)
    user_agent = http_request.headers.get("user-agent", "")

    try:
        result = await auth_service.forgot_password(
            email,
            _get_frontend_base_url(http_request),
            ip_address=client_ip,
            user_agent=user_agent,
        )

        if not result["success"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=result["message"]
            )

        return {"message": result["message"]}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"忘记密码失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="忘记密码处理失败"
        )


@router.post("/reset-password")
async def reset_password(
    request: dict,
    http_request: Request,
    auth_service: AuthService = Depends(get_auth_service),
):
    """重置密码"""
    token = request.get("token")
    new_password = request.get("new_password")

    if not token or not new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="缺少必需参数"
        )

    # 速率限制：防对 token 接口暴力/扫描（超限抛 429）
    await check_reset_password_rate_limit(http_request)

    client_ip = IPUtils.get_client_ip(http_request)
    user_agent = http_request.headers.get("user-agent", "")

    try:
        result = await auth_service.reset_password(
            token,
            new_password,
            ip_address=client_ip,
            user_agent=user_agent,
        )

        if not result["success"]:
            # 计入失败窗口（防枚举/试 token）
            await increment_reset_password_failure(http_request)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=result["message"]
            )

        return {"message": result["message"]}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"重置密码失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="重置密码失败"
        )


@router.post("/change-password")
async def change_password(
    request: dict,
    current_user: User = Depends(get_current_user),
    auth_service: AuthService = Depends(get_auth_service),
):
    """修改密码"""
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录用户"
        )

    current_password = request.get("current_password")
    new_password = request.get("new_password")

    if not current_password or not new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="缺少必需参数"
        )

    try:
        result = await auth_service.change_password(
            current_user.id, current_password, new_password
        )

        if not result["success"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=result["message"]
            )

        return {"message": result["message"]}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"修改密码失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="修改密码失败"
        )


@router.post("/verify-email")
async def verify_email(
    request: dict, auth_service: AuthService = Depends(get_auth_service)
):
    """验证邮箱"""
    token = request.get("token")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="缺少验证令牌"
        )

    try:
        result = await auth_service.verify_email(token)

        if not result["success"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=result["message"]
            )

        return {"message": result["message"]}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"邮箱验证失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="邮箱验证失败"
        )


@router.get("/captcha")
async def get_captcha(auth_service: AuthService = Depends(get_auth_service)):
    """获取验证码"""
    try:
        result = await auth_service.generate_captcha()
        return {"key": result["key"], "image": result["image"]}
    except Exception as e:
        logger.error(f"获取验证码失败: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="获取验证码失败"
        )

"""
统一错误响应处理器
"""

from typing import Any, Dict, Optional

from fastapi import HTTPException


class APIError(HTTPException):
    """统一API错误类"""

    def __init__(
        self,
        status_code: int,
        message: str,
        detail: Optional[str] = None,
        error_code: Optional[str] = None,
    ):
        self.status_code = status_code
        self.message = message
        self.detail = detail
        self.error_code = error_code

        # 构造标准错误响应格式 - 兼容前端期望
        if detail:
            # 如果有详细信息，使用简单格式以兼容前端
            content = {"message": message, "detail": detail, "code": status_code}
        else:
            # 否则使用完整格式
            content = {"code": status_code, "message": message}

        if error_code:
            content["error_code"] = error_code

        super().__init__(status_code=status_code, detail=content)


# 常用错误响应
def unauthorized_error(
    message: str = "未授权访问", detail: Optional[str] = None
) -> APIError:
    """401 未授权错误"""
    return APIError(
        status_code=401, message=message, detail=detail, error_code="UNAUTHORIZED"
    )


def mfa_required_error(
    message: str = "需要二次验证", detail: Optional[str] = None
) -> APIError:
    """401 需要 MFA 二次验证：密码正确，但账号启用了 MFA，须提交二次验证码
    （6 位 TOTP 或 8 位备用代码）才能取得完整令牌。客户端据 error_code
    字段分支提示用户输入验证码，而不是当作密码错误。"""
    return APIError(
        status_code=401, message=message, detail=detail, error_code="MFA_REQUIRED"
    )


def locked_error(
    message: str = "用户账户不可用", detail: Optional[str] = None
) -> APIError:
    """423 账户锁定错误（RFC 4918）：凭据正确但账户因多次失败登录被锁定，
    与 401（凭据错误）区分开，客户端可据此提示“稍后再试”而非“密码错误”。"""
    return APIError(
        status_code=423, message=message, detail=detail, error_code="ACCOUNT_LOCKED"
    )


def forbidden_error(
    message: str = "权限不足", detail: Optional[str] = None
) -> APIError:
    """403 禁止访问错误"""
    return APIError(
        status_code=403, message=message, detail=detail, error_code="FORBIDDEN"
    )


def not_found_error(
    message: str = "资源不存在", detail: Optional[str] = None
) -> APIError:
    """404 资源不存在错误"""
    return APIError(
        status_code=404, message=message, detail=detail, error_code="NOT_FOUND"
    )


def validation_error(
    message: str = "请求参数验证失败", detail: Optional[str] = None
) -> APIError:
    """422 验证错误"""
    return APIError(
        status_code=422, message=message, detail=detail, error_code="VALIDATION_ERROR"
    )


def internal_server_error(
    message: str = "服务器内部错误", detail: Optional[str] = None
) -> APIError:
    """500 服务器内部错误"""
    return APIError(
        status_code=500,
        message=message,
        detail=detail,
        error_code="INTERNAL_SERVER_ERROR",
    )


def bad_request_error(
    message: str = "请求参数错误", detail: Optional[str] = None
) -> APIError:
    """400 请求错误"""
    return APIError(
        status_code=400, message=message, detail=detail, error_code="BAD_REQUEST"
    )


def conflict_error(message: str = "资源冲突", detail: Optional[str] = None) -> APIError:
    """409 冲突错误"""
    return APIError(
        status_code=409, message=message, detail=detail, error_code="CONFLICT"
    )

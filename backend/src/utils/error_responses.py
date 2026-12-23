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


# ── 错误信息脱敏（B-11）──────────────────────────────────────────
# 全仓 detail=str(e) 约 610 处逐处改不现实且易误伤前端依赖的 4xx
# 业务文案；改为在全局异常处理器统一收敛：
# - 5xx：detail 一律脱敏（内部异常文本只进服务端日志），APIError 的
#   通用 message/error_code 保留，前端 >=500 本就只显示通用文案；
# - 422：校验错误不回显敏感字段 input（注册 password 明文曾被回显），
#   非敏感字段保留 input 便于前端定位，结构（loc/msg/type）不变；
# - 4xx 业务错误：原样透传，不破坏前端文案依赖。
# 残留：4xx 的 detail=str(e) 仍可能带内部信息，后续逐模块审计时
# 应改为固定业务文案 + 日志留痕（见批次5汇报残留计数）。

SENSITIVE_FIELDS = {
    "password",
    "new_password",
    "old_password",
    "current_password",
    "confirm_password",
    "token",
    "access_token",
    "refresh_token",
    "secret",
    "api_key",
    "apikey",
    "authorization",
    "mfa_code",
    "otp",
    "captcha",
}


def _redact_sensitive(value):
    if isinstance(value, dict):
        return {
            k: ("***" if str(k).lower() in SENSITIVE_FIELDS else _redact_sensitive(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive(v) for v in value]
    return value


def sanitize_validation_errors(errors):
    """422 errors 脱敏：敏感字段不回显 input，嵌套 dict 递归打码。"""
    cleaned = []
    for err in errors or []:
        if not isinstance(err, dict):
            cleaned.append(err)
            continue
        item = dict(err)
        loc = [str(part).lower() for part in item.get("loc", ())]
        if any(part in SENSITIVE_FIELDS for part in loc):
            item.pop("input", None)
        elif "input" in item:
            item["input"] = _redact_sensitive(item["input"])
        # ctx 可能含异常对象/原始值，统一剔除（前端只用 loc/msg/type）
        item.pop("ctx", None)
        cleaned.append(item)
    return cleaned


def sanitize_server_error_detail(detail, status_code: int):
    """5xx detail 脱敏；保留 APIError 的通用 message/code/error_code。

    503 且明确是配置缺失（如未配置 API Key）时回固定业务文案，
    不透传原始异常字符串。
    """
    if (
        status_code == 503
        and isinstance(detail, str)
        and ("未配置" in detail or "API Key" in detail or "API key" in detail)
    ):
        return "AI 服务未配置 API Key，请联系管理员"
    if isinstance(detail, dict):
        cleaned = {
            k: detail[k] for k in ("message", "code", "error_code") if k in detail
        }
        cleaned.setdefault("message", "服务器内部错误")
        cleaned.setdefault("code", status_code)
        return cleaned
    return "服务器内部错误"

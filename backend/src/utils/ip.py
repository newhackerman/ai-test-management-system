"""
IP地址工具类
"""

import ipaddress
import os
from typing import Optional

from fastapi import Request


def _trusted_proxy(peer: str) -> bool:
    """直连对端是否为可信反向代理（B-10）。

    仅两种情况采信 X-Forwarded-For：
    - TRUST_PROXY_HEADERS=true（部署方确认前面只有可信代理、且代理
      会覆写该头时显式开启）；
    - TRUSTED_PROXIES（逗号分隔 IP/CIDR）包含直连对端 IP。
    默认两者皆关：任何客户端都能伪造 XFF，无条件采信会让 IP 限流
    与登录审计 IP 形同虚设。
    环境变量优先于 settings，便于测试/运维即时调整。
    """
    trust_all = os.getenv("TRUST_PROXY_HEADERS")
    trusted = os.getenv("TRUSTED_PROXIES")
    if trust_all is None or trusted is None:
        try:
            from ..core.config import get_settings

            settings = get_settings()
            if trust_all is None:
                trust_all = str(getattr(settings, "TRUST_PROXY_HEADERS", False))
            if trusted is None:
                trusted = str(getattr(settings, "TRUSTED_PROXIES", "") or "")
        except Exception:
            trust_all = trust_all or ""
            trusted = trusted or ""
    if str(trust_all).strip().lower() in ("1", "true", "yes"):
        return True
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for entry in str(trusted or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            if peer_ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


class IPUtils:
    """IP地址工具类"""

    @staticmethod
    def get_client_ip(request: Request) -> str:
        """
        获取客户端IP地址

        Args:
            request: FastAPI请求对象

        Returns:
            客户端IP地址
        """
        peer = request.client.host if request.client else "127.0.0.1"
        # B-10：X-Forwarded-For 只在直连对端是可信代理时采信，
        # 否则攻击者换个伪造头就能绕过 IP 限流、污染审计 IP。
        if _trusted_proxy(peer):
            x_forwarded_for = request.headers.get("x-forwarded-for")
            if x_forwarded_for:
                candidate = x_forwarded_for.split(",")[0].strip()
                try:
                    ipaddress.ip_address(candidate)
                    return candidate
                except ValueError:
                    pass
        return peer

    @staticmethod
    def is_private_ip(ip: str) -> bool:
        """
        判断是否为私有IP地址

        Args:
            ip: IP地址

        Returns:
            是否为私有IP
        """
        try:
            import ipaddress

            ip_obj = ipaddress.ip_address(ip)
            return ip_obj.is_private
        except ValueError:
            return False

    @staticmethod
    def is_local_ip(ip: str) -> bool:
        """
        判断是否为本地IP地址

        Args:
            ip: IP地址

        Returns:
            是否为本地IP
        """
        return ip in ("127.0.0.1", "::1", "localhost")

    @staticmethod
    def get_ip_location(ip: str) -> Optional[dict]:
        """
        获取IP地址地理位置信息

        Args:
            ip: IP地址

        Returns:
            地理位置信息字典
        """
        # 这里可以集成第三方IP地理位置服务
        # 例如：ip-api.com, ipinfo.io, maxmind geoip2等
        # 为了简化，这里返回空字典
        return {}

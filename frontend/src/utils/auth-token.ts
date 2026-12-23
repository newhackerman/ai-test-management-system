/**
 * 认证token工具函数（F-01：access token 仅存内存，refresh 为
 * HttpOnly cookie，JS 不可读）
 */
import { clearAccessToken, getAccessToken } from '@/lib/auth-token-store'

/**
 * 获取当前用户的认证token
 * @returns token字符串或null
 */
export const getAuthToken = (): string | null => getAccessToken()

/**
 * 获取认证请求头
 * @returns 包含Authorization头的对象
 */
export const getAuthHeaders = (): HeadersInit => {
  const token = getAuthToken()
  const headers: HeadersInit = {
    'Content-Type': 'application/json'
  }

  if (token) {
    headers['Authorization'] = `Bearer ${token}`
  }

  return headers
}

/**
 * 检查是否有有效的认证token
 * @returns boolean
 */
export const hasValidToken = (): boolean => {
  const token = getAuthToken()
  return !!token && token.length > 0
}

/**
 * 清除认证数据
 */
export const clearAuthData = (): void => {
  clearAccessToken()
  localStorage.removeItem('auth-storage')
}
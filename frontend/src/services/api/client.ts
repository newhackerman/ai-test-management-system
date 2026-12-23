// @ts-nocheck
import axios, { AxiosError, AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { message } from 'antd'

import {
  CSRF_HEADERS,
  clearAccessToken,
  clearLegacyPersistedTokens,
  getAccessToken,
  refreshAccessToken,
} from '@/lib/auth-token-store'

const normalizeEndpoint = (url?: string) => {
  if (!url || /^https?:\/\//i.test(url)) return url
  const endpoint = url.startsWith('/') ? url : `/${url}`
  return endpoint.startsWith('/api/') ? endpoint : `/api/v1${endpoint}`
}

// F-01: access token from memory only; refresh via HttpOnly cookie.
export const getAuthToken = () => getAccessToken()

const getErrorMessage = (data: any, fallback = '请求失败。') => {
  const detail = data?.message ?? data?.detail ?? data?.error ?? fallback
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map((item) => (typeof item === 'string' ? item : item?.msg || JSON.stringify(item))).join('; ')
  }
  if (detail && typeof detail === 'object') return detail.msg || JSON.stringify(detail)
  return String(detail)
}

const clearAuthAndRedirect = () => {
  clearAccessToken()
  clearLegacyPersistedTokens()
  localStorage.removeItem('auth-storage')
  localStorage.removeItem('auth-user')
  sessionStorage.clear()

  if (window.location.pathname !== '/login') {
    window.location.href = '/login'
  }
}

export const apiClient = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000',
  timeout: 30000,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
    ...CSRF_HEADERS,
  },
})

apiClient.interceptors.request.use(
  (config: InternalAxiosRequestConfig) => {
    config.url = normalizeEndpoint(config.url)
    const token = getAuthToken()

    if (token) {
      config.headers = config.headers || {}
      config.headers.Authorization = `Bearer ${token}`
    }

    return config
  },
  (error: AxiosError) => Promise.reject(error),
)

apiClient.interceptors.response.use(
  (response: AxiosResponse) => response,
  async (error: AxiosError) => {
    if (error.response) {
      const { status, data } = error.response

      if (status === 401) {
        // F-01: one silent cookie-refresh retry (not for auth endpoints).
        const config = error.config as any
        const url = String(config?.url || '')
        if (config && !config.__authRetried && !url.includes('/auth/')) {
          config.__authRetried = true
          const renewed = await refreshAccessToken()
          if (renewed) {
            config.headers = config.headers || {}
            config.headers.Authorization = `Bearer ${renewed}`
            return apiClient(config)
          }
        }
        message.error('登录已过期，请重新登录。')
        clearAuthAndRedirect()
      } else if (status === 403) {
        message.error('没有权限访问该资源。')
      } else if (status === 404 && !(error.config as any)?.silent404) {
        message.error('请求的资源不存在。')
      } else if (status >= 500) {
        message.error(getErrorMessage(data, '服务器内部错误。'))
      } else {
        message.error(getErrorMessage(data))
      }
    } else if (error.request) {
      message.error('网络错误，请检查连接或后端服务。')
    } else {
      message.error('请求配置错误。')
    }

    return Promise.reject(error)
  },
)

export default apiClient

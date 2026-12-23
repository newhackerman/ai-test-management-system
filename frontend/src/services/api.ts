import axios, { AxiosError, AxiosRequestConfig, AxiosResponse } from 'axios'
import { message } from 'antd'

import {
  CSRF_HEADERS,
  clearAccessToken,
  clearLegacyPersistedTokens,
  getAccessToken,
  refreshAccessToken,
} from '@/lib/auth-token-store'

const API_PREFIX = '/api/v1'

const normalizeBaseURL = (url?: string) => {
  // F-02: no baked localhost fallback; empty = same-origin relative
  // (vite dev proxy / nginx reverse proxy), or VITE_API_BASE_URL.
  const baseURL = url || import.meta.env.VITE_API_BASE_URL || ''
  return baseURL.replace(/\/api\/v1\/?$/, '').replace(/\/$/, '')
}

const normalizeEndpoint = (url?: string) => {
  if (!url || /^https?:\/\//i.test(url)) return url
  const endpoint = url.startsWith('/') ? url : `/${url}`
  return endpoint.startsWith('/api/') ? endpoint : `${API_PREFIX}${endpoint}`
}

// F-01: access token from memory only; refresh via HttpOnly cookie.
const getPersistedAuthToken = () => getAccessToken()

const clearAuth = () => {
  clearAccessToken()
  clearLegacyPersistedTokens()
  localStorage.removeItem('auth-user')
  localStorage.removeItem('auth-storage')
  sessionStorage.clear()
  window.dispatchEvent(new Event('auth:logout'))
}

const getErrorMessage = (data: any, fallback = '请求失败') => {
  const detail = data?.message ?? data?.detail ?? data?.error ?? fallback

  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item) => (typeof item === 'string' ? item : item?.msg || item?.message || JSON.stringify(item)))
      .join('; ')
  }
  if (detail && typeof detail === 'object') return detail.msg || detail.message || JSON.stringify(detail)
  return String(detail)
}

const api = axios.create({
  baseURL: normalizeBaseURL(import.meta.env.VITE_API_BASE_URL),
  timeout: 30000,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
    ...CSRF_HEADERS,
  },
})

api.interceptors.request.use(
  (config) => {
    config.url = normalizeEndpoint(config.url)
    const token = getPersistedAuthToken()

    if (config.data instanceof FormData) {
      delete (config.headers as any)['Content-Type']
      delete (config.headers as any)['content-type']
    }

    if (token) {
      (config.headers as any).Authorization = `Bearer ${token}`
    }

    return config
  },
  (error: AxiosError) => Promise.reject(error),
)

api.interceptors.response.use(
  (response: AxiosResponse) => response.data,
  async (error: AxiosError<any>) => {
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
            return api(config)
          }
        }
        clearAuth()
        message.error('登录已过期，请重新登录')
        if (window.location.pathname !== '/login') window.location.href = '/login'
      } else if (status === 403) {
        message.error('没有权限访问该资源')
      } else if (status === 404) {
        message.error('请求的资源不存在')
      } else if (status >= 500) {
        message.error('服务器内部错误')
      } else {
        message.error(getErrorMessage(data))
      }
    } else if (error.request) {
      message.error('网络错误，请检查网络连接')
    } else {
      message.error('请求配置错误')
    }

    return Promise.reject(error)
  },
)

export { api }
export const apiClient = api
export type { AxiosRequestConfig, AxiosResponse }
export default api

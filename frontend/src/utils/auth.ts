import {
  clearAccessToken,
  getAccessToken,
  setAccessToken,
} from '@/lib/auth-token-store'

/**
 * F-01: access token lives in memory only; the refresh token is an
 * HttpOnly cookie that JS cannot read or write.  The refresh
 * accessors below are kept for call-site compatibility and are
 * intentionally inert.
 */
export const getToken = (): string | null => getAccessToken()

export const setToken = (token: string): void => {
  setAccessToken(token)
}

export const removeToken = (): void => {
  clearAccessToken()
}

export const getRefreshToken = (): string | null => null

export const setRefreshToken = (_token: string): void => {
  // No-op: refresh token is HttpOnly-cookie only (F-01).
}

export const hasToken = (): boolean => !!getToken()

export const clearAuth = (): void => {
  removeToken()
}

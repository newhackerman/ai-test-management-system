/**
 * In-memory access-token store (F-01).
 *
 * The access token is kept only in module memory — never in
 * localStorage/sessionStorage — so stored XSS cannot read a persisted
 * token.  The refresh token never reaches JS at all: the backend
 * sets it as an HttpOnly cookie scoped to /api/v1/auth, and silent
 * renewal (`refreshAccessToken`) exchanges that cookie for a fresh
 * access token.  Page reload therefore re-authenticates via the
 * cookie instead of a persisted token.
 *
 * Cookie-authenticated refresh/logout carry the custom
 * `X-Requested-With: XMLHttpRequest` header as the CSRF defence
 * (cross-site simple requests cannot set custom headers; the backend
 * rejects cookie auth without it).
 */

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000'
).replace(/\/$/, '')

export const CSRF_HEADERS: Record<string, string> = {
  'X-Requested-With': 'XMLHttpRequest',
}

let accessToken: string | null = null
let accessTokenExpiresAt = 0
let refreshPromise: Promise<string | null> | null = null

/** Legacy persisted-token keys removed on login/logout/cleanup. */
const LEGACY_TOKEN_KEYS = [
  'auth-access-token',
  'auth-refresh-token',
  'auth-token-expiry',
  'auth_token',
  'auth-token',
  'token',
  'refresh-token',
  'ai_test_access_token',
  'ai_test_refresh_token',
  'persist:auth',
  'persist:root',
]

export function clearLegacyPersistedTokens(): void {
  try {
    LEGACY_TOKEN_KEYS.forEach((key) => localStorage.removeItem(key))
  } catch {
    // Storage may be unavailable (privacy mode); memory state is what matters.
  }
}

export function setAccessToken(token: string | null, expiresInSeconds = 3600): void {
  accessToken = token || null
  accessTokenExpiresAt = token ? Date.now() + expiresInSeconds * 1000 : 0
  if (token) {
    clearLegacyPersistedTokens()
    if (typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent('auth:token-refreshed', { detail: { token } }),
      )
    }
  }
}

export function getAccessToken(): string | null {
  return accessToken
}

export function clearAccessToken(): void {
  accessToken = null
  accessTokenExpiresAt = 0
  clearLegacyPersistedTokens()
}

export function isAccessTokenExpired(): boolean {
  if (!accessToken) return true
  if (!accessTokenExpiresAt) return false
  return Date.now() >= accessTokenExpiresAt
}

export function isAccessTokenExpiringSoon(): boolean {
  if (!accessToken || !accessTokenExpiresAt) return false
  return Date.now() + 5 * 60 * 1000 >= accessTokenExpiresAt
}

/**
 * Exchange the HttpOnly refresh cookie for a new access token.
 * Concurrent callers share one in-flight request.  Returns the new
 * token, or null when there is no valid refresh cookie (logged out /
 * session revoked) — callers then fall back to the login page.
 */
export function refreshAccessToken(): Promise<string | null> {
  if (refreshPromise) return refreshPromise

  refreshPromise = (async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json', ...CSRF_HEADERS },
        body: JSON.stringify({}),
      })
      if (!response.ok) {
        clearAccessToken()
        return null
      }
      const data = await response.json().catch(() => ({}))
      const token = data.access_token || data.accessToken || data.token
      if (!token) {
        clearAccessToken()
        return null
      }
      setAccessToken(token, Number(data.expires_in || data.expiresIn || 3600))
      return token
    } catch {
      return null
    } finally {
      refreshPromise = null
    }
  })()

  return refreshPromise
}

/** POST /auth/logout with cookie + CSRF header (and Bearer if present). */
export async function requestLogout(): Promise<void> {
  const token = getAccessToken()
  try {
    await fetch(`${API_BASE_URL}/api/v1/auth/logout`, {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...CSRF_HEADERS,
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    })
  } catch {
    // Local logout proceeds even if the API is unreachable; the
    // session then lives until refresh expiry (pre-existing caveat).
  } finally {
    clearAccessToken()
  }
}

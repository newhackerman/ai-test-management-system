import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  clearAccessToken,
  getAccessToken,
  refreshAccessToken,
  setAccessToken,
} from './auth-token-store'

describe('auth-token-store (F-01)', () => {
  afterEach(() => {
    clearAccessToken()
    localStorage.clear()
    vi.restoreAllMocks()
  })

  it('keeps the access token in memory only, never localStorage', () => {
    localStorage.setItem('auth-access-token', 'legacy')
    localStorage.setItem('auth-refresh-token', 'legacy')
    setAccessToken('memory-token', 3600)
    expect(getAccessToken()).toBe('memory-token')
    // Legacy persisted keys are wiped; nothing token-like is written.
    expect(localStorage.getItem('auth-access-token')).toBeNull()
    expect(localStorage.getItem('auth-refresh-token')).toBeNull()
    expect(Object.values(localStorage)).not.toContain('memory-token')
  })

  it('refreshes via cookie with credentials and the CSRF header', async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => ({ access_token: 'renewed', expires_in: 3600 }),
    }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(refreshAccessToken()).resolves.toBe('renewed')
    expect(getAccessToken()).toBe('renewed')

    const [url, init] = fetchMock.mock.calls[0] as any[]
    expect(url).toContain('/api/v1/auth/refresh')
    expect(init.credentials).toBe('include')
    expect(init.headers['X-Requested-With']).toBe('XMLHttpRequest')
    // No refresh token is ever sent from JS.
    expect(init.body).toBe(JSON.stringify({}))
  })

  it('returns null and clears memory when the cookie is invalid', async () => {
    setAccessToken('stale', 3600)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 401, json: async () => ({}) })),
    )
    await expect(refreshAccessToken()).resolves.toBeNull()
    expect(getAccessToken()).toBeNull()
  })
})

// @ts-nocheck
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import {
  API_BASE_URL,
  clearAccessToken,
  clearLegacyPersistedTokens,
  getAccessToken,
  refreshAccessToken,
  requestLogout,
  setAccessToken,
} from '@/lib/auth-token-store'
import type { User, Role } from '@/types'

interface AuthState {
  user: User | null
  token: string | null
  refreshToken: string | null
  isAuthenticated: boolean
  isLoading: boolean
  permissions: string[]
  roles: Role[]
}

interface AuthActions {
  login: (user: User, token: string, refreshToken?: string) => void
  logout: () => Promise<void>
  updateUser: (user: User) => void
  setPermissions: (permissions: string[]) => void
  setRoles: (roles: Role[]) => void
  clearAuth: () => void
  checkAuth: () => Promise<void>
  getCurrentUser: () => Promise<User | null>
}

const clearPersistedAuth = () => {
  // F-01: tokens are memory-only / HttpOnly-cookie; this also wipes
  // any legacy persisted token keys from before the migration.
  clearAccessToken()
  clearLegacyPersistedTokens()
  localStorage.removeItem('auth-storage')
  localStorage.removeItem('auth-user')
  sessionStorage.clear()
}

const permissionCodes = (permissions: any[] = []) =>
  permissions.map((item) => (typeof item === 'string' ? item : item?.code)).filter(Boolean)

const normalizeUser = (payload: any, fallback?: User | null): User => {
  const source = payload?.user_info || payload?.user || payload || {}
  const roles = payload?.roles || source.roles || fallback?.roles || []
  const permissions = payload?.permissions || source.permissions || fallback?.permissions || []
  const username = source.username || fallback?.username || ''
  const isSuperAdmin = Boolean(source.is_super_admin || source.is_superuser || source.isSuperAdmin)

  return {
    ...(fallback || {}),
    id: Number(source.id ?? source.user_id ?? fallback?.id ?? 0),
    username,
    email: source.email ?? fallback?.email ?? '',
    real_name: source.real_name || source.full_name || source.nickname || fallback?.real_name || username,
    nickname: source.nickname ?? fallback?.nickname ?? '',
    phone: source.phone ?? fallback?.phone ?? '',
    avatar: source.avatar ?? source.avatar_url ?? fallback?.avatar ?? '',
    role: source.role || roles?.[0]?.code || fallback?.role || (isSuperAdmin ? 'admin' : 'USER'),
    status: source.status || (source.is_active === false ? 'disabled' : fallback?.status || 'active'),
    is_active: source.is_active !== false,
    is_super_admin: isSuperAdmin,
    isSuperAdmin,
    last_login_at: source.last_login_at ?? fallback?.last_login_at,
    created_at: source.created_at || fallback?.created_at || new Date().toISOString(),
    updated_at: source.updated_at || fallback?.updated_at || new Date().toISOString(),
    roles,
    permissions,
    bio: source.bio ?? fallback?.bio,
    gender: source.gender ?? fallback?.gender,
    birthday: source.birthday ?? fallback?.birthday,
    location: source.location ?? fallback?.location,
    website: source.website ?? fallback?.website,
    language: source.language ?? fallback?.language,
    timezone: source.timezone ?? fallback?.timezone,
    theme: source.theme ?? fallback?.theme,
    email_notifications: source.email_notifications ?? fallback?.email_notifications,
    sms_notifications: source.sms_notifications ?? fallback?.sms_notifications,
    push_notifications: source.push_notifications ?? fallback?.push_notifications,
    mfa_enabled: source.mfa_enabled ?? fallback?.mfa_enabled,
    failed_login_attempts: source.failed_login_attempts ?? fallback?.failed_login_attempts,
  } as User
}

export const useAuthStore = create<AuthState & AuthActions>()(
  persist(
    (set, get) => ({
      user: null,
      token: null,
      refreshToken: null,
      isAuthenticated: false,
      isLoading: true,
      permissions: [],
      roles: [],

      login: (user, token, _refreshToken = '') => {
        // F-01: refresh token stays in the HttpOnly cookie set by
        // the backend; the legacy third argument is ignored and
        // never stored.  Access token goes to memory only.
        const normalizedUser = normalizeUser(user)
        setAccessToken(token)
        set({
          user: normalizedUser,
          token,
          refreshToken: null,
          isAuthenticated: true,
          isLoading: false,
          permissions: permissionCodes(normalizedUser.permissions),
          roles: normalizedUser.roles || [],
        })
      },

      logout: async () => {
        // Bearer (if still valid) + refresh cookie + CSRF header;
        // backend revokes the session and clears the cookie.
        await requestLogout()

        clearPersistedAuth()
        set({
          user: null,
          token: null,
          refreshToken: null,
          isAuthenticated: false,
          isLoading: false,
          permissions: [],
          roles: [],
        })
      },

      updateUser: (user) => {
        const normalizedUser = normalizeUser(user, get().user)
        set({
          user: normalizedUser,
          permissions: permissionCodes(normalizedUser.permissions),
          roles: normalizedUser.roles || [],
        })
      },

      setPermissions: (permissions) => set({ permissions }),

      setRoles: (roles) => set({ roles }),

      clearAuth: () => {
        clearPersistedAuth()
        set({
          user: null,
          token: null,
          refreshToken: null,
          isAuthenticated: false,
          isLoading: false,
          permissions: [],
          roles: [],
        })
      },

      checkAuth: async () => {
        const { user } = get()
        set({ isLoading: true })

        // F-01: access token is memory-only, so after a page reload
        // there is none; silently renew via the HttpOnly refresh
        // cookie before deciding the user is logged out.
        let token = getAccessToken()
        if (!token) {
          token = await refreshAccessToken()
        }
        if (!token) {
          get().clearAuth()
          return
        }

        try {
          let response = await fetch(`${API_BASE_URL}/api/v1/auth/profile`, {
            headers: { Authorization: `Bearer ${token}` },
          })

          if (response.status === 401) {
            // Access token expired mid-session: one cookie refresh retry.
            const renewed = await refreshAccessToken()
            if (renewed) {
              token = renewed
              response = await fetch(`${API_BASE_URL}/api/v1/auth/profile`, {
                headers: { Authorization: `Bearer ${token}` },
              })
            }
          }

          if (!response.ok) {
            get().clearAuth()
            return
          }

          const data = await response.json()
          const normalizedUser = normalizeUser(data, user)
          set({
            user: normalizedUser,
            token,
            refreshToken: null,
            isAuthenticated: true,
            isLoading: false,
            permissions: permissionCodes(normalizedUser.permissions),
            roles: normalizedUser.roles || [],
          })
        } catch (error) {
          console.warn('认证检查失败，已清理本地登录状态。', error)
          get().clearAuth()
        }
      },

      getCurrentUser: async () => {
        const { user } = get()
        let token = getAccessToken()
        if (!token) {
          token = await refreshAccessToken()
        }
        if (!token) return null

        try {
          const response = await fetch(`${API_BASE_URL}/api/v1/auth/profile`, {
            headers: { Authorization: `Bearer ${token}` },
          })
          if (!response.ok) {
            get().clearAuth()
            return null
          }

          const data = await response.json()
          const normalizedUser = normalizeUser(data, user)
          set({
            user: normalizedUser,
            token,
            refreshToken: null,
            isAuthenticated: true,
            isLoading: false,
            permissions: permissionCodes(normalizedUser.permissions),
            roles: normalizedUser.roles || [],
          })
          return normalizedUser
        } catch (error) {
          console.warn('获取当前用户失败。', error)
          set({ isLoading: false })
          return user
        }
      },
    }),
    {
      name: 'auth-storage',
      // F-01: tokens are never persisted (access = memory, refresh =
      // HttpOnly cookie).  Version bump + migrate/merge strip any
      // token fields persisted by older builds on rehydrate.
      version: 1,
      migrate: (persistedState: any) => {
        if (persistedState && typeof persistedState === 'object') {
          const { token: _token, refreshToken: _refreshToken, ...rest } = persistedState
          return rest
        }
        return persistedState
      },
      merge: (persistedState: any, currentState: any) => ({
        ...currentState,
        ...(persistedState || {}),
        token: currentState.token,
        refreshToken: null,
        isAuthenticated: currentState.isAuthenticated,
        isLoading: currentState.isLoading,
      }),
      partialize: (state) => ({
        user: state.user,
        permissions: state.permissions,
        roles: state.roles,
      }),
    },
  ),
)

// Keep the store's in-memory token in sync when an API interceptor
// silently renews it via the refresh cookie (F-01).
if (typeof window !== 'undefined') {
  window.addEventListener('auth:token-refreshed', (event: any) => {
    const token = event?.detail?.token
    if (token && useAuthStore.getState().isAuthenticated) {
      useAuthStore.setState({ token, refreshToken: null })
    }
  })
}

export const usePermissions = () => {
  const { user, permissions, roles } = useAuthStore()

  const hasPermission = (permission: string): boolean => {
    if (!user) return false
    if (user.is_super_admin || user.isSuperAdmin) return true
    return permissions.includes(permission)
  }

  const hasRole = (roleCode: string): boolean => {
    if (!user) return false
    return roles.some((role) => role.code === roleCode)
  }

  const hasAnyRole = (roleCodes: string[]): boolean => roleCodes.some((roleCode) => hasRole(roleCode))
  const hasAllRoles = (roleCodes: string[]): boolean => roleCodes.every((roleCode) => hasRole(roleCode))
  const hasAnyPermission = (permissionCodes: string[]): boolean => permissionCodes.some((code) => hasPermission(code))
  const hasAllPermissions = (permissionCodes: string[]): boolean => permissionCodes.every((code) => hasPermission(code))

  return {
    user,
    permissions,
    roles,
    hasPermission,
    hasRole,
    hasAnyRole,
    hasAllRoles,
    hasAnyPermission,
    hasAllPermissions,
  }
}

export const useAuth = () => {
  const store = useAuthStore()
  return {
    user: store.user,
    token: store.token,
    refreshToken: store.refreshToken,
    isAuthenticated: store.isAuthenticated,
    isLoading: store.isLoading,
    login: store.login,
    logout: store.logout,
    updateUser: store.updateUser,
    clearAuth: store.clearAuth,
  }
}

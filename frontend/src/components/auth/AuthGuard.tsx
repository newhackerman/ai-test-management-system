import React, { useEffect } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { useAuthStore } from '@/stores/auth'

interface AuthGuardProps {
  children: React.ReactNode
}

export const AuthGuard: React.FC<AuthGuardProps> = ({ children }) => {
  const location = useLocation()
  const { isAuthenticated, isLoading, token, checkAuth } = useAuthStore()

  useEffect(() => {
    // F-01: after reload there is no in-memory token; checkAuth
    // silently renews via the HttpOnly refresh cookie.
    if (!isAuthenticated && isLoading) {
      checkAuth()
    }
  }, [token, isAuthenticated, isLoading, checkAuth])

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <div className="h-8 w-8 animate-spin rounded-full border-b-2 border-blue-600" />
      </div>
    )
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location.pathname }} replace />
  }

  return <>{children}</>
}

export default AuthGuard

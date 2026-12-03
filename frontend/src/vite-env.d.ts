/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string
  // 兼容旧配置名；新配置请使用 VITE_API_BASE_URL。
  readonly VITE_API_URL?: string
  readonly VITE_WS_URL?: string
  readonly VITE_APP_TITLE?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}

declare const __APP_VERSION__: string
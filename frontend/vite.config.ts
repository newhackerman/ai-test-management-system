import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import path from 'path'

// https://vitejs.dev/config/
export default defineConfig(({ command }) => {
  // F-02: warn (not fail, to keep CI green) when building without an
  // injected API base: the bundle then uses same-origin relative paths
  // and requires a reverse proxy for /api (nginx.default.conf / vite
  // dev proxy). Cross-origin deployments must pass
  // VITE_API_BASE_URL=https://api.example.com at build time.
  if (command === 'build' && !process.env.VITE_API_BASE_URL) {
    console.warn(
      '[F-02] VITE_API_BASE_URL not set: building same-origin bundle; ' +
        'ensure /api is reverse-proxied, or inject VITE_API_BASE_URL.'
    )
  }
  return {
  plugins: [react()],
  ...(command === 'build'
    ? {
        esbuild: {
          drop: ['console'],
        },
      }
    : {}),
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  build: {
    outDir: '../static/dist',
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks: {
          vendor: ['react', 'react-dom'],
          router: ['react-router-dom'],
          query: ['@tanstack/react-query'],
          ui: ['@headlessui/react', 'framer-motion', 'lucide-react'],
          forms: ['react-hook-form', '@hookform/resolvers', 'zod'],
          charts: ['recharts'],
          editor: ['@monaco-editor/react', 'monaco-editor'],
          utils: ['date-fns', 'clsx', 'tailwind-merge', 'class-variance-authority'],
        },
      },
    },
    sourcemap: false,
    minify: 'esbuild',
  },
  server: {
    port: 3000,
    host: '0.0.0.0',
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        secure: false,
        // 会议室 WebSocket 信令走 /api/v1/meetings/{id}/webrtc/ws，
        // 必须转发 upgrade 请求，否则开发环境下信令连不上。
        ws: true,
        rewrite: (path) => {
          console.log('代理请求:', path);
          return path;
        }
      },
      '/static': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
        secure: false,
      },
    },
  },
  define: {
    __APP_VERSION__: JSON.stringify(process.env.npm_package_version),
  },
  }
})

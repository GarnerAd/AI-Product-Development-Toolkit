import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Dev server proxies `/api` and `/ws` to the FastAPI backend on :8000 so the
// frontend can use same-origin, relative URLs in production and development.
export default defineConfig({
  plugins: [react()],
  server: {
    // `::` binds dual-stack, so both http://localhost:5173 (which macOS
    // resolves to ::1 first) and http://127.0.0.1:5173 answer.
    host: '::',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8000', ws: true },
    },
  },
})
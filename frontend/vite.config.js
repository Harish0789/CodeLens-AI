import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The API runs on port 8000 (see backend/). 127.0.0.1 instead of "localhost"
// avoids the slow IPv6-first lookup on Windows.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true } },
  },
  build: { chunkSizeWarningLimit: 6000, license: { fileName: 'THIRD-PARTY.md' } },
})

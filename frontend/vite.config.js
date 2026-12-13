import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// /api calls are proxied to the FastAPI server, so the site works on
// localhost and on other devices on the same Wi-Fi (npm run dev -- --host).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://localhost:8000', changeOrigin: true },
    },
  },
})

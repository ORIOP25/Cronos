import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Libraries that every page loads. In a chunk of their own they stay in the browser cache
// after a deploy that changes only the application.
const VENDOR = /[\\/]node_modules[\\/](?:react|react-dom|scheduler|react-router|react-router-dom|react-hot-toast|goober|axios|@tanstack|@clerk|@coreui[\\/]coreui[\\/]dist[\\/]css)[\\/]/

// https://vitejs.dev/config/
export default defineConfig({
  plugins: [react()],
  build: {
    manifest: true,
    rolldownOptions: {
      output: {
        codeSplitting: { groups: [{ name: 'vendor', test: VENDOR }] },
      },
    },
  },
  server: {
    host: true, // Permite que o Docker aceda (0.0.0.0)
    port: 5173, // Porta padrão do Vite
    proxy: {
      // Quando o frontend pede "/api/...", o Vite manda para o Backend
      '/api': {
        target: 'http://backend:8000',
        changeOrigin: true,
      }
    }
  }
})

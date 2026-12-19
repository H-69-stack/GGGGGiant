import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import AutoImport from 'unplugin-auto-import/vite'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { fileURLToPath, URL } from 'node:url'
import path from 'node:path'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

export default defineConfig({
  root: __dirname,
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  plugins: [
    vue(),
    AutoImport({
      resolvers: [ElementPlusResolver()],
    }),
    Components({
      resolvers: [ElementPlusResolver()],
    }),
  ],
  build: {
    chunkSizeWarningLimit: 1200,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, '/')
          if (!normalized.includes('/node_modules/')) return
          if (normalized.includes('/plotly.js-dist-min/')) return 'vendor-plotly'
          if (normalized.includes('/three/')) return 'vendor-three'
          if (normalized.includes('/chart.js/')) return 'vendor-chart'
          if (normalized.includes('/element-plus/') || normalized.includes('/@element-plus/')) {
            return 'vendor-element-plus'
          }
          if (
            normalized.includes('/vue/') ||
            normalized.includes('/@vue/') ||
            normalized.includes('/vue-router/') ||
            normalized.includes('/pinia/') ||
            normalized.includes('/axios/')
          ) {
            return 'vendor-vue'
          }
        },
      },
    },
  },
  server: {
    port: 3001,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:5060',
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on('proxyRes', (proxyRes) => {
            // Delete content-encoding so browser decodes the stream itself
            delete proxyRes.headers['content-encoding']
          })
        },
      },
      '/socket.io': {
        target: 'http://127.0.0.1:5060',
        changeOrigin: true,
        ws: true,
      },
    },
  },
})

import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  base: '/messages/',
  plugins: [vue()],
  build: {
    target: 'safari15',
    outDir: 'dist',
    rollupOptions: { input: ['index.html', 'mail.html'] },
    emptyOutDir: true,
    sourcemap: false,
  },
})

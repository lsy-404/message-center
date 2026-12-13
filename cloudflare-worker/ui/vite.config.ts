import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  base: '/messages/',
  plugins: [vue()],
  build: {
    target: 'safari15',
    outDir: 'dist',
    lib: { entry: 'src/main.ts', formats: ['es'], fileName: 'messages' },
    rollupOptions: { external: ['vue', '@platform-kit/fluent/vue', '@platform-kit/mail', '@tanstack/vue-virtual'] },
    emptyOutDir: true,
    sourcemap: false,
  },
})

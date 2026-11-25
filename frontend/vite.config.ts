import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // The dev server runs in Docker with ./frontend bind-mounted from a Windows host, where
    // file-change events do not reach the container: without polling, edits made on the
    // host are served stale until the container is recreated.
    watch: { usePolling: true, interval: 1000 },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
  },
});

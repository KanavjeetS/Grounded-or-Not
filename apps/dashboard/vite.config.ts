import { defineConfig } from 'vite';

export default defineConfig({
  server: {
    proxy: {
      '/v1': {
        target: 'http://127.0.0.1:18091',
        configure(proxy) {
          const apiKey = process.env.GROUNDED_API_KEY;
          if (apiKey) proxy.on('proxyReq', proxyRequest => proxyRequest.setHeader('authorization', `Bearer ${apiKey}`));
        },
      },
      '/health': 'http://127.0.0.1:18091',
    },
  },
  build: {
    // PDF.js is lazy-loaded only when an evidence PDF is opened; its viewer chunk is ~150 kB gzip.
    chunkSizeWarningLimit: 510,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('/node_modules/pdfjs-dist/')) return 'pdfjs';
        },
      },
    },
  },
});

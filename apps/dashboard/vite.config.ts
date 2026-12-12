import { readFileSync } from 'node:fs';
import { defineConfig } from 'vite';

function configuredApiKey(): string | undefined {
  const environmentKey = process.env.GROUNDED_API_KEY;
  const keyFile = process.env.GROUNDED_API_KEY_FILE;
  if (environmentKey && keyFile) throw new Error('Set only one of GROUNDED_API_KEY or GROUNDED_API_KEY_FILE.');
  if (environmentKey) return environmentKey;
  if (!keyFile) return undefined;
  let key = readFileSync(keyFile, 'utf8');
  if (key.endsWith('\r\n')) key = key.slice(0, -2);
  else if (key.endsWith('\r') || key.endsWith('\n')) key = key.slice(0, -1);
  if (!/^[A-Za-z0-9._~+-]{32,512}$/.test(key)) throw new Error('GROUNDED_API_KEY_FILE must contain a 32–512 character URL-safe key.');
  return key;
}

const apiKey = configuredApiKey();
const apiTarget = process.env.GROUNDED_DASHBOARD_API_TARGET || 'http://127.0.0.1:18091';

export default defineConfig({
  server: {
    proxy: {
      '/v1': {
        target: apiTarget,
        configure(proxy) {
          if (apiKey) proxy.on('proxyReq', proxyRequest => proxyRequest.setHeader('authorization', `Bearer ${apiKey}`));
        },
      },
      '/health': apiTarget,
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

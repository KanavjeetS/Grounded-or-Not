import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  use: {
    baseURL: 'http://127.0.0.1:4173',
    browserName: 'chromium',
    ...(process.env.GROUNDED_BROWSER_PATH ? { launchOptions: { executablePath: process.env.GROUNDED_BROWSER_PATH } } : {}),
  },
  webServer: [
    {
      command: 'uv run --locked --extra server uvicorn grounded.api:app --app-dir ../../packages/core --host 127.0.0.1 --port 18091',
      url: 'http://127.0.0.1:18091/openapi.json',
      env: { GROUNDED_API_KEY: 'x'.repeat(40) },
      reuseExistingServer: !process.env.CI,
    },
    {
      command: 'npm run dev -- --port 4173 --strictPort',
      url: 'http://127.0.0.1:4173',
      env: { GROUNDED_API_KEY: 'x'.repeat(40) },
      reuseExistingServer: !process.env.CI,
    },
  ],
});

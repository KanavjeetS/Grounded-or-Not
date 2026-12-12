import { defineConfig } from '@playwright/test';

const webServer = [
  {
    command: 'uv run --locked --extra server uvicorn grounded.api:app --app-dir ../../packages/core --host 127.0.0.1 --port 18091',
    url: 'http://127.0.0.1:18091/openapi.json',
    env: { GROUNDED_API_KEY: 'x'.repeat(40) },
    reuseExistingServer: !process.env.CI,
  },
  {
    command: 'npm run dev -- --port 4175 --strictPort --bypass-lock',
    url: 'http://127.0.0.1:4175',
    env: {
      GROUNDED_API_KEY: 'x'.repeat(40),
      VITE_OIDC_ISSUER: 'https://issuer.test',
      VITE_OIDC_CLIENT_ID: 'grounded-dashboard-e2e',
    },
    reuseExistingServer: false,
  },
];

if (process.env.GROUNDED_E2E_TENANT_KEYS_FILE && process.env.GROUNDED_E2E_POLICY_STORE_DIR &&
    process.env.GROUNDED_E2E_POLICY_KEYRINGS_DIR) {
  webServer.push(
    {
      command: 'uv run --locked --extra server uvicorn grounded.api:app --app-dir ../../packages/core --host 127.0.0.1 --port 18092',
      url: 'http://127.0.0.1:18092/openapi.json',
      env: {
        GROUNDED_API_TENANT_KEYS_FILE: process.env.GROUNDED_E2E_TENANT_KEYS_FILE,
        GROUNDED_POLICY_STORE_DIR: process.env.GROUNDED_E2E_POLICY_STORE_DIR,
        GROUNDED_POLICY_KEYRINGS_DIR: process.env.GROUNDED_E2E_POLICY_KEYRINGS_DIR,
      },
      reuseExistingServer: false,
    },
    {
      command: 'npm run dev -- --port 4174 --strictPort --bypass-lock',
      url: 'http://127.0.0.1:4174',
      env: { GROUNDED_DASHBOARD_API_TARGET: 'http://127.0.0.1:18092' },
      reuseExistingServer: false,
    },
  );
}

export default defineConfig({
  testDir: './tests',
  use: {
    baseURL: 'http://127.0.0.1:4175',
    browserName: 'chromium',
    ...(process.env.GROUNDED_BROWSER_PATH ? { launchOptions: { executablePath: process.env.GROUNDED_BROWSER_PATH } } : {}),
  },
  webServer,
});

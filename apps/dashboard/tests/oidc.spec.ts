import { createHash, generateKeyPairSync, sign } from 'node:crypto';
import { expect, test, type Page } from '@playwright/test';

const issuer = 'https://issuer.test';
const clientId = 'grounded-dashboard-e2e';
const accessToken = 'e2e-access-token-that-is-only-a-browser-test-value';
const callbackOrigin = 'http://127.0.0.1:4175';

type OIDCOptions = { mismatchState?: boolean; mismatchNonce?: boolean };

function encode(value: unknown): string {
  return Buffer.from(JSON.stringify(value)).toString('base64url');
}

function identityToken(privateKey: ReturnType<typeof generateKeyPairSync>['privateKey'], nonce: string): string {
  const now = Math.floor(Date.now() / 1000);
  const header = encode({ alg: 'RS256', typ: 'JWT', kid: 'dashboard-e2e-key' });
  const claims = encode({
    iss: issuer, sub: 'e2e-user', aud: clientId, iat: now, exp: now + 300, nonce,
  });
  const signingInput = `${header}.${claims}`;
  const signature = sign('RSA-SHA256', Buffer.from(signingInput), privateKey).toString('base64url');
  return `${signingInput}.${signature}`;
}

async function configureMockIdentityProvider(page: Page, options: OIDCOptions = {}) {
  const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const publicJwk = publicKey.export({ format: 'jwk' });
  let expectedState = '';
  let expectedNonce = '';
  let expectedChallenge = '';
  let tokenExchanges = 0;
  let bearerIdentityRequests = 0;
  let validPKCEExchange = false;

  await page.route(`${issuer}/.well-known/openid-configuration`, route => route.fulfill({
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': callbackOrigin },
    body: JSON.stringify({
      issuer,
      authorization_endpoint: `${issuer}/authorize`,
      token_endpoint: `${issuer}/token`,
      jwks_uri: `${issuer}/jwks`,
    }),
  }));
  await page.route(`${issuer}/authorize**`, async route => {
    const authorization = new URL(route.request().url());
    expectedState = authorization.searchParams.get('state') ?? '';
    expectedNonce = authorization.searchParams.get('nonce') ?? '';
    expectedChallenge = authorization.searchParams.get('code_challenge') ?? '';
    expect(authorization.searchParams.get('code_challenge_method')).toBe('S256');
    expect(authorization.searchParams.get('response_type')).toBe('code');
    expect(authorization.searchParams.get('client_id')).toBe(clientId);
    const callback = new URL(authorization.searchParams.get('redirect_uri')!);
    callback.searchParams.set('code', 'e2e-authorization-code');
    callback.searchParams.set('state', options.mismatchState ? `${expectedState}-tampered` : expectedState);
    await route.fulfill({ status: 302, headers: { location: callback.href } });
  });
  await page.route(`${issuer}/token`, async route => {
    tokenExchanges += 1;
    const form = new URLSearchParams(route.request().postData() ?? '');
    validPKCEExchange = form.get('code_verifier') !== null
      && createHash('sha256').update(form.get('code_verifier')!).digest('base64url') === expectedChallenge
      && form.get('code') === 'e2e-authorization-code'
      && form.get('client_id') === clientId;
    const tokenNonce = options.mismatchNonce ? `${expectedNonce}-tampered` : expectedNonce;
    await route.fulfill({
      contentType: 'application/json',
      headers: {
        'access-control-allow-origin': callbackOrigin,
        'access-control-allow-headers': 'content-type',
      },
      body: JSON.stringify({
        access_token: accessToken,
        token_type: 'Bearer',
        expires_in: 300,
        id_token: identityToken(privateKey, tokenNonce),
      }),
    });
  });
  await page.route(`${issuer}/jwks`, route => route.fulfill({
    contentType: 'application/json',
    headers: { 'access-control-allow-origin': callbackOrigin },
    body: JSON.stringify({ keys: [{ ...publicJwk, kid: 'dashboard-e2e-key', alg: 'RS256', use: 'sig' }] }),
  }));
  await page.route('**/v1/auth/identity', async route => {
    if (route.request().headers().authorization === `Bearer ${accessToken}`) {
      bearerIdentityRequests += 1;
      await route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({
          schema_version: '0.1', tenant_id: 'oidc-e2e-tenant', tenant_scoped: true,
          auth_mode: 'oidc', key_id: 'e2e-user', scopes: ['verification:run'],
          expires_at: null, idempotency_enabled: false,
        }),
      });
    } else {
      await route.fulfill({ status: 401, contentType: 'application/json', body: '{"detail":"Tenant authentication required."}' });
    }
  });

  return {
    get tokenExchanges() { return tokenExchanges; },
    get bearerIdentityRequests() { return bearerIdentityRequests; },
    get validPKCEExchange() { return validPKCEExchange; },
  };
}

test('completes OIDC authorization code with PKCE and keeps tokens out of browser storage', async ({ page }) => {
  const mock = await configureMockIdentityProvider(page);
  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with your identity provider' }).click();

  await expect(page.getByText('Tenant: oidc-e2e-tenant')).toBeVisible();
  await expect(page.getByText('Scopes: verification:run')).toBeVisible();
  expect(mock.tokenExchanges).toBe(1);
  expect(mock.validPKCEExchange).toBe(true);
  expect(mock.bearerIdentityRequests).toBe(1);
  const storage = await page.evaluate(() => ({ local: Object.keys(localStorage), session: Object.keys(sessionStorage) }));
  expect(storage.local).toEqual([]);
  expect(storage.session).toEqual([]);
});

test('rejects an OIDC callback with mismatched state before token exchange', async ({ page }) => {
  const mock = await configureMockIdentityProvider(page, { mismatchState: true });
  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with your identity provider' }).click();

  await expect(page.getByRole('alert')).toContainText('OIDC sign-in state did not match this browser session.');
  expect(mock.tokenExchanges).toBe(0);
  expect(mock.bearerIdentityRequests).toBe(0);
});

test('rejects an OIDC identity token with a mismatched nonce', async ({ page }) => {
  const mock = await configureMockIdentityProvider(page, { mismatchNonce: true });
  await page.goto('/');
  await page.getByRole('button', { name: 'Sign in with your identity provider' }).click();

  await expect(page.getByRole('alert')).toContainText(/nonce/i);
  expect(mock.tokenExchanges).toBe(1);
  expect(mock.validPKCEExchange).toBe(true);
  expect(mock.bearerIdentityRequests).toBe(0);
  await expect(page.getByText('Tenant: oidc-e2e-tenant')).toHaveCount(0);
});

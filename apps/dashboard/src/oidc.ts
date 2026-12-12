import { createRemoteJWKSet, jwtVerify } from 'jose';

type OIDCProvider = {
  issuer: string;
  authorization_endpoint: string;
  token_endpoint: string;
  jwks_uri: string;
};

type PendingLogin = {
  state: string;
  nonce: string;
  verifier: string;
  issuer: string;
  clientId: string;
  redirectUri: string;
};

const PENDING_LOGIN_KEY = 'grounded.oidc.pending';
const OIDC_ISSUER = (import.meta.env.VITE_OIDC_ISSUER ?? '').trim();
const OIDC_CLIENT_ID = (import.meta.env.VITE_OIDC_CLIENT_ID ?? '').trim();
const OIDC_SCOPES = (import.meta.env.VITE_OIDC_SCOPES ?? 'openid profile email').trim();
const OIDC_REDIRECT_URI = (import.meta.env.VITE_OIDC_REDIRECT_URI ?? '').trim();

export function isOIDCConfigured(): boolean {
  return Boolean(OIDC_ISSUER && OIDC_CLIENT_ID);
}

function secureEndpoint(value: unknown, field: string): string {
  if (typeof value !== 'string') throw new Error(`OIDC discovery is missing ${field}.`);
  const endpoint = new URL(value);
  if (endpoint.protocol !== 'https:' || endpoint.username || endpoint.password || endpoint.hash) {
    throw new Error(`OIDC ${field} must be an HTTPS URL without credentials or fragments.`);
  }
  return endpoint.href;
}

function randomToken(size = 32): string {
  const bytes = crypto.getRandomValues(new Uint8Array(size));
  return base64url(bytes);
}

function base64url(bytes: Uint8Array): string {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function redirectUri(): string {
  const configured = OIDC_REDIRECT_URI || `${window.location.origin}${window.location.pathname}`;
  const redirect = new URL(configured, window.location.origin);
  if (redirect.origin !== window.location.origin || redirect.search || redirect.hash) {
    throw new Error('VITE_OIDC_REDIRECT_URI must be a same-origin URL without a query or fragment.');
  }
  return redirect.href;
}

async function discover(): Promise<OIDCProvider> {
  const issuer = new URL(OIDC_ISSUER);
  if (issuer.protocol !== 'https:' || issuer.username || issuer.password || issuer.search || issuer.hash) {
    throw new Error('VITE_OIDC_ISSUER must be an HTTPS issuer URL without credentials, query, or fragment.');
  }
  const response = await fetch(`${OIDC_ISSUER.replace(/\/$/, '')}/.well-known/openid-configuration`, {
    headers: { accept: 'application/json' },
    credentials: 'omit',
    redirect: 'error',
  });
  if (!response.ok) throw new Error(`OIDC discovery failed (${response.status}).`);
  const document: unknown = await response.json();
  if (typeof document !== 'object' || document === null) throw new Error('OIDC discovery returned an invalid document.');
  const metadata = document as Record<string, unknown>;
  if (metadata.issuer !== OIDC_ISSUER) throw new Error('OIDC discovery issuer does not match the configured issuer.');
  return {
    issuer: OIDC_ISSUER,
    authorization_endpoint: secureEndpoint(metadata.authorization_endpoint, 'authorization_endpoint'),
    token_endpoint: secureEndpoint(metadata.token_endpoint, 'token_endpoint'),
    jwks_uri: secureEndpoint(metadata.jwks_uri, 'jwks_uri'),
  };
}

export async function beginOIDCSignIn(): Promise<void> {
  if (!isOIDCConfigured()) throw new Error('OIDC sign-in is not configured for this dashboard.');
  const provider = await discover();
  const pending: PendingLogin = {
    state: randomToken(),
    nonce: randomToken(),
    verifier: randomToken(48),
    issuer: provider.issuer,
    clientId: OIDC_CLIENT_ID,
    redirectUri: redirectUri(),
  };
  sessionStorage.setItem(PENDING_LOGIN_KEY, JSON.stringify(pending));
  const challenge = base64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(pending.verifier))));
  const authorization = new URL(provider.authorization_endpoint);
  authorization.search = new URLSearchParams({
    client_id: OIDC_CLIENT_ID,
    response_type: 'code',
    response_mode: 'query',
    redirect_uri: pending.redirectUri,
    scope: OIDC_SCOPES || 'openid',
    state: pending.state,
    nonce: pending.nonce,
    code_challenge: challenge,
    code_challenge_method: 'S256',
  }).toString();
  window.location.assign(authorization.href);
}

export async function completeOIDCSignIn(): Promise<{ accessToken: string; error?: never } | { accessToken?: never; error: string } | null> {
  const current = new URL(window.location.href);
  const code = current.searchParams.get('code');
  const returnedState = current.searchParams.get('state');
  const providerError = current.searchParams.get('error');
  if (!code && !providerError) return null;

  current.searchParams.delete('code');
  current.searchParams.delete('state');
  current.searchParams.delete('session_state');
  current.searchParams.delete('error');
  current.searchParams.delete('error_description');
  window.history.replaceState({}, document.title, `${current.pathname}${current.search}${current.hash}`);

  try {
    const rawPending = sessionStorage.getItem(PENDING_LOGIN_KEY);
    sessionStorage.removeItem(PENDING_LOGIN_KEY);
    if (!rawPending) throw new Error('OIDC sign-in expired. Please try again.');
    const pending: unknown = JSON.parse(rawPending);
    if (typeof pending !== 'object' || pending === null) throw new Error('OIDC sign-in state is invalid.');
    const login = pending as Partial<PendingLogin>;
    if (login.issuer !== OIDC_ISSUER || login.clientId !== OIDC_CLIENT_ID || login.redirectUri !== redirectUri()
      || login.state !== returnedState || typeof login.nonce !== 'string' || typeof login.verifier !== 'string') {
      throw new Error('OIDC sign-in state did not match this browser session.');
    }
    if (providerError) throw new Error('The identity provider did not complete sign-in.');
    if (!code) throw new Error('OIDC callback is missing its authorization code.');

    const provider = await discover();
    const body = new URLSearchParams({
      grant_type: 'authorization_code',
      client_id: OIDC_CLIENT_ID,
      code,
      redirect_uri: login.redirectUri,
      code_verifier: login.verifier,
    });
    const response = await fetch(provider.token_endpoint, {
      method: 'POST',
      headers: { accept: 'application/json', 'content-type': 'application/x-www-form-urlencoded' },
      body,
      credentials: 'omit',
      redirect: 'error',
    });
    const tokens: unknown = await response.json().catch(() => null);
    if (!response.ok || typeof tokens !== 'object' || tokens === null) {
      throw new Error(`OIDC token exchange failed (${response.status}).`);
    }
    const result = tokens as Record<string, unknown>;
    if (typeof result.access_token !== 'string' || !result.access_token || typeof result.id_token !== 'string') {
      throw new Error('OIDC token response is missing an access or identity token.');
    }
    const jwks = createRemoteJWKSet(new URL(provider.jwks_uri));
    const { payload } = await jwtVerify(result.id_token, jwks, {
      issuer: provider.issuer,
      audience: OIDC_CLIENT_ID,
      algorithms: ['RS256', 'ES256'],
      requiredClaims: ['exp', 'iat', 'sub', 'nonce'],
      maxTokenAge: '10m',
    });
    const audiences = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
    if (typeof payload.sub !== 'string' || !payload.sub || typeof payload.iat !== 'number') {
      throw new Error('OIDC identity token is missing required claims.');
    }
    if (payload.nonce !== login.nonce) throw new Error('OIDC identity token nonce did not match this browser session.');
    if ((audiences.length > 1 || payload.azp !== undefined) && payload.azp !== OIDC_CLIENT_ID) {
      throw new Error('OIDC identity token authorized party did not match this dashboard client.');
    }
    return { accessToken: result.access_token };
  } catch (cause) {
    return { error: cause instanceof Error ? cause.message : 'OIDC sign-in failed.' };
  }
}

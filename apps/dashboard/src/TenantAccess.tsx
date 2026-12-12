import React, { useCallback, useEffect, useState } from 'react';
import { apiErrorMessage, apiFetch, setTenantBearerToken } from './api';
import { beginOIDCSignIn, completeOIDCSignIn, isOIDCConfigured } from './oidc';

type TenantIdentity = {
  schema_version: '0.1';
  tenant_id: string;
  tenant_scoped: boolean;
  auth_mode: 'local' | 'shared_key' | 'tenant_key' | 'oidc';
  key_id: string;
  scopes: string[];
  expires_at: string | null;
  idempotency_enabled: boolean;
};

function isIdentity(value: unknown): value is TenantIdentity {
  if (typeof value !== 'object' || value === null) return false;
  const identity = value as Record<string, unknown>;
  return identity.schema_version === '0.1'
    && typeof identity.tenant_id === 'string'
    && typeof identity.tenant_scoped === 'boolean'
    && ['local', 'shared_key', 'tenant_key', 'oidc'].includes(String(identity.auth_mode))
    && typeof identity.key_id === 'string'
    && Array.isArray(identity.scopes)
    && identity.scopes.every(scope => typeof scope === 'string')
    && typeof identity.idempotency_enabled === 'boolean'
    && (identity.expires_at === null
      || typeof identity.expires_at === 'string' && !Number.isNaN(Date.parse(identity.expires_at)));
}

export default function TenantAccess() {
  const [identity, setIdentity] = useState<TenantIdentity | null>(null);
  const [token, setToken] = useState('');
  const [required, setRequired] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');

  const loadIdentity = useCallback(async () => {
    setBusy(true);
    setError('');
    try {
      const response = await apiFetch('/v1/auth/identity');
      if (response.status === 401) {
        setTenantBearerToken(null);
        setIdentity(null);
        setRequired(true);
        return;
      }
      const body: unknown = await response.json().catch(() => null);
      if (!response.ok) throw new Error(apiErrorMessage(body, `Could not read API identity (${response.status}).`));
      if (!isIdentity(body)) throw new Error('The API returned an invalid identity response.');
      setIdentity(body);
      setRequired(false);
    } catch (cause) {
      setIdentity(null);
      setError(cause instanceof Error ? cause.message : 'Could not read API identity.');
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void (async () => {
      const callback = await completeOIDCSignIn();
      if (callback?.accessToken) setTenantBearerToken(callback.accessToken);
      await loadIdentity();
      if (callback?.error) setError(callback.error);
    })();
  }, [loadIdentity]);

  async function signInWithOIDC() {
    setBusy(true);
    setError('');
    try {
      await beginOIDCSignIn();
    } catch (cause) {
      setBusy(false);
      setError(cause instanceof Error ? cause.message : 'Could not start OIDC sign-in.');
    }
  }

  async function connect(event: React.FormEvent) {
    event.preventDefault();
    const candidate = token.trim();
    if (!/^[A-Za-z0-9._~+-]{32,8192}$/.test(candidate)) {
      setError('Enter the URL-safe tenant API key or OIDC bearer token (32–8192 characters).');
      return;
    }
    setBusy(true);
    setError('');
    setTenantBearerToken(candidate);
    try {
      const response = await apiFetch('/v1/auth/identity');
      const body: unknown = await response.json().catch(() => null);
      if (!response.ok) throw new Error(apiErrorMessage(body, `Tenant authentication failed (${response.status}).`));
      if (!isIdentity(body) || !body.tenant_scoped || !['tenant_key', 'oidc'].includes(body.auth_mode)) {
        throw new Error('The API accepted the request but did not return a tenant-scoped identity.');
      }
      setIdentity(body);
      setRequired(false);
      setToken('');
    } catch (cause) {
      setTenantBearerToken(null);
      setIdentity(null);
      setRequired(true);
      setError(cause instanceof Error ? cause.message : 'Tenant authentication failed.');
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    setTenantBearerToken(null);
    setIdentity(null);
    setToken('');
    await loadIdentity();
  }

  if (busy && !identity && !required) return <p className="tenant-access-note" role="status">Checking API access…</p>;
  if (identity?.tenant_scoped) {
    return <div className="tenant-access-note" role="status">
      <span>Tenant: <strong>{identity.tenant_id}</strong></span>
      <span>{identity.auth_mode === 'oidc' ? 'OIDC principal' : 'Key'}: <strong>{identity.key_id}</strong></span>
      <span>Scopes: {identity.scopes.length ? identity.scopes.join(', ') : 'identity only'}</span>
      <span>Expires: {identity.expires_at ? new Date(identity.expires_at).toLocaleString() : 'no expiry'}</span>
      <button type="button" className="tenant-disconnect" disabled={busy} onClick={disconnect}>Disconnect</button>
    </div>;
  }
  if (!required) {
    return <p className="tenant-access-note" role="status">
      API access: {identity?.auth_mode === 'shared_key' ? 'shared service key' : 'local development'}
      {error && <span className="tenant-access-error" role="alert">{error}</span>}
    </p>;
  }
  return <section className="tenant-access" aria-label="Tenant API access">
    <p className="tenant-access-note">This API requires a tenant bearer key or OIDC access token. API tokens stay in memory for this page and clear when you reload.</p>
    {isOIDCConfigured() && <>
      <button type="button" disabled={busy} onClick={signInWithOIDC}>Sign in with your identity provider</button>
      <p className="tenant-access-note">Sign-in uses OIDC authorization code with PKCE. Your identity provider must allow this dashboard origin for discovery, token exchange, and redirects.</p>
    </>}
    <form onSubmit={connect}>
      <label htmlFor="tenant-api-token">TENANT API KEY OR OIDC ACCESS TOKEN</label>
      <input id="tenant-api-token" type="password" autoComplete="off" spellCheck={false} maxLength={8192} value={token}
        onChange={event => setToken(event.target.value)} disabled={busy} />
      <button type="submit" disabled={busy}>{busy ? 'Connecting…' : 'Connect tenant'}</button>
    </form>
    {error && <p className="tenant-access-error" role="alert">{error}</p>}
  </section>;
}

let tenantBearerToken: string | null = null;

export function setTenantBearerToken(token: string | null): void {
  tenantBearerToken = token;
}

export function apiErrorMessage(value: unknown, fallback: string): string {
  if (typeof value !== 'object' || value === null) return fallback;
  const body = value as Record<string, unknown>;
  const detail = typeof body.detail === 'string' ? body.detail : fallback;
  const required = Array.isArray(body.required_scopes)
    ? body.required_scopes.filter((scope): scope is string => typeof scope === 'string')
    : [];
  return required.length ? `${detail} Required scopes: ${required.join(', ')}.` : detail;
}

export function apiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const requestUrl = new URL(
    typeof input === 'string' ? input : input instanceof URL ? input.href : input.url,
    window.location.href,
  );
  const headers = new Headers(input instanceof Request ? input.headers : undefined);
  new Headers(init.headers).forEach((value, name) => headers.set(name, value));
  if (tenantBearerToken && requestUrl.origin === window.location.origin && requestUrl.pathname.startsWith('/v1/')) {
    headers.set('authorization', `Bearer ${tenantBearerToken}`);
  }
  return fetch(input, { ...init, headers });
}

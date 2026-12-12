let tenantBearerToken: string | null = null;

export function setTenantBearerToken(token: string | null): void {
  tenantBearerToken = token;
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

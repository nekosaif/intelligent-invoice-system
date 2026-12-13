import type { ApiErrorBody } from "./types";

export class ApiError extends Error {
  constructor(public status: number, public code: string, public detail?: string) {
    super(detail ?? code);
  }
}

export function redirectToLogin() {
  const { pathname, search } = window.location;
  if (pathname === "/login") return;
  // A full page load on purpose: it drops every cached query from the expired session.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign(`/login?next=${encodeURIComponent(pathname + search)}`);
}

interface Options { version?: number | string; signal?: AbortSignal }

async function request<T>(method: string, path: string, body?: unknown, opts: Options = {}): Promise<T> {
  const headers = new Headers({ Accept: "application/json" });
  if (body !== undefined) headers.set("Content-Type", "application/json");
  if (opts.version !== undefined) headers.set("If-Match", String(opts.version));
  let res: Response;
  try {
    res = await fetch(`/api/v1${path}`, {
      method,
      headers,
      credentials: "include",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: opts.signal,
    });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "network");
  }
  if (res.status === 204) return undefined as T;
  const data: unknown = await res.json().catch(() => undefined);
  if (res.ok) return data as T;
  // A wrong password is also a 401: that one belongs to the login form.
  if (res.status === 401 && path !== "/auth/login") redirectToLogin();
  const err = (data ?? {}) as Partial<ApiErrorBody>;
  const code = err.code ?? (res.status === 401 ? (path === "/auth/login" ? "invalid_credentials" : "unauthorized") : res.status === 429 ? "rate_limited" : res.status === 403 ? "forbidden" : `http_${res.status}`);
  throw new ApiError(res.status, code, err.detail);
}

export const api = {
  get: <T>(path: string, opts?: Options) => request<T>("GET", path, undefined, opts),
  post: <T>(path: string, body?: unknown, opts?: Options) => request<T>("POST", path, body, opts),
  put: <T>(path: string, body?: unknown, opts?: Options) => request<T>("PUT", path, body, opts),
  patch: <T>(path: string, body?: unknown, opts?: Options) => request<T>("PATCH", path, body, opts),
  delete: <T>(path: string, opts?: Options) => request<T>("DELETE", path, undefined, opts),
};

import { BASE_PATH } from "./api";

/**
 * Where to go after sign-in. Only same-origin paths survive: parsing with URL applies the
 * browser's own rules (tabs and newlines stripped, "\" read as "/"), so "/\t/evil.com",
 * "//evil.com", "/\evil.com", "javascript:" and absolute URLs all resolve off-origin and are dropped.
 * Under a base path the target must also stay inside it: other apps may share the host.
 */
export function safeNext(next: string | null, origin: string): string {
  const home = `${BASE_PATH}/files`;
  if (!next) return home;
  try {
    const u = new URL(next, origin);
    const inApp = !BASE_PATH || u.pathname === BASE_PATH || u.pathname.startsWith(`${BASE_PATH}/`);
    return u.origin === origin && inApp ? u.pathname + u.search + u.hash : home;
  } catch {
    return home;
  }
}

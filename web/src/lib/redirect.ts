/**
 * Where to go after sign-in. Only same-origin paths survive: parsing with URL applies the
 * browser's own rules (tabs and newlines stripped, "\" read as "/"), so "/\t/evil.com",
 * "//evil.com", "/\evil.com", "javascript:" and absolute URLs all resolve off-origin and are dropped.
 */
export function safeNext(next: string | null, origin: string): string {
  if (!next) return "/files";
  try {
    const u = new URL(next, origin);
    return u.origin === origin ? u.pathname + u.search + u.hash : "/files";
  } catch {
    return "/files";
  }
}
